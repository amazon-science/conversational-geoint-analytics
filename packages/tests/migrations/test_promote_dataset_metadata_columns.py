"""Promoting dataset_metadata's filter fields to columns, against PostgreSQL.

``20261026001301`` adds ``status``, ``data_expired``, ``source`` and
``structure`` to ``xylem.dataset_metadata`` as STORED generated columns derived
from the ``metadata`` blob, plus the indexes the store's predicates use. Whether
existing rows backfill, whether a malformed legacy value aborts the ALTER, and
whether the columns follow a later write of the blob are the database's
behaviour, so dbmate applies (and rolls back) the shipped migration over the
real managed schema, one version short of it (``dbmate_harness``).
"""

from __future__ import annotations

import json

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

#: The migration under test.
VERSION = "20261026001301"

COLUMNS = ("status", "data_expired", "source", "structure")
INDEXES = (
    "idx_dataset_metadata_visible",
    "idx_dataset_metadata_workspace_source",
    "idx_dataset_metadata_workspace_structure",
)

#: Blobs as legacy rows hold them: complete, hidden both ways, keys missing,
#: and data_expired in every shape the old ``::boolean`` probe could meet —
#: including one it would have raised on.
LEGACY: dict[str, dict] = {
    "visible": {
        "status": "complete",
        "data_expired": False,
        "source": "esri",
        "structure": "structured",
    },
    "expired": {"status": "complete", "data_expired": True, "source": "ogc"},
    "empty": {"status": "empty", "structure": "blob"},
    "bare": {},
    "expired-as-string": {"data_expired": "true"},
    "expired-as-number": {"data_expired": 1},
    "expired-null": {"data_expired": None},
    "expired-garbage": {"data_expired": "maybe"},
}

database = managed_db(up_to=version_before(VERSION))


def _assert_shipped_shape() -> None:
    """Guard that the assertions below still describe the shipped migration."""
    up = migration_section(VERSION, "up")
    assert "GENERATED ALWAYS AS" in up
    assert "public.report_migration(" in up
    assert "DROP COLUMN IF EXISTS status" in migration_section(VERSION, "down")


@pytest.fixture
async def conn(database):
    """A superuser connection to the managed schema, seeded one version short."""
    _assert_shipped_shape()
    connection = await asyncpg.connect(
        database, server_settings={"search_path": "xylem"}
    )
    try:
        await connection.executemany(
            "INSERT INTO dataset_metadata (workspace_id, dataset_id, metadata) "
            "VALUES ('ws-1', $1, $2::jsonb)",
            [(dataset_id, json.dumps(blob)) for dataset_id, blob in LEGACY.items()],
        )
        yield connection
    finally:
        await connection.close()


async def _columns(conn: asyncpg.Connection) -> dict[str, tuple]:
    rows = await conn.fetch(
        "SELECT dataset_id, status, data_expired, source, structure "
        "FROM dataset_metadata"
    )
    return {r["dataset_id"]: tuple(r[c] for c in COLUMNS) for r in rows}


async def _existing(conn: asyncpg.Connection, kind: str, names) -> set[str]:
    if kind == "column":
        sql = (
            "SELECT column_name AS n FROM information_schema.columns "
            "WHERE table_schema = 'xylem' AND table_name = 'dataset_metadata' "
            "AND column_name = ANY($1)"
        )
    else:
        sql = (
            "SELECT indexname AS n FROM pg_indexes WHERE schemaname = 'xylem' "
            "AND tablename = 'dataset_metadata' AND indexname = ANY($1)"
        )
    return {r["n"] for r in await conn.fetch(sql, list(names))}


