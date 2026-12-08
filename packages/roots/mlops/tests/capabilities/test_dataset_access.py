"""Unit tests for per-request presigned dataset reads.

The subject is a credential-minting step, so most of these are refusals: what
must NOT get signed, and what must not leak once it is.
"""

import pytest

from fangorn.roots.mlops.capabilities import dataset_access
from fangorn.roots.mlops.capabilities.dataset_access import (
    DATASET_URL_KEY,
    is_dataset_ref,
    presign_dataset_refs,
)

PREFIX = "s3://bucket/xylem/ws-1"


class _StubS3:
    """Records presign calls and returns a recognisable URL."""

    def __init__(self):
        self.calls: list[dict] = []

    async def generate_presigned_url(self, operation, Params, ExpiresIn):  # noqa: N803
        self.calls.append({
            "operation": operation,
            "params": Params,
            "expires_in": ExpiresIn,
        })
        return f"https://{Params['Bucket']}.s3/{Params['Key']}?X-Amz-Sig=stub"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _StubSession:
    def __init__(self):
        self.s3 = _StubS3()
        self.clients: list[str] = []

    def create_client(self, service: str):
        self.clients.append(service)
        return self.s3


class TestIsDatasetRef:
    def test_matches_a_workspace_object_handle(self):
        assert is_dataset_ref({"location": "s3://bucket/a.parquet"})

    @pytest.mark.parametrize(
        "value",
        [
            "s3://bucket/a.parquet",  # a bare string is not a handle
            {"location": "/mnt/a.parquet"},  # non-s3 location
            {"location": 5},
            {"dataset_id": "abc"},
            None,
            42,
        ],
    )
    def test_rejects_everything_else(self, value):
        assert not is_dataset_ref(value)


