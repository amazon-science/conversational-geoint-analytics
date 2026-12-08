"""Dropping rate limits keyed by retired Roots server ids, against PostgreSQL.

``20261201000002`` removes per-server limits keyed by a retired id and per-tool
limits whose qualified name (``server-id_ToolName``) starts with one, as a
revision of its own recorded in the history, and its down migration restores
the revision before it. ``?|``, ``-`` on ``jsonb`` and ``jsonb_object_agg`` are
the database's behaviour, so the shipped bodies run verbatim over the real
managed schema one version short of it.
"""

from __future__ import annotations

import json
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
VERSION = "20261201000002"

SERVER_LIMITS = {"roots-mlops": 50, "roots-mlops-training": 60, "acme-weather": 70}
TOOL_LIMITS = {
    "roots-analytics_RunSQLQuery": 10,
    "ogc-server-noaa_GetFeatures": 20,
    "roots-platform-analytics_RunSQLQuery": 30,
    "acme-weather_Forecast": 40,
}

database = managed_db(up_to=version_before(VERSION))


@pytest.fixture
async def conn(database: str) -> AsyncIterator[asyncpg.Connection]:
    """A superuser connection to the managed schema, seeded one version short."""
    connection = await asyncpg.connect(
        database, server_settings={"search_path": "entmoot"}
    )
    try:
        await connection.execute(
            "INSERT INTO tool_settings (id, calls_per_minute, revision, updated_by, "
            "server_rate_limits, tool_rate_limits) "
            "VALUES (1, 1000, 4, 'admin', $1::jsonb, $2::jsonb)",
            json.dumps(SERVER_LIMITS),
            json.dumps(TOOL_LIMITS),
        )
        await connection.execute(
            "INSERT INTO tool_settings_history (revision, calls_per_minute, "
            "server_rate_limits, tool_rate_limits, action, changed_by) "
            "VALUES (4, 1000, $1::jsonb, $2::jsonb, 'update', 'admin')",
            json.dumps(SERVER_LIMITS),
            json.dumps(TOOL_LIMITS),
        )
        yield connection
    finally:
        await connection.close()


async def _settings(conn: asyncpg.Connection) -> dict:
    row = await conn.fetchrow("SELECT * FROM entmoot.tool_settings WHERE id = 1")
    return {
        "revision": row["revision"],
        "server": json.loads(row["server_rate_limits"]),
        "tool": json.loads(row["tool_rate_limits"]),
    }


async def _history(conn: asyncpg.Connection) -> list[tuple[int, str]]:
    rows = await conn.fetch(
        "SELECT revision, changed_by FROM entmoot.tool_settings_history ORDER BY id"
    )
    return [(r["revision"], r["changed_by"]) for r in rows]


class TestTheOldKeysAreDropped:
    @pytest.mark.asyncio
    async def test_up_drops_only_keys_of_retired_ids(self, conn):
        await conn.execute(migration_section(VERSION, "up"))

        settings = await _settings(conn)
        assert settings["server"] == {"roots-mlops-training": 60, "acme-weather": 70}
        assert settings["tool"] == {
            "roots-platform-analytics_RunSQLQuery": 30,
            "acme-weather_Forecast": 40,
        }

    @pytest.mark.asyncio
    async def test_it_is_a_revision_recorded_in_the_history(self, conn):
        await conn.execute(migration_section(VERSION, "up"))

        assert (await _settings(conn))["revision"] == 5
        assert (await _history(conn))[-1] == (
            5,
            "migration:retire-pre-namespace-server-ids",
        )

    @pytest.mark.asyncio
    async def test_running_up_twice_writes_one_revision(self, conn):
        await conn.execute(migration_section(VERSION, "up"))
        await conn.execute(migration_section(VERSION, "up"))

        assert (await _settings(conn))["revision"] == 5
        assert len(await _history(conn)) == 2

    @pytest.mark.asyncio
    async def test_settings_with_no_retired_key_are_untouched(self, conn):
        await conn.execute(
            "UPDATE entmoot.tool_settings SET server_rate_limits = '{}'::jsonb, "
            "tool_rate_limits = '{\"acme-weather_Forecast\": 40}'::jsonb"
        )
        await conn.execute(migration_section(VERSION, "up"))

        assert (await _settings(conn))["revision"] == 4
        assert len(await _history(conn)) == 1

    @pytest.mark.asyncio
    async def test_down_restores_the_revision_before(self, conn):
        before = await _settings(conn)

        await conn.execute(migration_section(VERSION, "up"))
        await conn.execute(migration_section(VERSION, "down"))

        assert await _settings(conn) == before
        assert await _history(conn) == [(4, "admin")]

    @pytest.mark.asyncio
    async def test_down_after_a_later_admin_write_changes_nothing(self, conn):
        await conn.execute(migration_section(VERSION, "up"))
        await conn.execute(
            "UPDATE entmoot.tool_settings SET revision = 6, updated_by = 'admin'"
        )
        after_write = await _settings(conn)

        await conn.execute(migration_section(VERSION, "down"))

        assert await _settings(conn) == after_write


class TestDbmateAppliesIt:
    @pytest.mark.asyncio
    async def test_up_then_rollback_through_dbmate(self, conn, database):
        before = await _settings(conn)

        await migrate(database, up_to=VERSION)
        assert (await _settings(conn))["revision"] == 5

        await rollback(database)
        assert await _settings(conn) == before
