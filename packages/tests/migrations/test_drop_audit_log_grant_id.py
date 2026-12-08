"""``20261027000002``: drop the retired ``authorization_audit_log.grant_id``.

Delegation grants are retired and warden no longer writes or reads the column;
it was kept only so a rolled-back image could still insert. The migration drops
it, reports how many non-null values went with it, and its down section re-adds
it nullable with the baseline's type.

The database is the real dbmate-managed schema (``dbmate_harness``), and the
audit write is the real ``PostgresAuditStore.record_decision`` as
``warden_user``. Locally:

    FANGORN_TEST_DATABASE_URL=postgres://postgres:postgres@localhost:55432/postgres \\
        uv run pytest packages/tests/migrations/test_drop_audit_log_grant_id.py
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import asyncpg
import pytest

from fangorn.heartwood.db import register_jsonb_codec
from fangorn.warden.audit.store import PostgresAuditStore
from packages.tests.migrations.dbmate_harness import (
    SERVICE_PASSWORD,
    dsn_for,
    managed_db,
    migrate,
    migration_reports,
    migration_section,
    rollback,
    version_before,
)

#: The migration under test.
VERSION = "20261027000002"

#: The schema one version before the migration under test.
database = managed_db(up_to=version_before(VERSION))

#: The column under test.
COLUMN = "grant_id"


@pytest.fixture
async def conn(database) -> AsyncIterator[asyncpg.Connection]:
    """A raw superuser connection to the pre-migration database."""
    connection = await asyncpg.connect(database)
    try:
        yield connection
    finally:
        await connection.close()


@pytest.fixture
async def store(database) -> AsyncIterator[PostgresAuditStore]:
    """The audit store as warden runs it: warden_user, the shared jsonb codec."""
    pool = await asyncpg.create_pool(
        dsn_for(database, user="warden_user", password=SERVICE_PASSWORD),
        min_size=0,
        max_size=2,
        init=register_jsonb_codec,
        server_settings={"search_path": "warden"},
    )
    try:
        yield PostgresAuditStore(pool)
    finally:
        await pool.close()


async def _column(conn: asyncpg.Connection) -> asyncpg.Record | None:
    """``grant_id``'s type, width and nullability, or None when absent."""
    return await conn.fetchrow(
        "SELECT data_type, character_maximum_length, is_nullable "
        "FROM information_schema.columns WHERE table_schema = 'warden' "
        "AND table_name = 'authorization_audit_log' AND column_name = $1",
        COLUMN,
    )


async def _seed_legacy(conn: asyncpg.Connection) -> None:
    """Rows as a pre-retirement warden wrote them: one under a grant, one not."""
    await conn.executemany(
        "INSERT INTO warden.authorization_audit_log "
        "(id, principal_id, decision, reason, grant_id) "
        "VALUES ($1, 'user-1', $2, $3, $4)",
        [
            ("a-granted", "allowed", "delegated", "grant-1"),
            ("b-direct", "denied", "not a member", None),
        ],
    )


async def _rows(conn: asyncpg.Connection) -> dict[str, tuple[str, str, str]]:
    return {
        r["id"]: (r["principal_id"], r["decision"], r["reason"])
        for r in await conn.fetch(
            "SELECT id, principal_id, decision, reason "
            "FROM warden.authorization_audit_log"
        )
    }


async def _record(store: PostgresAuditStore, request_id: str) -> None:
    await store.record_decision(
        principal_id="user-2",
        decision="allowed",
        principal_type="user",
        workspace_id="ws-1",
        action="read",
        resource="dataset:d-1",
        reason="member",
        delegate_id="agent-1",
        execution_id="exec-1",
        request_id=request_id,
        metadata={"source": "authorize"},
    )


async def _recorded(conn: asyncpg.Connection, request_id: str) -> int:
    return await conn.fetchval(
        "SELECT count(*) FROM warden.authorization_audit_log WHERE request_id = $1",
        request_id,
    )


class TestUp:
    async def test_the_baseline_column_exists_before(self, conn):
        """Guards the premise: the column the migration drops is really there."""
        column = await _column(conn)

        assert column is not None
        assert tuple(column) == ("character varying", 255, "YES")

    async def test_drops_the_column_and_keeps_every_row(self, database, conn):
        await _seed_legacy(conn)
        before = await _rows(conn)

        await migrate(database, up_to=VERSION)

        assert await _column(conn) is None
        assert await _rows(conn) == before

    async def test_reports_the_values_it_discards(self, database, conn):
        await _seed_legacy(conn)

        await migrate(database, up_to=VERSION)

        assert await migration_reports(conn, VERSION) == [
            "authorization_audit_log: dropped grant_id, discarding 1 non-null values"
        ]

    async def test_warden_still_records_decisions(self, database, conn, store):
        """``record_decision`` swallows failures, so the row is the proof."""
        await migrate(database, up_to=VERSION)

        await _record(store, "req-after-up")

        assert await _recorded(conn, "req-after-up") == 1

    async def test_an_insert_naming_grant_id_now_fails(self, database, conn):
        """The accepted rollback break: an image that still writes the column."""
        await migrate(database, up_to=VERSION)

        with pytest.raises(asyncpg.UndefinedColumnError, match="grant_id"):
            await _seed_legacy(conn)


class TestDown:
    async def test_rollback_restores_the_column_nullable(self, database, conn):
        await _seed_legacy(conn)
        await migrate(database, up_to=VERSION)

        await rollback(database)

        column = await _column(conn)
        assert column is not None
        assert tuple(column) == ("character varying", 255, "YES")
        # Shape only: the dropped values do not come back.
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM warden.authorization_audit_log "
                "WHERE grant_id IS NOT NULL"
            )
            == 0
        )

    async def test_warden_records_decisions_after_rollback(self, database, conn, store):
        await migrate(database, up_to=VERSION)
        await rollback(database)

        await _record(store, "req-after-down")

        assert await _recorded(conn, "req-after-down") == 1

    async def test_both_sections_leave_the_session_role_reset(self, conn):
        before = await conn.fetchval("SELECT current_user")

        await conn.execute(migration_section(VERSION, "up"))
        assert await conn.fetchval("SELECT current_user") == before
        await conn.execute(migration_section(VERSION, "down"))
        assert await conn.fetchval("SELECT current_user") == before
