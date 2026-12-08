"""Tests for per-workspace storage credentials (fangorn.heartwood.aws.workspace_credentials)."""

import asyncio
import inspect
import random
import string
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.heartwood.aws import workspace_credentials as wc
from fangorn.heartwood.aws.scoped_credentials import ScopedCredentials
from fangorn.heartwood.aws.storage_config import StorageCredentialsConfig
from fangorn.heartwood.aws.workspace_credentials import (
    CredentialSource,
    WorkspaceCredentialProvider,
    get_workspace_credential_provider,
    get_workspace_credentials,
    reset_workspace_credential_provider,
    workspace_s3_client,
)
from fangorn.heartwood.exceptions import (
    SCOPED_STORAGE_UNAVAILABLE_MESSAGE,
    ErrorCode,
    ScopedStorageUnavailableError,
    StorageError,
)
from fangorn.heartwood.utils.workspace_layout import (
    WORKSPACE_ID_PATTERN,
    workspace_namespace,
)

ROLE_ARN = "arn:aws:iam::123456789012:role/fangorn-review-workspace-reader"
NOW = 1_800_000_000.0


class Clock:
    """A settable wall clock."""

    def __init__(self, now: float = NOW) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _sts_response(expires_at: float, n: int = 1) -> dict:
    return {
        "Credentials": {
            "AccessKeyId": f"ASIA{n}",
            "SecretAccessKey": f"secret-{n}",
            "SessionToken": f"token-{n}",
            "Expiration": datetime.fromtimestamp(expires_at, tz=UTC),
        }
    }


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def sts(clock):
    """Patch the STS client; each AssumeRole returns fresh 1h credentials."""
    client = MagicMock()
    calls = {"n": 0}

    async def assume_role(**_kwargs):
        calls["n"] += 1
        await asyncio.sleep(0)
        return _sts_response(clock.now + 3600, calls["n"])

    client.assume_role = AsyncMock(side_effect=assume_role)

    @asynccontextmanager
    async def fake_client(service, **_kwargs):
        assert service == "sts"
        yield client

    with patch.object(wc, "aws_client", side_effect=fake_client):
        yield client


@pytest.fixture
def provider(clock, sts):
    return WorkspaceCredentialProvider(
        source=CredentialSource.ASSUME_ROLE, role_arn=ROLE_ARN, clock=clock
    )


@pytest.fixture
def no_provider():
    """Forget the process-wide provider around a test."""
    reset_workspace_credential_provider()
    yield
    reset_workspace_credential_provider()


class TestAssumeRole:
    async def test_tags_are_derived_from_the_workspace_id(self, provider, sts):
        creds = await provider.get("ws-a91f5bcefe5c")

        kwargs = sts.assume_role.await_args.kwargs
        assert kwargs["RoleArn"] == ROLE_ARN
        assert kwargs["Tags"] == [
            {"Key": "workspace_id", "Value": "ws-a91f5bcefe5c"},
            {"Key": "workspace_ns", "Value": "ws_a91f5bcefe5c"},
        ]
        assert kwargs["DurationSeconds"] == 3600
        assert kwargs["RoleSessionName"] == "fangorn-ws-a91f5bcefe5c"
        assert creds.workspace_id == "ws-a91f5bcefe5c"
        assert creds.is_scoped
        assert creds.session_token.get_secret_value() == "token-1"

    async def test_session_name_is_capped_at_64_characters(self, provider, sts):
        await provider.get("ws-" + "a" * 80)

        assert len(sts.assume_role.await_args.kwargs["RoleSessionName"]) == 64

    async def test_namespace_tag_always_matches_the_id_tag(self, provider, sts):
        # IAM does not bind the two tags (review21, 2026-11-10: a mismatched
        # pair was accepted and read the other workspace's Iceberg data), so
        # this derivation is the only thing keeping them in step.
        rng = random.Random(1044)
        alphabet = string.ascii_letters + string.digits + "-"
        ids = ["ws-a91f5bcefe5c", "ws-test-1", "ws--", "ws-a-b-c-"] + [
            "ws-" + "".join(rng.choices(alphabet, k=rng.randint(1, 40)))
            for _ in range(200)
        ]
        for workspace_id in ids:
            assert WORKSPACE_ID_PATTERN.fullmatch(workspace_id)
            await provider.get(workspace_id)

        assert sts.assume_role.await_count == len(set(ids))
        for call in sts.assume_role.await_args_list:
            tags = {tag["Key"]: tag["Value"] for tag in call.kwargs["Tags"]}
            assert set(tags) == {"workspace_id", "workspace_ns"}
            assert tags["workspace_ns"] == workspace_namespace(tags["workspace_id"])
            assert tags["workspace_ns"].startswith("ws_")
            assert "-" not in tags["workspace_ns"]

    def test_no_public_entry_point_takes_a_namespace(self):
        entry_points = [
            WorkspaceCredentialProvider.__init__,
            WorkspaceCredentialProvider.get,
            get_workspace_credentials,
            workspace_s3_client,
        ]
        for fn in entry_points:
            for name in inspect.signature(fn).parameters:
                assert name != "ns"
                assert not name.endswith("_ns")
                assert "namespace" not in name

    @pytest.mark.parametrize(
        "workspace_id",
        [
            "",
            "xylem",
            "iceberg",
            "ws-",
            "ws_a",
            "ws-a/b",
            "ws-a/",
            "ws-a/../ws-b",
            "ws-*",
            "ws-a?",
            "ws-a%2f",
            "ws-a b",
            " ws-a",
            "ws-a\n",
            "WS-a",
            "ws-" + "a" * 254,
            None,
            123,
        ],
    )
    async def test_invalid_workspace_ids_never_reach_sts(
        self, provider, sts, workspace_id
    ):
        with pytest.raises(ValueError, match="Invalid workspace id"):
            await provider.get(workspace_id)

        sts.assume_role.assert_not_awaited()

    async def test_sts_failure_fails_closed_without_echoing_the_error(
        self, provider, sts
    ):
        sts.assume_role.side_effect = RuntimeError("AccessDenied: arn:secret-detail")

        with pytest.raises(ScopedStorageUnavailableError) as raised:
            await provider.get("ws-a")

        assert "secret-detail" not in str(raised.value)

    def test_assume_role_without_an_arn_is_refused(self):
        with pytest.raises(
            ScopedStorageUnavailableError, match=SCOPED_STORAGE_UNAVAILABLE_MESSAGE
        ):
            WorkspaceCredentialProvider(source=CredentialSource.ASSUME_ROLE)


