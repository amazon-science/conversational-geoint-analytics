"""IAM database-auth wiring for the warden lifespan.

Warden is the one *live* IAM opt-in service that isn't store-based: it builds
its pool inline in ``lifespan`` (``warden/api/main.py``) rather than through a
store class, so it didn't get the wiring test the six store call sites did.

It's also the most exposed: it's in ``DB_PROXY_SERVICE_USERS``, ``warden.yaml``
injects ``WARDEN_DB_IAM_AUTH``, and its pool uses ``min_size=0`` — so token
minting lands on the request path, not just at startup.

Same rationale as the store tests: a dropped or swapped ``iam_auth``/``region``
argument silently reverts to password auth (or drops TLS) with no error, and
unit CI is the only gate because the toggle is off in dev.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI

PROXY_DSN = "postgresql://warden_user:unused@proxy.host:5432/fangorn"


def _mock_pool() -> MagicMock:
    """Pool mock whose close() is awaitable — the lifespan awaits it on exit."""
    pool = MagicMock()
    pool.close = AsyncMock()
    return pool


async def _run_lifespan(monkeypatch: pytest.MonkeyPatch, **env: str) -> dict:
    """Drive warden's lifespan with a mocked pool; return create_pool's kwargs.

    Everything the lifespan touches besides the pool (JWKS warm, tracing) is
    stubbed — this test is only about the create_pool call.
    """
    monkeypatch.setenv("WARDEN_DATABASE_URL", PROXY_DSN)
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    from fangorn.warden.api import main

    app = FastAPI()
    with (
        patch(
            "fangorn.heartwood.db.pool.asyncpg.create_pool",
            new_callable=AsyncMock,
            return_value=_mock_pool(),
        ) as mock_create,
        patch.object(main, "JWTValidator") as mock_validator,
        patch.object(main, "configure_tracing"),
        patch.object(main, "shutdown_tracing"),
        patch("fangorn.heartwood.db.iam.boto3") as mock_boto3,
    ):
        mock_validator.return_value.warm_cache = MagicMock()
        mock_boto3.client.return_value.generate_db_auth_token.return_value = "tok"
        async with main.lifespan(app):
            pass

    return mock_create.call_args.kwargs


class TestIamAuthOff:
    """Off is the default; warden must connect with the plain DSN."""

    async def test_default_passes_dsn_only(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        kwargs = await _run_lifespan(monkeypatch)

        assert kwargs["dsn"] == PROXY_DSN
        assert "password" not in kwargs
        assert "ssl" not in kwargs

    async def test_explicit_off_passes_dsn_only(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        kwargs = await _run_lifespan(
            monkeypatch, WARDEN_DB_IAM_AUTH="false", WARDEN_DB_REGION="us-east-1"
        )

        assert kwargs["dsn"] == PROXY_DSN
        assert "password" not in kwargs
        assert "ssl" not in kwargs


class TestIamAuthOn:
    """On must add a token provider + TLS without disturbing the pool config."""

    async def test_forwards_iam_auth_and_region(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        kwargs = await _run_lifespan(
            monkeypatch, WARDEN_DB_IAM_AUTH="true", WARDEN_DB_REGION="us-east-1"
        )

        assert kwargs["dsn"] == PROXY_DSN
        assert callable(kwargs["password"])
        assert kwargs["ssl"] == "require"

    async def test_preserves_the_outage_guard_pool_settings(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The kwargs that bound every blocking path must survive the seam.

        `min_size=0` + `timeout` are the #439 / 504-cascade guards; IAM auth
        must not quietly displace them.
        """
        kwargs = await _run_lifespan(
            monkeypatch, WARDEN_DB_IAM_AUTH="true", WARDEN_DB_REGION="us-east-1"
        )

        assert kwargs["min_size"] == 0
        assert kwargs["timeout"] == 10
        assert kwargs["command_timeout"] == 10
        assert kwargs["server_settings"]["search_path"] == "warden"
        assert callable(kwargs["init"])

    async def test_token_minted_for_the_dsn_user(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("WARDEN_DATABASE_URL", PROXY_DSN)
        monkeypatch.setenv("WARDEN_DB_IAM_AUTH", "true")
        monkeypatch.setenv("WARDEN_DB_REGION", "eu-west-1")

        from fangorn.warden.api import main

        app = FastAPI()
        with (
            patch(
                "fangorn.heartwood.db.pool.asyncpg.create_pool",
                new_callable=AsyncMock,
                return_value=_mock_pool(),
            ) as mock_create,
            patch.object(main, "JWTValidator") as mock_validator,
            patch.object(main, "configure_tracing"),
            patch.object(main, "shutdown_tracing"),
            patch("fangorn.heartwood.db.iam.boto3") as mock_boto3,
        ):
            mock_validator.return_value.warm_cache = MagicMock()
            client = mock_boto3.client.return_value
            client.generate_db_auth_token.return_value = "tok"
            async with main.lifespan(app):
                pass

            # asyncpg awaits the provider once per new connection. With
            # min_size=0 the first mint happens on a request, not at startup.
            assert await mock_create.call_args.kwargs["password"]() == "tok"

        client.generate_db_auth_token.assert_called_once_with(
            DBHostname="proxy.host",
            Port=5432,
            DBUsername="warden_user",
            Region="eu-west-1",
        )
