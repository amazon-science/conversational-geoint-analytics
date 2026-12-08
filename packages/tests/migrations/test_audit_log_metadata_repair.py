"""Double-encoded audit-log metadata: the index migration and warden's repair.

Before the shared jsonb codec, warden's pool registered a codec *and* the audit
store ``json.dumps``-ed metadata before binding it, so every
``authorization_audit_log.metadata`` value was encoded twice and landed as a
jsonb string scalar (``'"{}"'``) rather than an object. The store now binds the
dict, so new rows are objects.

The existing rows are every row of an unbounded table, so the pre-upgrade hook
does not rewrite them: ``20261026001201`` only builds a partial index over the
string-scalar rows and reports how many there are, and
``PostgresAuditStore.repair_legacy_metadata`` unwraps them after startup in
short, id-keyed transactions. Both are database behaviour — ``jsonb_typeof``,
``#>> '{}'`` unwrapping a scalar, ``pg_input_is_valid``, ``SKIP LOCKED`` — so
they run against the real dbmate-managed schema, with rows seeded the way the
old warden wrote them (codec-encoded ``json.dumps`` output). Locally:

    FANGORN_TEST_DATABASE_URL=postgres://postgres:postgres@localhost:55432/postgres \\
        uv run pytest packages/tests/migrations/test_audit_log_metadata_repair.py
"""

from __future__ import annotations

import asyncio
import json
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
VERSION = "20261026001201"
INDEX = "idx_audit_log_string_metadata"

database = managed_db(up_to=version_before(VERSION))


@pytest.fixture
async def conn(database) -> AsyncIterator[asyncpg.Connection]:
    """A raw superuser connection (no codec) to the managed schema.

    Raw so what is asserted is the stored jsonb itself, not a decoded view of
    it. The schema is one migration short of the one under test.
    """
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
        max_size=3,
        init=register_jsonb_codec,
        server_settings={"search_path": "warden"},
    )
    try:
        yield PostgresAuditStore(pool)
    finally:
        await pool.close()


async def _seed_legacy(dsn: str, rows: dict[str, dict | None]) -> None:
    """Write rows exactly as the pre-fix warden did: codec + ``json.dumps``."""
    legacy = await asyncpg.connect(dsn, server_settings={"search_path": "warden"})
    try:
        await legacy.set_type_codec(
            "jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
        )
        await legacy.executemany(
            "INSERT INTO authorization_audit_log (id, principal_id, decision, "
            "metadata) VALUES ($1, 'user-1', 'allowed', $2)",
            [(rid, json.dumps(md or {})) for rid, md in rows.items()],
        )
    finally:
        await legacy.close()


async def _seed_raw(conn, rows: dict[str, str]) -> None:
    """Insert {id: jsonb literal} rows verbatim."""
    await conn.executemany(
        "INSERT INTO warden.authorization_audit_log (id, principal_id, decision, "
        "metadata) VALUES ($1, 'user-1', 'allowed', $2::jsonb)",
        list(rows.items()),
    )


async def _stored(conn) -> dict[str, tuple[str, object]]:
    """Every row's (jsonb_typeof, decoded value)."""
    return {
        r["id"]: (r["t"], json.loads(r["m"]))
        for r in await conn.fetch(
            "SELECT id, jsonb_typeof(metadata) AS t, metadata::text AS m "
            "FROM warden.authorization_audit_log WHERE metadata IS NOT NULL"
        )
    }


async def _index_definition(conn) -> str | None:
    return await conn.fetchval(
        "SELECT indexdef FROM pg_indexes WHERE schemaname = 'warden' "
        "AND indexname = $1",
        INDEX,
    )


LEGACY = {
    "a-empty": None,
    "b-flat": {"source": "ext_authz"},
    "c-nested": {"n": [1, {"deep": True}], "s": "x"},
    "d-flat": {"method": "GET"},
    "e-flat": {"method": "POST"},
}


class TestMigration:
    async def test_the_seed_reproduces_the_double_encoding(self, database, conn):
        """Guards the premise: without this, every other test proves nothing."""
        await _seed_legacy(database, {"a": {"source": "ext_authz"}})

        assert (await _stored(conn))["a"] == ("string", '{"source": "ext_authz"}')

    async def test_rewrites_no_row_in_the_upgrade_hook(self, database, conn):
        """The table is unbounded and every row is a string scalar: the hook
        must not rewrite it. The repair belongs to warden, in batches."""
        await _seed_legacy(database, LEGACY)
        before = await _stored(conn)

        await migrate(database, up_to=VERSION)

        assert await _stored(conn) == before

    async def test_builds_the_partial_index_the_repair_walks(self, database, conn):
        await migrate(database, up_to=VERSION)

        definition = await _index_definition(conn)
        assert definition is not None
        assert "(id)" in definition
        assert "WHERE (jsonb_typeof(metadata) = 'string'::text)" in definition

    async def test_reports_the_rows_left_for_the_repair(self, database, conn):
        await _seed_legacy(database, {"a": None, "b": {"k": 1}})
        await _seed_raw(conn, {"plain-string": '"hello"', "object": "{}"})

        await migrate(database, up_to=VERSION)

        assert await migration_reports(conn, VERSION) == [
            "authorization_audit_log: 3 string-scalar metadata rows left for "
            "warden's batched startup repair"
        ]

    async def test_a_second_run_changes_nothing(self, database, conn):
        await _seed_legacy(database, LEGACY)
        await migrate(database, up_to=VERSION)
        before = await _stored(conn)

        await conn.execute(migration_section(VERSION, "up"))

        assert await _stored(conn) == before
        assert await _index_definition(conn) is not None

    async def test_down_drops_the_index_and_keeps_repaired_rows(
        self, database, conn, store
    ):
        await _seed_legacy(database, {"a": {"k": "v"}})
        await migrate(database, up_to=VERSION)
        await store.repair_legacy_metadata(pause_seconds=0)

        await rollback(database)

        assert await _index_definition(conn) is None
        assert await _stored(conn) == {"a": ("object", {"k": "v"})}

    async def test_both_sections_leave_the_session_role_reset(self, conn):
        """A missing RESET ROLE leaves dbmate's next statement under the wrong
        role — the schema_migrations insert then fails and rolls back."""
        before = await conn.fetchval("SELECT current_user")

        await conn.execute(migration_section(VERSION, "up"))
        assert await conn.fetchval("SELECT current_user") == before
        await conn.execute(migration_section(VERSION, "down"))
        assert await conn.fetchval("SELECT current_user") == before


