"""``20261026001401``: strip ``grant_id`` and tie runs to their script.

Two repairs on entmoot's script tables, both database behaviour:

- ``schedule_context - 'grant_id'`` on every stored object that carries the key
  (Warden's delegation grants are retired, so it could only be null), leaving
  every other key, a NULL context and a non-object value as found;
- ``fk_execution_records_script``: a composite FK to ``scripts (workspace_id,
  id)`` with ``ON DELETE SET NULL (script_id)``, after nulling every run whose
  script no longer exists — including an id that exists only in *another*
  workspace, which an id-only check would wrongly keep.

The database is the real dbmate-managed schema (``dbmate_harness``): migrated to
the version before this one, seeded with the rows a live database holds, then
migrated on by dbmate exactly as ``db-init`` applies it. Locally:

    FANGORN_TEST_DATABASE_URL=postgres://postgres:postgres@localhost:55432/postgres \\
        uv run pytest packages/tests/migrations/test_execution_script_fk.py
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import asyncpg
import pytest

from packages.tests.migrations.dbmate_harness import (
    managed_db,
    migrate,
    migration_reports,
    migration_section,
    rollback,
    version_before,
)

WS = "ws-fk"
OTHER_WS = "ws-other"

#: The migration under test.
VERSION = "20261026001401"
FK = "fk_execution_records_script"

database = managed_db(up_to=version_before(VERSION))

#: A context as ScriptScheduler wrote it before this change.
LEGACY_CONTEXT = {
    "principal_id": "user-1",
    "principal_type": "user",
    "workspace_id": WS,
    "scopes": ["execute", "read"],
    "grant_id": None,
    "delegate_id": "entmoot-scheduler",
    "resource_type": "script",
    "resource_id": "s-legacy",
}


@pytest.fixture
async def conn(database) -> AsyncIterator[asyncpg.Connection]:
    """A raw superuser connection (no codec): jsonb is bound and read as text."""
    connection = await asyncpg.connect(database)
    try:
        yield connection
    finally:
        await connection.close()


async def _script(
    conn: asyncpg.Connection,
    script_id: str,
    context: str | None = None,
    workspace_id: str = WS,
) -> None:
    await conn.execute(
        "INSERT INTO entmoot.scripts (workspace_id, id, name, code, "
        "schedule_context) VALUES ($1, $2::varchar, $2::varchar, 'pass', $3::jsonb)",
        workspace_id,
        script_id,
        context,
    )


async def _run(
    conn: asyncpg.Connection, run_id: str, script_id: str | None, ws: str = WS
) -> None:
    await conn.execute(
        "INSERT INTO entmoot.execution_records (id, user_id, workspace_id, "
        "started_at, status, input_messages, script_id) "
        "VALUES ($1, 'user-1', $2, NOW(), 'completed', '[]'::jsonb, $3)",
        run_id,
        ws,
        script_id,
    )


async def _seed(conn: asyncpg.Connection) -> None:
    """The shapes a live database holds at the prior version."""
    await _script(conn, "s-legacy", json.dumps(LEGACY_CONTEXT))
    await _script(conn, "s-clean", json.dumps({"principal_id": "user-1"}))
    await _script(conn, "s-unscheduled")
    await _script(conn, "s-scalar", json.dumps("grant_id"))
    await _script(conn, "s-elsewhere", workspace_id=OTHER_WS)
    await _run(conn, "run-linked", "s-legacy")
    await _run(conn, "run-chat", None)
    await _run(conn, "run-deleted", "s-gone")
    # The id exists — in another workspace. Only the composite key sees that
    # this run's script is gone.
    await _run(conn, "run-wrong-ws", "s-elsewhere")


async def _contexts(conn: asyncpg.Connection) -> dict[str, object]:
    return {
        r["id"]: None if r["c"] is None else json.loads(r["c"])
        for r in await conn.fetch(
            "SELECT id, schedule_context::text AS c FROM entmoot.scripts "
            "WHERE workspace_id = $1",
            WS,
        )
    }


async def _links(conn: asyncpg.Connection) -> dict[str, str | None]:
    return {
        r["id"]: r["script_id"]
        for r in await conn.fetch("SELECT id, script_id FROM entmoot.execution_records")
    }


async def _fk(conn: asyncpg.Connection) -> asyncpg.Record | None:
    return await conn.fetchrow(
        "SELECT convalidated, pg_get_constraintdef(oid) AS def FROM pg_constraint "
        "WHERE conname = $1 AND conrelid = 'entmoot.execution_records'::regclass",
        FK,
    )


async def _run_section(conn: asyncpg.Connection, section: str = "up") -> list[str]:
    """Run a shipped section verbatim by hand; return the messages it raised."""
    notices: list[str] = []

    def _listener(_conn, message) -> None:
        notices.append(message.message)

    conn.add_log_listener(_listener)
    try:
        await conn.execute(migration_section(VERSION, section))
    finally:
        conn.remove_log_listener(_listener)
    return notices


class TestGrantIdStrip:
    async def test_strips_the_key_and_nothing_else(self, database, conn):
        await _seed(conn)

        await migrate(database, up_to=VERSION)

        contexts = await _contexts(conn)
        expected = {k: v for k, v in LEGACY_CONTEXT.items() if k != "grant_id"}
        assert contexts["s-legacy"] == expected
        assert contexts["s-clean"] == {"principal_id": "user-1"}
        assert contexts["s-unscheduled"] is None
        # A scalar is not an object; `-` would raise on it, so it is left alone.
        assert contexts["s-scalar"] == "grant_id"


class TestExecutionScriptFk:
    async def test_nulls_runs_whose_script_is_gone(self, database, conn):
        await _seed(conn)

        await migrate(database, up_to=VERSION)

        assert await _links(conn) == {
            "run-linked": "s-legacy",
            "run-chat": None,
            "run-deleted": None,
            "run-wrong-ws": None,
        }

    async def test_the_constraint_is_composite_validated_and_set_null(
        self, database, conn
    ):
        await migrate(database, up_to=VERSION)

        fk = await _fk(conn)
        assert fk is not None and fk["convalidated"] is True
        assert fk["def"] == (
            "FOREIGN KEY (workspace_id, script_id) REFERENCES "
            "entmoot.scripts(workspace_id, id) ON DELETE SET NULL (script_id)"
        )

    async def test_deleting_a_script_keeps_its_runs_unlinked(self, database, conn):
        await _seed(conn)
        await migrate(database, up_to=VERSION)

        await conn.execute(
            "DELETE FROM entmoot.scripts WHERE workspace_id = $1 AND id = 's-legacy'",
            WS,
        )

        assert (await _links(conn))["run-linked"] is None

    async def test_a_dangling_link_is_rejected_after(self, database, conn):
        await migrate(database, up_to=VERSION)

        with pytest.raises(asyncpg.ForeignKeyViolationError) as excinfo:
            await _run(conn, "run-new", "s-never-saved")
        assert excinfo.value.constraint_name == FK


class TestCountsIdempotenceAndDown:
    async def test_logs_the_counts(self, conn):
        await _seed(conn)

        notices = await _run_section(conn)

        assert "scripts: stripped grant_id from 1 schedule_context rows" in notices
        assert "execution_records: nulled 2 dangling script_id values" in notices
        assert await migration_reports(conn, VERSION) == [
            "scripts: stripped grant_id from 1 schedule_context rows",
            "execution_records: nulled 2 dangling script_id values",
        ]

    async def test_a_second_run_changes_nothing(self, database, conn):
        await _seed(conn)
        await migrate(database, up_to=VERSION)
        contexts, links = await _contexts(conn), await _links(conn)

        notices = await _run_section(conn)

        assert await _contexts(conn) == contexts
        assert await _links(conn) == links
        assert "scripts: stripped grant_id from 0 schedule_context rows" in notices
        assert "execution_records: nulled 0 dangling script_id values" in notices
        assert (await _fk(conn))["convalidated"] is True

    async def test_rollback_drops_only_the_constraint(self, database, conn):
        await _seed(conn)
        await migrate(database, up_to=VERSION)
        contexts, links = await _contexts(conn), await _links(conn)

        await rollback(database)

        assert await _fk(conn) is None
        # Nothing to restore: the key was always null, the ids named nothing.
        assert await _contexts(conn) == contexts
        assert await _links(conn) == links
        # And the schema migrates forward again cleanly.
        await migrate(database, up_to=VERSION)
        assert (await _fk(conn))["convalidated"] is True

    async def test_both_sections_leave_the_session_role_reset(self, conn):
        before = await conn.fetchval("SELECT current_user")

        await _run_section(conn)
        assert await conn.fetchval("SELECT current_user") == before
        await _run_section(conn, "down")
        assert await conn.fetchval("SELECT current_user") == before
