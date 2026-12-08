"""``log_execution`` survives a script deleted mid-run.

``20261026001401`` adds ``fk_execution_records_script``: an execution row's
``script_id`` must name a live ``scripts`` row, and deleting the script nulls it.
A run's record is written at enqueue and again at every flush, so the script can
vanish in between — or the interactive path can be handed an id that was never
saved. The run happened either way, so its record must still land, just without
the link; failing the write would lose the run's audit row entirely.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import asyncpg
import pytest

from fangorn.entmoot.domain.models.agent import ExecutionRecord
from fangorn.entmoot.infrastructure.persistence.postgres_store import PostgresAgentStore

#: Positional index of ``script_id`` in the upsert's bind arguments ($16).
SCRIPT_ID_ARG = 16


def _fk_violation(constraint: str) -> asyncpg.ForeignKeyViolationError:
    """The error asyncpg raises for a failed FK check on ``constraint``."""
    return asyncpg.exceptions.PostgresError.new({
        "C": "23503",
        "M": "insert violates foreign key",
        "n": constraint,
    })


def _store(conn: MagicMock) -> PostgresAgentStore:
    @asynccontextmanager
    async def _acquire():
        yield conn

    pool = MagicMock()
    pool.acquire = _acquire
    return PostgresAgentStore(pool=pool)


def _record(script_id: str | None = "scr-gone") -> ExecutionRecord:
    return ExecutionRecord(
        id="exec-1",
        user_id="user-1",
        workspace_id="ws-1",
        started_at=datetime(2026, 10, 1, tzinfo=UTC),
        status="completed",
        execution_mode="script",
        input_messages=[],
        script_id=script_id,
    )


class TestLogExecutionScriptFk:
    @pytest.mark.asyncio
    async def test_a_deleted_script_records_the_run_unlinked(self) -> None:
        conn = MagicMock()
        conn.execute = AsyncMock(
            side_effect=[_fk_violation("fk_execution_records_script"), "INSERT 0 1"]
        )

        assert await _store(conn).log_execution(_record()) == "exec-1"

        first, retry = conn.execute.await_args_list
        assert first.args[SCRIPT_ID_ARG] == "scr-gone"
        assert retry.args[SCRIPT_ID_ARG] is None
        # Same statement both times — only the link is dropped.
        assert retry.args[0] == first.args[0]

    @pytest.mark.asyncio
    async def test_a_live_script_writes_once_with_its_link(self) -> None:
        conn = MagicMock()
        conn.execute = AsyncMock(return_value="INSERT 0 1")

        await _store(conn).log_execution(_record("scr-live"))

        assert conn.execute.await_count == 1
        assert conn.execute.await_args.args[SCRIPT_ID_ARG] == "scr-live"

    @pytest.mark.asyncio
    async def test_other_foreign_key_violations_still_raise(self) -> None:
        """Only the script link is optional; anything else is a real fault."""
        conn = MagicMock()
        conn.execute = AsyncMock(side_effect=_fk_violation("fk_something_else"))

        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await _store(conn).log_execution(_record())
        assert conn.execute.await_count == 1