class TestCache:
    async def test_credentials_are_reused_until_80_percent_of_lifetime(
        self, provider, sts, clock
    ):
        first = await provider.get("ws-a")
        clock.now += 0.79 * 3600
        assert await provider.get("ws-a") is first

        clock.now += 0.02 * 3600
        refreshed = await provider.get("ws-a")

        assert refreshed is not first
        assert sts.assume_role.await_count == 2

    async def test_each_workspace_gets_its_own_session(self, provider, sts):
        a = await provider.get("ws-a")
        b = await provider.get("ws-b")

        assert a.access_key_id != b.access_key_id
        assert sts.assume_role.await_count == 2

    async def test_concurrent_requests_share_one_assume_role(self, provider, sts):
        results = await asyncio.gather(*(provider.get("ws-a") for _ in range(10)))

        assert sts.assume_role.await_count == 1
        assert len({id(r) for r in results}) == 1

    async def test_expired_workspaces_release_their_locks(self, provider, clock):
        for n in range(50):
            await provider.get(f"ws-old-{n}")
        clock.now += 3600

        await provider.get("ws-new")

        held = {workspace_id for _loop, workspace_id in provider._locks}
        assert held == {"ws-new"}
        assert set(provider._cache) == {"ws-new"}

    async def test_a_failed_workspace_does_not_keep_its_lock(self, provider, sts):
        sts.assume_role.side_effect = RuntimeError("AccessDenied")
        with pytest.raises(ScopedStorageUnavailableError):
            await provider.get("ws-broken")
        sts.assume_role.side_effect = None
        sts.assume_role.return_value = _sts_response(NOW + 3600)

        await provider.get("ws-ok")

        assert {ws for _loop, ws in provider._locks} == {"ws-ok"}


class TestLocalSource:
    async def test_local_reads_the_process_credentials_unscoped(self, clock):
        frozen = MagicMock(access_key="AKIALOCAL", secret_key="s", token=None)
        resolved = MagicMock()
        resolved.get_frozen_credentials = AsyncMock(return_value=frozen)
        session = MagicMock()
        session.get_credentials = AsyncMock(return_value=resolved)
        provider = WorkspaceCredentialProvider(
            source=CredentialSource.LOCAL, clock=clock
        )

        with patch.object(wc, "get_aws_session", return_value=session):
            creds = await provider.get("ws-a")

        assert creds.access_key_id == "AKIALOCAL"
        assert not creds.is_scoped
        assert creds.session_token is None


