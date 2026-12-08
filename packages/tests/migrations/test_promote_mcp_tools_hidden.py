"""Promoting a tool's curation ``hidden`` flag to a column, against PostgreSQL.

``20261026001302`` adds ``xylem.mcp_tools.hidden`` as a STORED generated column
derived from ``override_definition`` (20260822000001) with a partial index over
the visible tools. Backfill, the derivation over every legacy shape of the key,
and the column following a later curation write are the database's behaviour,
so dbmate applies (and rolls back) the shipped migration over the real managed
schema, one version short of it (``dbmate_harness``).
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
VERSION = "20261026001302"

#: Override documents as curation has written them, keyed by tool name. A string
#: "true" was withheld by the old ``->> 'hidden'`` probe, so it stays withheld.
OVERRIDES: dict[str, dict | None] = {
    "Untouched": None,
    "Withheld": {"hidden": True},
    "Shown": {"hidden": False},
    "WithheldAsString": {"hidden": "true"},
    "Malformed": {"hidden": "not-a-bool"},
    "Reworded": {"description": "curated"},
}

EXPECTED = {
    "Untouched": False,
    "Withheld": True,
    "Shown": False,
    "WithheldAsString": True,
    "Malformed": False,
    "Reworded": False,
}

database = managed_db(up_to=version_before(VERSION))


def _assert_shipped_shape() -> None:
    """Guard that the assertions below still describe the shipped migration."""
    assert "GENERATED ALWAYS AS" in migration_section(VERSION, "up")
    assert "DROP COLUMN IF EXISTS hidden" in migration_section(VERSION, "down")


@pytest.fixture
async def conn(database):
    """A superuser connection to the managed schema, seeded one version short.

    The search-vector trigger calls ``split_camel_case`` unqualified, so the
    session uses Xylem's search path, as the service's pool does.
    """
    _assert_shipped_shape()
    connection = await asyncpg.connect(
        database, server_settings={"search_path": "xylem"}
    )
    try:
        await connection.execute(
            "INSERT INTO mcp_servers (id, name, endpoint, transport) "
            "VALUES ('server', 'Server', 'http://server', 'http')"
        )
        await connection.executemany(
            "INSERT INTO mcp_tools (server_id, name, description, input_schema, "
            "override_definition) VALUES ('server', $1, 'd', '{}'::jsonb, $2::jsonb)",
            [
                (name, None if doc is None else json.dumps(doc))
                for name, doc in OVERRIDES.items()
            ],
        )
        yield connection
    finally:
        await connection.close()


async def _hidden(conn: asyncpg.Connection) -> dict[str, bool]:
    return {
        r["name"]: r["hidden"]
        for r in await conn.fetch("SELECT name, hidden FROM mcp_tools")
    }


async def _has_column(conn: asyncpg.Connection) -> bool:
    return await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
        "WHERE table_schema = 'xylem' AND table_name = 'mcp_tools' "
        "AND column_name = 'hidden')"
    )


class TestUp:
    async def test_backfills_every_override_shape(self, database, conn) -> None:
        await migrate(database, up_to=VERSION)

        assert await _hidden(conn) == EXPECTED

    async def test_ships_the_partial_index(self, database, conn) -> None:
        await migrate(database, up_to=VERSION)

        indexdef = await conn.fetchval(
            "SELECT indexdef FROM pg_indexes "
            "WHERE indexname = 'idx_mcp_tools_visible_server'"
        )
        assert indexdef is not None and "WHERE (NOT hidden)" in indexdef

    async def test_the_column_is_not_null(self, database, conn) -> None:
        """NOT NULL lets the store filter with ``NOT hidden``, the partial
        index's own predicate, rather than a NULL-safe form it cannot prove."""
        await migrate(database, up_to=VERSION)

        assert await conn.fetchval(
            "SELECT attnotnull FROM pg_attribute "
            "WHERE attrelid = 'xylem.mcp_tools'::regclass AND attname = 'hidden'"
        )

    async def test_the_column_follows_curation(self, database, conn) -> None:
        """The curation route writes only the document; the column follows."""
        await migrate(database, up_to=VERSION)

        await conn.execute(
            "UPDATE mcp_tools SET override_definition = $1::jsonb "
            "WHERE name = 'Untouched'",
            json.dumps({"hidden": True}),
        )
        await conn.execute(
            "UPDATE mcp_tools SET override_definition = NULL WHERE name = 'Withheld'"
        )

        hidden = await _hidden(conn)
        assert hidden["Untouched"] is True
        assert hidden["Withheld"] is False

    async def test_search_vector_is_unaffected(self, database, conn) -> None:
        """The effective-definition trigger still reads override_definition."""
        await migrate(database, up_to=VERSION)

        assert await conn.fetchval(
            "SELECT search_vector @@ plainto_tsquery('english', 'curated') "
            "FROM mcp_tools WHERE name = 'Reworded'"
        )

    async def test_logs_the_counts(self, conn) -> None:
        notices: list[str] = []
        conn.add_log_listener(lambda _c, m: notices.append(m.message))
        role = await conn.fetchval("SELECT current_user")

        await conn.execute(migration_section(VERSION, "up"))

        assert any("6 rows, 2 withheld by curation" in n for n in notices), notices
        assert await migration_reports(conn, VERSION) == [
            "mcp_tools: 6 rows, 2 withheld by curation"
        ]
        assert await conn.fetchval("SELECT current_user") == role


class TestDown:
    async def test_rollback_drops_the_column_and_keeps_curation(
        self, database, conn
    ) -> None:
        await migrate(database, up_to=VERSION)

        await rollback(database)

        assert not await _has_column(conn)
        assert not await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM pg_indexes "
            "WHERE indexname = 'idx_mcp_tools_visible_server')"
        )
        stored = {
            r["name"]: None if r["d"] is None else json.loads(r["d"])
            for r in await conn.fetch(
                "SELECT name, override_definition::text AS d FROM mcp_tools"
            )
        }
        assert stored == OVERRIDES
