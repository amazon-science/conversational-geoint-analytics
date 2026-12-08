"""Tests for fangorn.heartwood.db.build_pool_kwargs (IAM database auth seam)."""

import asyncio
import inspect
import threading
from unittest.mock import MagicMock

import asyncpg
import pytest
from asyncpg import connect_utils

from fangorn.heartwood.db import build_pool_kwargs
from fangorn.heartwood.db import iam as iam_module

PROXY_DSN = (
    "postgresql://warden_user:oldpassword@fangorn-integ-db-proxy.example:5432/"
    "fangorn?sslmode=require&options=-csearch_path%3Dwarden"
)


class TestOffPath:
    """When iam_auth is False the helper must be a byte-for-byte no-op."""

    def test_off_returns_only_dsn(self):
        assert build_pool_kwargs(PROXY_DSN) == {"dsn": PROXY_DSN}

    def test_off_is_default(self):
        # Explicit False and the default must agree.
        assert build_pool_kwargs(PROXY_DSN, iam_auth=False) == build_pool_kwargs(
            PROXY_DSN
        )

    def test_off_never_touches_boto3(self, monkeypatch):
        # Even with boto3 "absent", the off path must not raise.
        monkeypatch.setattr(iam_module, "HAS_BOTO3", False)
        assert build_pool_kwargs(PROXY_DSN, iam_auth=False) == {"dsn": PROXY_DSN}


class TestOnPath:
    """When iam_auth is True the helper adds a token provider and forces TLS."""

    @pytest.fixture
    def mock_rds_client(self, monkeypatch):
        client = MagicMock()
        client.generate_db_auth_token.return_value = "iam-token-abc123"
        boto3_mock = MagicMock()
        boto3_mock.client.return_value = client
        monkeypatch.setattr(iam_module, "boto3", boto3_mock, raising=False)
        monkeypatch.setattr(iam_module, "HAS_BOTO3", True)
        return client, boto3_mock

    def test_on_returns_dsn_password_and_ssl(self, mock_rds_client):
        kwargs = build_pool_kwargs(PROXY_DSN, iam_auth=True, region="us-east-1")
        assert kwargs["dsn"] == PROXY_DSN
        assert callable(kwargs["password"])
        assert kwargs["ssl"] == "require"

    def test_provider_is_a_coroutine_function(self, mock_rds_client):
        # asyncpg awaits an awaitable password (connect_utils._connect_addr);
        # an async provider is what keeps the blocking boto3 credential
        # refresh off the event loop.
        provider = build_pool_kwargs(PROXY_DSN, iam_auth=True)["password"]
        assert asyncio.iscoroutinefunction(provider)

    async def test_provider_runs_boto3_off_the_event_loop(self, mock_rds_client):
        client, _ = mock_rds_client
        seen: list[str] = []
        loop_thread = threading.current_thread().name

        def _record(**_kwargs):
            # botocore may block here refreshing IRSA credentials via STS.
            seen.append(threading.current_thread().name)
            return "iam-token-abc123"

        client.generate_db_auth_token.side_effect = _record
        provider = build_pool_kwargs(PROXY_DSN, iam_auth=True)["password"]
        assert await provider() == "iam-token-abc123"
        assert len(seen) == 1
        assert seen[0] != loop_thread

    async def test_password_provider_mints_token(self, mock_rds_client):
        client, _ = mock_rds_client
        kwargs = build_pool_kwargs(PROXY_DSN, iam_auth=True, region="us-east-1")
        # asyncpg awaits the provider with no arguments.
        token = await kwargs["password"]()
        assert token == "iam-token-abc123"
        client.generate_db_auth_token.assert_called_once_with(
            DBHostname="fangorn-integ-db-proxy.example",
            Port=5432,
            DBUsername="warden_user",
            Region="us-east-1",
        )

    async def test_token_targets_parsed_host_port_user(self, mock_rds_client):
        client, _ = mock_rds_client
        dsn = "postgresql://xylem_user:pw@proxy.host:6543/db"
        await build_pool_kwargs(dsn, iam_auth=True, region="eu-west-1")["password"]()
        call = client.generate_db_auth_token.call_args.kwargs
        assert call["DBHostname"] == "proxy.host"
        assert call["Port"] == 6543
        assert call["DBUsername"] == "xylem_user"

    async def test_region_omitted_when_none(self, mock_rds_client):
        client, boto3_mock = mock_rds_client
        await build_pool_kwargs(PROXY_DSN, iam_auth=True, region=None)["password"]()
        # boto3.client gets region_name=None (boto3 resolves from env)...
        boto3_mock.client.assert_called_once_with("rds", region_name=None)
        # ...and Region is not forced into the token call.
        assert "Region" not in client.generate_db_auth_token.call_args.kwargs

    async def test_default_port_when_absent(self, mock_rds_client):
        client, _ = mock_rds_client
        dsn = "postgresql://u:pw@hostonly/db"
        await build_pool_kwargs(dsn, iam_auth=True)["password"]()
        assert client.generate_db_auth_token.call_args.kwargs["Port"] == 5432

    async def test_client_created_once_reused_per_connection(self, mock_rds_client):
        client, boto3_mock = mock_rds_client
        provider = build_pool_kwargs(PROXY_DSN, iam_auth=True)["password"]
        await provider()
        await provider()
        # One client for the pool; a fresh token per connection.
        boto3_mock.client.assert_called_once()
        assert client.generate_db_auth_token.call_count == 2

    async def test_url_encoded_username_is_decoded(self, mock_rds_client):
        client, _ = mock_rds_client
        dsn = "postgresql://iam%40user:pw@proxy.host:5432/db"
        await build_pool_kwargs(dsn, iam_auth=True)["password"]()
        assert (
            client.generate_db_auth_token.call_args.kwargs["DBUsername"] == "iam@user"
        )


