"""``20261027000001``: the message store's id columns hold scheduled-run ids.

A scheduled run's execution id (``sched-`` + 32 hex = 38 chars) is its chat id
and its response message's id, but ``sessions.chat_id``, ``messages.chat_id``,
``messages.message_id`` and ``messages.parent_id`` were ``VARCHAR(21)`` — the
nanoid width — so every write for the run raised and none of its messages were
kept. The migration widens all four to ``VARCHAR(64)``.

The database is the real dbmate-managed schema (``dbmate_harness``), written
through the real ``PostgresSessionStore`` as ``entmoot_user``. Locally:

    FANGORN_TEST_DATABASE_URL=postgres://postgres:postgres@localhost:55432/postgres \\
        uv run pytest packages/tests/migrations/test_widen_message_store_ids.py
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import asyncpg
import pytest

from fangorn.entmoot.domain.models.chat import Message
from fangorn.entmoot.domain.models.execution import STORABLE_ID_MAX_LENGTH
from fangorn.entmoot.infrastructure.persistence.session_store import (
    PostgresSessionStore,
)
from fangorn.entmoot.scheduler import SchedulerService
from fangorn.heartwood.db import build_pool
from packages.tests.migrations.dbmate_harness import (
    SERVICE_PASSWORD,
    dsn_for,
    managed_db,
    migrate,
    migration_section,
    rollback,
    version_before,
)

#: The migration under test.
VERSION = "20261027000001"

#: The schema as it ships: every migration applied.
migrated = managed_db(name="migrated", migrated=True)

#: The schema one version before the migration under test.
database = managed_db(up_to=version_before(VERSION))

#: The message store's id columns, as ``(table, column)``.
ID_COLUMNS = (
    ("sessions", "chat_id"),
    ("messages", "chat_id"),
    ("messages", "message_id"),
    ("messages", "parent_id"),
)

#: A nanoid-width id, the only shape the old columns could hold.
NANOID_CHAT = "c" * 21


def _scheduled_id() -> str:
    """A scheduled run's execution id, from the generator itself."""
    script = {
        "id": "script-1",
        "workspace_id": "ws-sched",
        "schedule_context": {"workspace_id": "ws-sched"},
    }
    return SchedulerService._execution_id(script, "2026-10-27T09:00")


@pytest.fixture
async def conn(database) -> AsyncIterator[asyncpg.Connection]:
    """A raw superuser connection to the pre-migration database."""
    connection = await asyncpg.connect(database)
    try:
        yield connection
    finally:
        await connection.close()


async def _store(dsn: str) -> tuple[PostgresSessionStore, asyncpg.Pool]:
    """The store an entmoot process builds, connected as ``entmoot_user``."""
    pool = await build_pool(
        dsn_for(dsn, user="entmoot_user", password=SERVICE_PASSWORD),
        search_path="entmoot",
        max_size=1,
    )
    return PostgresSessionStore(pool=pool), pool


async def _persist_scheduled_run(store: PostgresSessionStore, run_id: str) -> None:
    """Write what ``EventPersistence`` writes for a scheduled run, plus a reply.

    The run's chat id and response message id are both its execution id; a
    follow-up turn in that chat names the response as its parent.
    """
    await store.ensure_session(run_id, "user-1", "ws-sched")
    await store.create_message(
        Message(message_id=run_id, chat_id=run_id, kind="response")
    )
    await store.create_message(
        Message(chat_id=run_id, parent_id=run_id, kind="request")
    )


async def _widths(conn: asyncpg.Connection) -> dict[tuple[str, str], int | None]:
    rows = await conn.fetch(
        "SELECT table_name, column_name, character_maximum_length "
        "FROM information_schema.columns WHERE table_schema = 'entmoot' "
        "AND (table_name, column_name) IN (('sessions', 'chat_id'), "
        "('messages', 'chat_id'), ('messages', 'message_id'), "
        "('messages', 'parent_id'))"
    )
    return {
        (r["table_name"], r["column_name"]): r["character_maximum_length"] for r in rows
    }