class TestProcessProvider:
    def test_off_by_default(self, no_provider, monkeypatch):
        monkeypatch.delenv("FANGORN_STORAGE_SCOPED_CREDENTIALS", raising=False)

        assert get_workspace_credential_provider() is None

    def test_role_arn_selects_assume_role(self, no_provider, monkeypatch):
        monkeypatch.setenv("FANGORN_STORAGE_SCOPED_CREDENTIALS", "true")
        monkeypatch.setenv("FANGORN_STORAGE_READER_ROLE_ARN", ROLE_ARN)

        provider = get_workspace_credential_provider()

        assert provider is not None
        assert provider.source is CredentialSource.ASSUME_ROLE

    def test_no_arn_is_refused_outside_a_local_deployment(
        self, no_provider, monkeypatch
    ):
        monkeypatch.setenv("FANGORN_STORAGE_SCOPED_CREDENTIALS", "true")
        monkeypatch.setenv("FANGORN_STORAGE_READER_ROLE_ARN", "")
        monkeypatch.delenv("FANGORN_STORAGE_ALLOW_LOCAL_CREDENTIALS", raising=False)

        with pytest.raises(
            ScopedStorageUnavailableError, match=SCOPED_STORAGE_UNAVAILABLE_MESSAGE
        ):
            get_workspace_credential_provider()

    def test_no_arn_on_a_local_deployment_uses_local_credentials(
        self, no_provider, monkeypatch
    ):
        monkeypatch.setenv("FANGORN_STORAGE_SCOPED_CREDENTIALS", "true")
        monkeypatch.delenv("FANGORN_STORAGE_READER_ROLE_ARN", raising=False)
        monkeypatch.setenv("FANGORN_STORAGE_ALLOW_LOCAL_CREDENTIALS", "true")

        provider = get_workspace_credential_provider()

        assert provider is not None
        assert provider.source is CredentialSource.LOCAL

    async def test_flag_off_returns_no_credentials(self, no_provider, monkeypatch):
        monkeypatch.delenv("FANGORN_STORAGE_SCOPED_CREDENTIALS", raising=False)

        assert await get_workspace_credentials("ws-a") is None

    async def test_flag_on_without_a_workspace_fails_closed(self, provider):
        reset_workspace_credential_provider(provider)
        try:
            with pytest.raises(
                ScopedStorageUnavailableError, match=SCOPED_STORAGE_UNAVAILABLE_MESSAGE
            ):
                await get_workspace_credentials(None)
        finally:
            reset_workspace_credential_provider()


class TestWorkspaceS3Client:
    async def test_flag_off_uses_the_platform_client(self, no_provider, monkeypatch):
        monkeypatch.delenv("FANGORN_STORAGE_SCOPED_CREDENTIALS", raising=False)
        seen = {}

        @asynccontextmanager
        async def fake_client(service, **kwargs):
            seen.update(kwargs, service=service)
            yield "client"

        with patch.object(wc, "aws_client", side_effect=fake_client):
            async with workspace_s3_client("ws-a", region_name="eu-west-2") as s3:
                assert s3 == "client"

        assert seen == {"service": "s3", "region_name": "eu-west-2"}

    async def test_flag_on_signs_with_the_workspace_credentials(self, provider):
        reset_workspace_credential_provider(provider)
        seen = {}

        @asynccontextmanager
        async def fake_s3(service, **kwargs):
            seen.update(kwargs, service=service)
            yield "client"

        try:
            await provider.get("ws-a")  # warm the cache under the STS patch
            with patch.object(wc, "aws_client", side_effect=fake_s3):
                async with workspace_s3_client("ws-a"):
                    pass
        finally:
            reset_workspace_credential_provider()

        assert seen["service"] == "s3"
        assert seen["aws_access_key_id"] == "ASIA1"
        assert seen["aws_session_token"] == "token-1"


class TestModels:
    def test_repr_never_shows_key_material(self):
        creds = ScopedCredentials(
            workspace_id="ws-a",
            access_key_id="ASIAKEY",
            secret_access_key="topsecret",
            session_token="tok",
        )

        assert "topsecret" not in repr(creds)
        assert "tok'" not in str(creds)
        assert "ASIAKEY" not in repr(creds)

    def test_blank_role_arn_is_unset(self, monkeypatch):
        monkeypatch.setenv("FANGORN_STORAGE_READER_ROLE_ARN", "  ")

        assert StorageCredentialsConfig().reader_role_arn is None


class TestUnavailableError:
    def test_is_a_storage_error_with_one_code_and_a_fixed_message(self):
        error = ScopedStorageUnavailableError(
            "AssumeRole on arn:aws:iam::123456789012:role/reader refused"
        )

        assert isinstance(error, StorageError)
        assert error.error_code is ErrorCode.SERVICE_UNAVAILABLE
        assert str(error) == SCOPED_STORAGE_UNAVAILABLE_MESSAGE
        assert "arn:" not in str(error)
        assert error.details == {}