class TestRepair:
    @pytest.fixture(autouse=True)
    async def _migrated(self, database) -> None:
        await migrate(database, up_to=VERSION)

    async def test_unwraps_every_row_across_batches(self, database, conn, store):
        await _seed_legacy(database, LEGACY)

        repaired = await store.repair_legacy_metadata(batch_size=2, pause_seconds=0)

        assert repaired == len(LEGACY)
        assert await _stored(conn) == {
            rid: ("object", md or {}) for rid, md in LEGACY.items()
        }
        # The point of the repair: jsonb operators see the keys again.
        assert (
            await conn.fetchval(
                "SELECT metadata->>'source' FROM warden.authorization_audit_log "
                "WHERE id = 'b-flat'"
            )
            == "ext_authz"
        )
        assert (
            await conn.fetchval(
                "SELECT count(*) FROM warden.authorization_audit_log "
                "WHERE jsonb_typeof(metadata) = 'string'"
            )
            == 0
        )

    async def test_a_string_scalar_array_stays_readable_after_the_repair(
        self, conn, store
    ):
        """json.dumps of the metadata dict only ever produced an object; an
        array scalar is left as found, so the reader keeps mapping it to {}
        rather than meeting a jsonb array AuditEvent rejects."""
        await _seed_raw(conn, {"arr": '"[1, 2]"'})

        assert await store.repair_legacy_metadata(pause_seconds=0) == 0

        assert (await _stored(conn))["arr"] == ("string", "[1, 2]")
        assert [e.metadata for e in (await store.query_events())[0]] == [{}]

    async def test_leaves_healthy_and_unrepairable_rows_as_found(self, conn, store):
        """Objects are already right; a scalar that is not a JSON document was
        never written by json.dumps of a dict, so it is not guessed at — and a
        malformed one must not fail the batch it sits in."""
        rows = {
            "object": '{"k": "v"}',
            "plain-string": '"hello"',
            "broken-json": '"{oops"',
            "scalar-json": '"3"',
            "number": "3",
            "json-null": "null",
        }
        await _seed_raw(conn, rows)
        await conn.execute(
            "INSERT INTO warden.authorization_audit_log (id, principal_id, decision,"
            " metadata) VALUES ('sql-null', 'u', 'denied', NULL)"
        )

        assert await store.repair_legacy_metadata(batch_size=2, pause_seconds=0) == 0

        assert await _stored(conn) == {
            "object": ("object", {"k": "v"}),
            "plain-string": ("string", "hello"),
            "broken-json": ("string", "{oops"),
            "scalar-json": ("string", "3"),
            "number": ("number", 3),
            "json-null": ("null", None),
        }
        assert (
            await conn.fetchval(
                "SELECT metadata FROM warden.authorization_audit_log "
                "WHERE id = 'sql-null'"
            )
            is None
        )

    async def test_a_second_run_repairs_nothing(self, database, conn, store):
        await _seed_legacy(database, LEGACY)
        await store.repair_legacy_metadata(pause_seconds=0)
        after_first = await _stored(conn)

        assert await store.repair_legacy_metadata(pause_seconds=0) == 0
        assert await _stored(conn) == after_first

    async def test_concurrent_replicas_repair_each_row_once(
        self, database, conn, store
    ):
        rows = {f"row-{i:03d}": {"i": i} for i in range(60)}
        await _seed_legacy(database, rows)

        counts = await asyncio.gather(
            store.repair_legacy_metadata(batch_size=7, pause_seconds=0),
            store.repair_legacy_metadata(batch_size=7, pause_seconds=0),
        )

        assert sum(counts) == len(rows)
        assert await _stored(conn) == {rid: ("object", md) for rid, md in rows.items()}

    async def test_a_previous_image_row_after_the_repair_is_read_and_repaired(
        self, database, store
    ):
        """Rollout window / helm rollback: the old image writes another string
        scalar. The reader still returns it as a dict, the next start fixes it."""
        await store.repair_legacy_metadata(pause_seconds=0)
        await _seed_legacy(database, {"late": {"source": "old-pod"}})

        events, _ = await store.query_events()
        assert [e.metadata for e in events] == [{"source": "old-pod"}]
        assert await store.repair_legacy_metadata(pause_seconds=0) == 1

    async def test_the_background_runner_never_raises(self, database, store):
        await store._pool.close()

        await store.run_legacy_metadata_repair()