class TestErrors:
    def test_missing_boto3_raises(self, monkeypatch):
        monkeypatch.setattr(iam_module, "HAS_BOTO3", False)
        with pytest.raises(RuntimeError, match="requires boto3"):
            build_pool_kwargs(PROXY_DSN, iam_auth=True)

    @pytest.mark.parametrize(
        "dsn",
        [
            "postgresql://:pw@host:5432/db",  # no user
            "postgresql://user@/db",  # no host
        ],
    )
    def test_incomplete_dsn_raises(self, dsn, monkeypatch):
        monkeypatch.setattr(iam_module, "HAS_BOTO3", True)
        monkeypatch.setattr(iam_module, "boto3", MagicMock(), raising=False)
        with pytest.raises(ValueError, match="host and username"):
            build_pool_kwargs(dsn, iam_auth=True)


class TestAsyncpgCompatibility:
    """Pin the assumptions we make about asyncpg's password handling."""

    async def test_create_pool_accepts_callable_password_and_ssl(self, monkeypatch):
        monkeypatch.setattr(iam_module, "HAS_BOTO3", True)
        boto3_mock = MagicMock()
        boto3_mock.client.return_value.generate_db_auth_token.return_value = "t"
        monkeypatch.setattr(iam_module, "boto3", boto3_mock, raising=False)

        kwargs = build_pool_kwargs(PROXY_DSN, iam_auth=True, region="us-east-1")
        # create_pool() builds a Pool object without connecting (lazy). This
        # asserts the signature accepts our kwargs together — no DB needed.
        pool = asyncpg.create_pool(**kwargs, min_size=0, max_size=1)
        assert pool is not None

    def test_asyncpg_awaits_an_awaitable_password(self):
        """An async provider only works because asyncpg awaits the result.

        ``_connect_addr`` calls ``params.password()`` and awaits the result if
        it is awaitable. If a future asyncpg drops that await, our coroutine
        would be passed to the auth handler as the password — this pins it.
        """
        source = inspect.getsource(connect_utils._connect_addr)
        assert "callable(params.password)" in source
        assert "isawaitable(password)" in source
        assert "await password" in source
