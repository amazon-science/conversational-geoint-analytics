"""Warden's pool goes through :func:`fangorn.heartwood.db.build_pool` unchanged.

Warden's pool config (``min_size=0``, ``timeout=10``, ``command_timeout=10``)
is the guard against the RDS-Proxy handshake lock-starvation that once cascaded
into 504s. Moving the pool onto the shared factory must leave the kwargs
``asyncpg.create_pool`` receives exactly as they were, with ``application_name``
as the one addition.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI

DSN = "postgresql://warden_user:pw@db.host:5432/fangorn"


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch):
    """Run warden's lifespan with create_pool captured; yield (create, build)."""
    monkeypatch.setenv("WARDEN_DATABASE_URL", DSN)
    monkeypatch.setenv("WARDEN_DB_POOL_SIZE", "7")

    from fangorn.heartwood.db import pool as pool_module
    from fangorn.warden.api import main

    pool = MagicMock()
    pool.close = AsyncMock()
    with (
        patch.object(
            pool_module.asyncpg,
            "create_pool",
            new_callable=AsyncMock,
            return_value=pool,
        ) as mock_create,
        patch.object(main, "build_pool", wraps=main.build_pool) as spy_build,
        patch.object(main, "JWTValidator") as mock_validator,
        patch.object(main, "configure_tracing"),
        patch.object(main, "shutdown_tracing"),
    ):
        mock_validator.return_value.warm_cache = MagicMock()
        yield main, mock_create, spy_build


class TestWardenPoolConfig:
    async def test_lifespan_builds_the_pool_through_the_factory(self, captured) -> None:
        main, _, spy_build = captured
        async with main.lifespan(FastAPI()):
            pass

        spy_build.assert_awaited_once()

    async def test_create_pool_kwargs_match_the_previous_inline_call(
        self, captured
    ) -> None:
        main, mock_create, _ = captured
        async with main.lifespan(FastAPI()):
            pass

        kwargs = mock_create.call_args.kwargs
        init = kwargs.pop("init")
        assert kwargs == {
            "dsn": DSN,
            "min_size": 0,
            "max_size": 7,
            "timeout": 10,
            "command_timeout": 10,
            "server_settings": {
                "search_path": "warden",
                "application_name": "warden",
            },
        }

        conn = MagicMock()
        conn.set_type_codec = AsyncMock()
        await init(conn)
        assert conn.set_type_codec.call_args.args == ("jsonb",)