class TestUp:
    async def test_backfills_existing_rows(self, database, conn) -> None:
        await migrate(database, up_to=VERSION)

        assert await _columns(conn) == {
            "visible": ("complete", False, "esri", "structured"),
            "expired": ("complete", True, "ogc", None),
            "empty": ("empty", False, None, "blob"),
            "bare": (None, False, None, None),
            "expired-as-string": (None, True, None, None),
            "expired-as-number": (None, True, None, None),
            "expired-null": (None, False, None, None),
            "expired-garbage": (None, False, None, None),
        }

    async def test_ships_the_indexes(self, database, conn) -> None:
        await migrate(database, up_to=VERSION)

        assert await _existing(conn, "index", INDEXES) == set(INDEXES)
        visible = await conn.fetchval(
            "SELECT indexdef FROM pg_indexes WHERE indexname = $1", INDEXES[0]
        )
        assert "WHERE ((NOT data_expired)" in visible

    async def test_the_visibility_predicate_hides_expired_and_empty(
        self, database, conn
    ) -> None:
        """The store's predicate, run over the backfilled columns."""
        await migrate(database, up_to=VERSION)

        visible = await conn.fetch(
            "SELECT dataset_id FROM dataset_metadata WHERE NOT data_expired "
            "AND status IS DISTINCT FROM 'empty' ORDER BY dataset_id"
        )
        assert [r["dataset_id"] for r in visible] == [
            "bare",
            "expired-garbage",
            "expired-null",
            "visible",
        ]

    async def test_columns_follow_the_blob(self, database, conn) -> None:
        """Blob authoritative, columns derived: a rewrite of the blob is all a
        writer does, and the columns move with it in the same statement."""
        await migrate(database, up_to=VERSION)

        await conn.execute(
            "UPDATE dataset_metadata SET metadata = $1::jsonb "
            "WHERE dataset_id = 'visible'",
            json.dumps({
                "status": "empty",
                "data_expired": True,
                "source": "stac",
                "structure": "unstructured",
            }),
        )
        await conn.execute(
            "INSERT INTO dataset_metadata (workspace_id, dataset_id, metadata) "
            "VALUES ('ws-1', 'new', $1::jsonb)",
            json.dumps({"status": "pending", "source": "upload"}),
        )

        columns = await _columns(conn)
        assert columns["visible"] == ("empty", True, "stac", "unstructured")
        assert columns["new"] == ("pending", False, "upload", None)

    async def test_the_columns_cannot_be_written_directly(self, database, conn) -> None:
        await migrate(database, up_to=VERSION)

        with pytest.raises(asyncpg.GeneratedAlwaysError):
            await conn.execute(
                "UPDATE dataset_metadata SET status = 'complete' "
                "WHERE dataset_id = 'empty'"
            )

    async def test_logs_the_counts(self, conn) -> None:
        """Runs against live data, so the operator sees what it found. The
        section runs verbatim (role switching included) on this connection;
        the counts are raised and recorded in ``public.migration_reports``,
        which db-init prints (dbmate shows no server messages)."""
        notices: list[str] = []
        conn.add_log_listener(lambda _c, m: notices.append(m.message))
        role = await conn.fetchval("SELECT current_user")

        await conn.execute(migration_section(VERSION, "up"))

        assert any("8 rows, 4 with a non-boolean data_expired" in n for n in notices), (
            notices
        )
        assert await migration_reports(conn, VERSION) == [
            "dataset_metadata: 8 rows, 4 with a non-boolean data_expired"
        ]
        assert await conn.fetchval("SELECT current_user") == role

    async def test_a_second_run_changes_nothing(self, database, conn) -> None:
        await migrate(database, up_to=VERSION)
        before = await _columns(conn)

        await conn.execute(migration_section(VERSION, "up"))

        assert await _columns(conn) == before


class TestDown:
    async def test_rollback_drops_columns_and_indexes_keeping_the_blob(
        self, database, conn
    ) -> None:
        await migrate(database, up_to=VERSION)

        await rollback(database)

        assert await _existing(conn, "column", COLUMNS) == set()
        assert await _existing(conn, "index", INDEXES) == set()
        blobs = {
            r["dataset_id"]: json.loads(r["m"])
            for r in await conn.fetch(
                "SELECT dataset_id, metadata::text AS m FROM dataset_metadata"
            )
        }
        assert blobs == LEGACY
        # The keyset index from 20260814000001 is not this migration's to drop.
        assert await _existing(
            conn, "index", ["idx_dataset_metadata_workspace_created"]
        ) == {"idx_dataset_metadata_workspace_created"}
