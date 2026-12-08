"""Retiring the pre-namespace Roots server ids, against a real PostgreSQL.

``20261201000001`` deletes the server rows registered under ids the namespace
rename retired (``roots-mlops``, ``ogc-server-noaa``, ...). Deploys register the
servers again under their new ids; the old rows would stay in the catalogue as
servers nothing answers for. ``ON DELETE CASCADE`` taking the servers' tools and
overrides with them is the database's behaviour, so the shipped body runs
verbatim over the real managed schema one version short of it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import asyncpg
import pytest

from packages.tests.migrations.dbmate_harness import (
    managed_db,
    migrate,
    migration_section,
    rollback,
    version_before,
)

#: The migration under test.
VERSION = "20261201000001"

#: Ids the rename retired, and ids it must leave alone: the new ids, and a
#: server someone registered that is not a Roots server at all.
RETIRED = ("roots-mlops", "ogc-server-noaa", "roots-spatial-analytics")
KEPT = ("roots-mlops-training", "roots-geospatial-ogc-noaa", "acme-weather")

database = managed_db(up_to=version_before(VERSION))


@pytest.fixture
async def conn(database: str) -> AsyncIterator[asyncpg.Connection]:
    """A superuser connection to the managed schema, seeded one version short."""
    connection = await asyncpg.connect(
        database, server_settings={"search_path": "xylem"}
    )
    try:
        for sid in (*RETIRED, *KEPT):
            await connection.execute(
                "INSERT INTO mcp_servers (id, name, endpoint, transport) "
                "VALUES ($1::varchar, $1::varchar, 'http://' || $1::text, 'http')",
                sid,
            )
            await connection.execute(
                "INSERT INTO mcp_tools (server_id, name, description, input_schema) "
                "VALUES ($1, 'Tool', 'a tool', '{}'::jsonb)",
                sid,
            )
        yield connection
    finally:
        await connection.close()


async def _servers(conn: asyncpg.Connection) -> set[str]:
    return {r["id"] for r in await conn.fetch("SELECT id FROM xylem.mcp_servers")}


async def _tool_servers(conn: asyncpg.Connection) -> set[str]:
    rows = await conn.fetch("SELECT server_id FROM xylem.mcp_tools")
    return {r["server_id"] for r in rows}


class TestTheOldIdsAreRetired:
    @pytest.mark.asyncio
    async def test_up_deletes_only_the_retired_servers(self, conn):
        await conn.execute(migration_section(VERSION, "up"))

        assert await _servers(conn) == set(KEPT)

    @pytest.mark.asyncio
    async def test_their_tools_go_with_them(self, conn):
        await conn.execute(migration_section(VERSION, "up"))

        assert await _tool_servers(conn) == set(KEPT)

    @pytest.mark.asyncio
    async def test_running_up_twice_fails_nothing(self, conn):
        await conn.execute(migration_section(VERSION, "up"))
        await conn.execute(migration_section(VERSION, "up"))

        assert await _servers(conn) == set(KEPT)


class TestDbmateAppliesIt:
    @pytest.mark.asyncio
    async def test_up_then_rollback_through_dbmate(self, conn, database):
        await migrate(database, up_to=VERSION)
        assert await _servers(conn) == set(KEPT)

        await rollback(database)
        assert await _servers(conn) == set(KEPT)