class TestAScheduledRunPersists:
    async def test_its_messages_are_stored_and_read_back(self, migrated):
        run_id = _scheduled_id()
        assert len(run_id) == 38
        store, pool = await _store(migrated)
        try:
            await _persist_scheduled_run(store, run_id)

            messages = await store.get_session_messages(run_id)
        finally:
            await pool.close()

        assert [m.kind for m in messages] == ["response", "request"]
        assert messages[0].message_id == run_id
        assert messages[1].parent_id == run_id

    async def test_every_id_column_matches_the_api_limit(self, migrated):
        conn = await asyncpg.connect(migrated)
        try:
            widths = await _widths(conn)
        finally:
            await conn.close()

        assert widths == dict.fromkeys(ID_COLUMNS, STORABLE_ID_MAX_LENGTH)

    async def test_an_id_wider_than_the_columns_is_still_rejected(self, migrated):
        store, pool = await _store(migrated)
        try:
            with pytest.raises(asyncpg.StringDataRightTruncationError):
                await store.ensure_session(
                    "s" * (STORABLE_ID_MAX_LENGTH + 1), "user-1", "ws-sched"
                )
        finally:
            await pool.close()


class TestLegacyRowsAndRollback:
    async def test_the_old_width_rejects_a_scheduled_run(self, database):
        store, pool = await _store(database)
        try:
            with pytest.raises(asyncpg.StringDataRightTruncationError):
                await store.ensure_session(_scheduled_id(), "user-1", "ws-sched")
        finally:
            await pool.close()

    async def test_existing_rows_and_the_foreign_key_survive(self, database, conn):
        store, pool = await _store(database)
        try:
            await store.ensure_session(NANOID_CHAT, "user-1", "ws-sched")
            await store.create_message(
                Message(message_id="m" * 21, chat_id=NANOID_CHAT)
            )
        finally:
            await pool.close()

        await migrate(database, up_to=VERSION)

        assert (
            await conn.fetchval(
                "SELECT count(*) FROM entmoot.messages WHERE chat_id = $1", NANOID_CHAT
            )
            == 1
        )
        await conn.execute(
            "DELETE FROM entmoot.sessions WHERE chat_id = $1", NANOID_CHAT
        )
        # ON DELETE CASCADE still holds across the widened key.
        assert await conn.fetchval("SELECT count(*) FROM entmoot.messages") == 0
        with pytest.raises(asyncpg.ForeignKeyViolationError):
            await conn.execute(
                "INSERT INTO entmoot.messages (message_id, chat_id, kind) "
                "VALUES ($1, $1, 'response')",
                _scheduled_id(),
            )

    async def test_rollback_restores_the_nanoid_width(self, database, conn):
        await migrate(database, up_to=VERSION)

        await rollback(database)

        assert await _widths(conn) == dict.fromkeys(ID_COLUMNS, 21)
        await migrate(database, up_to=VERSION)
        assert await _widths(conn) == dict.fromkeys(ID_COLUMNS, 64)

    async def test_rollback_refuses_while_a_wide_id_is_stored(self, database, conn):
        await migrate(database, up_to=VERSION)
        store, pool = await _store(database)
        try:
            await _persist_scheduled_run(store, _scheduled_id())
        finally:
            await pool.close()

        with pytest.raises(asyncpg.RaiseError, match="wider than 21"):
            await conn.execute(migration_section(VERSION, "down"))

        # Nothing was narrowed or lost.
        assert await _widths(conn) == dict.fromkeys(ID_COLUMNS, 64)
        assert await conn.fetchval("SELECT count(*) FROM entmoot.messages") == 2

    async def test_both_sections_leave_the_session_role_reset(self, conn):
        before = await conn.fetchval("SELECT current_user")

        await conn.execute(migration_section(VERSION, "up"))
        assert await conn.fetchval("SELECT current_user") == before
        await conn.execute(migration_section(VERSION, "down"))
        assert await conn.fetchval("SELECT current_user") == before
