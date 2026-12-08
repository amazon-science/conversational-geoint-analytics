"""PostgresWorkspaceSkillStore over a faked asyncpg pool.

Pins the store's SQL text, binds and row mapping under ``make unit`` with no
PostgreSQL: every statement is scoped by ``workspace_id``, a create takes the
per-workspace advisory lock and enforces the cap before it inserts, a duplicate
name maps to ``SkillAlreadyExistsError``, and the compare-and-swap update keys
on ``(workspace_id, name)``.

Known gaps (the database's to decide, uncovered by any integration test): the
name CHECK and the per-workspace uniqueness of the primary key (both covered by
``packages/tests/migrations/test_create_entmoot_workspace_skills.py``), that
the advisory lock actually serializes two racing creates at the cap, and that
revisions come from the shared ``agent_context_revisions`` sequence.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import asyncpg
import pytest

from fangorn.entmoot.domain.interfaces.skill_store import (
    SkillAlreadyExistsError,
    SkillNotFoundError,
)
from fangorn.entmoot.domain.interfaces.workspace_skill_store import (
    WorkspaceSkillLimitError,
)
from fangorn.entmoot.domain.models.workspace_skill import WorkspaceSkillCreate
from fangorn.entmoot.infrastructure.persistence.postgres_workspace_skills import (
    PostgresWorkspaceSkillStore,
)


def _row(**overrides) -> dict:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    row = {
        "workspace_id": "ws-a",
        "name": "port-calls",
        "description": "d",
        "instructions": "i",
        "sdk_scopes": [],
        "lead_only": False,
        "enabled": True,
        "revision": 7,
        "created_by": "owner",
        "updated_by": "owner",
        "created_at": now,
        "updated_at": now,
    }
    row.update(overrides)
    return row


@pytest.fixture
def conn() -> AsyncMock:
    connection = AsyncMock()
    transaction = MagicMock()
    transaction.__aenter__ = AsyncMock(return_value=None)
    transaction.__aexit__ = AsyncMock(return_value=None)
    connection.transaction = MagicMock(return_value=transaction)
    return connection


@pytest.fixture
def store(conn: AsyncMock) -> PostgresWorkspaceSkillStore:
    acquire = MagicMock()
    acquire.__aenter__ = AsyncMock(return_value=conn)
    acquire.__aexit__ = AsyncMock(return_value=None)
    pool = MagicMock()
    pool.acquire.return_value = acquire
    return PostgresWorkspaceSkillStore(pool=pool)


def _create() -> WorkspaceSkillCreate:
    return WorkspaceSkillCreate(name="port-calls", description="d", instructions="i")


class TestReads:
    async def test_list_all_is_scoped_and_ordered(self, store, conn) -> None:
        conn.fetch.return_value = [_row()]

        skills = await store.list_all("ws-a")

        sql, *params = conn.fetch.await_args.args
        assert "WHERE workspace_id = $1 ORDER BY name" in sql
        assert params == ["ws-a"]
        assert [s.name for s in skills] == ["port-calls"]
        assert skills[0].workspace_id == "ws-a"

    async def test_list_enabled_filters_enabled_in_the_workspace(
        self, store, conn
    ) -> None:
        conn.fetch.return_value = []

        await store.list_enabled("ws-a")

        sql, *params = conn.fetch.await_args.args
        assert "workspace_id = $1 AND enabled" in " ".join(sql.split())
        assert params == ["ws-a"]

    async def test_get_keys_on_workspace_and_name(self, store, conn) -> None:
        conn.fetchrow.return_value = None

        assert await store.get("ws-a", "port-calls") is None

        sql, *params = conn.fetchrow.await_args.args
        assert "WHERE workspace_id = $1 AND name = $2" in sql
        assert params == ["ws-a", "port-calls"]


class TestCreate:
    async def test_locks_counts_then_inserts_in_one_transaction(
        self, store, conn
    ) -> None:
        conn.fetchval.return_value = 0
        conn.fetchrow.return_value = _row()

        skill = await store.create("ws-a", _create(), actor="owner", max_skills=50)

        conn.transaction.assert_called_once()
        lock_sql, lock_key = conn.execute.await_args.args
        assert "pg_advisory_xact_lock" in lock_sql
        assert lock_key.endswith("ws-a")
        count_sql, count_ws = conn.fetchval.await_args.args
        assert "WHERE workspace_id = $1" in count_sql
        assert count_ws == "ws-a"
        insert_sql, *binds = conn.fetchrow.await_args.args
        assert "INSERT INTO workspace_skills" in insert_sql
        assert binds == ["ws-a", "port-calls", "d", "i", [], False, True, "owner"]
        assert skill.revision == 7

    async def test_at_the_cap_raises_and_inserts_nothing(self, store, conn) -> None:
        conn.fetchval.return_value = 50

        with pytest.raises(WorkspaceSkillLimitError):
            await store.create("ws-a", _create(), actor="owner", max_skills=50)

        conn.fetchrow.assert_not_awaited()

    async def test_a_duplicate_name_is_already_exists(self, store, conn) -> None:
        conn.fetchval.return_value = 0
        conn.fetchrow.side_effect = asyncpg.UniqueViolationError("dup")

        with pytest.raises(SkillAlreadyExistsError):
            await store.create("ws-a", _create(), actor="owner", max_skills=50)


class TestUpdateAndDelete:
    async def test_update_swaps_on_the_composite_key(self, store, conn) -> None:
        conn.fetchrow.return_value = _row(revision=8)

        skill = await store.update(
            "ws-a",
            "port-calls",
            {"enabled": False},
            expected_revision=7,
            actor="owner",
        )

        sql, *binds = conn.fetchrow.await_args.args
        flat = " ".join(sql.split())
        assert "WHERE workspace_id = $1 AND name = $2 AND revision = $3" in flat
        assert binds[:4] == ["ws-a", "port-calls", 7, "owner"]
        assert skill.revision == 8

    async def test_update_of_a_missing_skill_is_not_found(self, store, conn) -> None:
        conn.fetchrow.return_value = None
        conn.fetchval.return_value = None

        with pytest.raises(SkillNotFoundError):
            await store.update(
                "ws-a",
                "port-calls",
                {"enabled": False},
                expected_revision=7,
                actor="owner",
            )

    async def test_delete_is_scoped_and_reports_a_miss(self, store, conn) -> None:
        conn.execute.return_value = "DELETE 0"

        assert await store.delete("ws-a", "port-calls") is False

        sql, *params = conn.execute.await_args.args
        assert "WHERE workspace_id = $1 AND name = $2" in sql
        assert params == ["ws-a", "port-calls"]