class TestPresignDatasetRefs:
    async def test_adds_a_url_to_each_handle(self):
        session = _StubSession()
        payload = {
            "tracks": {"location": f"{PREFIX}/query/a.parquet", "rows": 10},
            "ports": {"location": f"{PREFIX}/query/b.parquet"},
        }

        signed = await presign_dataset_refs(
            payload, allowed_prefix=PREFIX, s3_session=session
        )

        assert signed["tracks"][DATASET_URL_KEY].startswith("https://")
        assert signed["ports"][DATASET_URL_KEY].startswith("https://")
        # The rest of the handle survives — the predictor reads the extension
        # off the location, not the signed URL.
        assert signed["tracks"]["location"] == f"{PREFIX}/query/a.parquet"
        assert signed["tracks"]["rows"] == 10

    async def test_signs_exactly_the_object_named_by_the_location(self):
        """A prefix-wide or bucket-wide grant would defeat the point."""
        session = _StubSession()
        payload = {"tracks": {"location": f"{PREFIX}/query/a.parquet"}}

        await presign_dataset_refs(payload, allowed_prefix=PREFIX, s3_session=session)

        assert session.s3.calls == [
            {
                "operation": "get_object",
                "params": {"Bucket": "bucket", "Key": "xylem/ws-1/query/a.parquet"},
                "expires_in": dataset_access.DEFAULT_URL_TTL_SECONDS,
            }
        ]

    async def test_passes_non_handles_through_untouched(self):
        session = _StubSession()
        payload = {
            "tracks": {"location": f"{PREFIX}/a.parquet"},
            "threshold": 0.8,
            "mode": "strict",
            "options": {"verbose": True},
        }

        signed = await presign_dataset_refs(
            payload, allowed_prefix=PREFIX, s3_session=session
        )

        assert signed["threshold"] == 0.8
        assert signed["mode"] == "strict"
        assert signed["options"] == {"verbose": True}
        assert len(session.s3.calls) == 1

    async def test_does_not_mutate_the_caller_s_payload(self):
        """The caller persists the unsigned form — a stored URL would expire
        before the next re-register read it back."""
        session = _StubSession()
        handle = {"location": f"{PREFIX}/a.parquet"}
        payload = {"tracks": handle}

        signed = await presign_dataset_refs(
            payload, allowed_prefix=PREFIX, s3_session=session
        )

        assert DATASET_URL_KEY not in handle
        assert DATASET_URL_KEY not in payload["tracks"]
        assert signed is not payload

    async def test_refuses_a_location_outside_the_allowed_prefix(self):
        """The gate that keeps this from being a cross-workspace read primitive.

        Re-checked here rather than trusted from the caller: this is the step
        that mints the credential, so a caller that forgot to validate must get
        a refusal, not a signed URL for an arbitrary object.
        """
        session = _StubSession()
        payload = {"tracks": {"location": "s3://bucket/xylem/ws-2/secret.parquet"}}

        with pytest.raises(ValueError, match="outside the workspace boundary"):
            await presign_dataset_refs(
                payload, allowed_prefix=PREFIX, s3_session=session
            )

        assert session.s3.calls == []

    async def test_refuses_a_sibling_prefix_that_shares_a_string_prefix(self):
        """``ws-10`` starts with ``ws-1``; a bare startswith would sign it."""
        session = _StubSession()
        payload = {"tracks": {"location": "s3://bucket/xylem/ws-10/a.parquet"}}

        with pytest.raises(ValueError, match="outside the workspace boundary"):
            await presign_dataset_refs(
                payload, allowed_prefix=PREFIX, s3_session=session
            )

        assert session.s3.calls == []

    async def test_refuses_a_dot_segment_escape(self):
        """A key normalised by an HTTP layer must not leave the prefix."""
        session = _StubSession()
        payload = {"tracks": {"location": f"{PREFIX}/../ws-2/secret.parquet"}}

        with pytest.raises(ValueError, match="outside the workspace boundary"):
            await presign_dataset_refs(
                payload, allowed_prefix=PREFIX, s3_session=session
            )

        assert session.s3.calls == []

    async def test_refuses_when_a_handle_is_present_but_no_prefix_is(self):
        """Fails closed: with no boundary to check against there is no safe
        signature to mint."""
        session = _StubSession()
        payload = {"tracks": {"location": f"{PREFIX}/a.parquet"}}

        with pytest.raises(ValueError, match="no workspace data prefix"):
            await presign_dataset_refs(payload, allowed_prefix=None, s3_session=session)

        assert session.s3.calls == []

    async def test_returns_unchanged_and_builds_no_client_without_refs(self):
        """A compute capability that takes no dataset must not pay an S3 client
        or need a prefix at all."""
        session = _StubSession()
        payload = {"threshold": 0.8}

        signed = await presign_dataset_refs(
            payload, allowed_prefix=None, s3_session=session
        )

        assert signed is payload
        assert session.clients == []

    async def test_honours_an_explicit_ttl(self):
        session = _StubSession()
        payload = {"tracks": {"location": f"{PREFIX}/a.parquet"}}

        await presign_dataset_refs(
            payload, allowed_prefix=PREFIX, s3_session=session, expires_in=60
        )

        assert session.s3.calls[0]["expires_in"] == 60

    async def test_never_logs_the_url(self, monkeypatch):
        """The URL is a bearer credential for the object; the location is not."""
        logged: list[tuple] = []
        monkeypatch.setattr(
            dataset_access.logger,
            "debug",
            lambda msg, **kw: logged.append((msg, kw)),
        )
        session = _StubSession()
        payload = {"tracks": {"location": f"{PREFIX}/a.parquet"}}

        signed = await presign_dataset_refs(
            payload, allowed_prefix=PREFIX, s3_session=session
        )

        url = signed["tracks"][DATASET_URL_KEY]
        rendered = " ".join(str(part) for entry in logged for part in entry)
        assert "X-Amz-Sig" not in rendered
        assert url not in rendered


class TestUrlKeyMatchesTheHarness:
    """The key is duplicated across two container images by necessity.

    The predictor image copies only ``packages/roots/mlops/fangorn/roots/mlops/predictor/``, so the
    harness cannot import this module's constant. Pinned here because a rename
    on one side would not fail loudly — the caller would sign a URL the
    predictor never looks for, and every dataset-backed capability would refuse
    its own input at invoke time.
    """

    def test_both_sides_spell_the_key_the_same(self):
        from fangorn.roots.mlops.predictor.harness import DATASET_URL_KEY as harness_key

        assert harness_key == DATASET_URL_KEY
