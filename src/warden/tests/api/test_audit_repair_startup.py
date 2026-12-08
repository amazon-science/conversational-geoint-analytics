"""Warden's lifespan runs the audit-log metadata repair off the request path.

The repair walks an unbounded table, so startup must not wait on it, and
shutdown must cancel it before the pool closes.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import asyncpg
import pytest
from fastapi import FastAPI

DSN = "postgresql://warden_user:pw@db.host:5432/fangorn"


@pytest.fixture
def main_module(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("WARDEN_DATABASE_URL", DSN)

    from fangorn.warden.api import main

    pool = MagicMock()
    pool.close = AsyncMock()
    with (
        patch.object(
            asyncpg,
            "create_pool",
            new_callable=AsyncMock,
            return_value=pool,
        ),
        patch.object(main, "JWTValidator") as mock_validator,
        patch.object(main, "configure_tracing"),
        patch.object(main, "shutdown_tracing"),
    ):
        mock_validator.return_value.warm_cache = MagicMock()
        yield main, pool


class TestAuditRepairAtStartup:
    async def test_startup_does_not_wait_and_shutdown_cancels(
        self, main_module
    ) -> None:
        main, pool = main_module
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def _never_finishes(self) -> None:
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                assert not pool.close.await_count, "pool closed before the repair"
                cancelled.set()
                raise

        from fangorn.warden.audit.store import PostgresAuditStore

        with patch.object(
            PostgresAuditStore, "run_legacy_metadata_repair", _never_finishes
        ):
            async with main.lifespan(FastAPI()):
                await asyncio.wait_for(started.wait(), timeout=1)

        assert cancelled.is_set()
        pool.close.assert_awaited_once()
