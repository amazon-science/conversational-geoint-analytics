"""Retiring ``no_introspect``, against a real PostgreSQL.

``20261102000001`` strips the retired key from every server's metadata, so the
row is introspected on its next refresh, and records which rows carried it so
the down migration restores them exactly. ``?``, ``-`` and ``||`` on ``jsonb``
are the database's behaviour, so the shipped up and down bodies run verbatim
over the real managed schema one version short of it (``dbmate_harness``), and
dbmate itself applies and rolls the migration back once.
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
VERSION = "20261102000001"

#: Server metadata as rows carried it before the migration, keyed by id.
SEEDED = {
    "frozen": {"no_introspect": True, "note": "keep me"},
    "frozen-false": {"no_introspect": False},
    "plain": {"note": "untouched"},
}

database = managed_db(up_to=version_before(VERSION))


def _section(name: str) -> str:
    return migration_section(VERSION, name)


@pytest.fixture
async def conn(database: str) -> AsyncIterator[asyncpg.Connection]:
    """A superuser connection to the managed schema, seeded one version short."""
    connection = await asyncpg.connect(
        database, server_settings={"search_path": "xylem"}
    )
    try:
        await connection.executemany(
            "INSERT INTO mcp_servers (id, name, endpoint, transport, metadata) "
            "VALUES ($1, $2, $3, 'http', $4::jsonb)",
            [
                (sid, sid, f"http://{sid}", json.dumps(meta))
                for sid, meta in SEEDED.items()
            ],
        )
        yield connection
    finally:
        await connection.close()


async def _metadata(conn: asyncpg.Connection) -> dict[str, dict]:
    rows = await conn.fetch("SELECT id, metadata FROM xylem.mcp_servers")
    return {row["id"]: json.loads(row["metadata"]) for row in rows}


class TestTheFlagIsRetired:
    @pytest.mark.asyncio
    async def test_up_strips_only_the_key_from_every_row(self, conn):
        await conn.execute(_section("up"))

        assert await _metadata(conn) == {
            "frozen": {"note": "keep me"},
            "frozen-false": {},
            "plain": {"note": "untouched"},
        }

    @pytest.mark.asyncio
    async def test_down_restores_exactly_what_up_removed(self, conn):
        before = await _metadata(conn)

        await conn.execute(_section("up"))
        await conn.execute(_section("down"))

        assert await _metadata(conn) == before
        assert (
            await conn.fetchval("SELECT to_regclass('xylem.retired_no_introspect')")
            is None
        )

    @pytest.mark.asyncio
    async def test_running_up_twice_keeps_the_recorded_flags(self, conn):
        await conn.execute(_section("up"))
        await conn.execute(_section("up"))
        await conn.execute(_section("down"))

        assert (await _metadata(conn))["frozen"] == {
            "no_introspect": True,
            "note": "keep me",
        }

    @pytest.mark.asyncio
    async def test_running_down_twice_restores_once_and_fails_nothing(self, conn):
        before = await _metadata(conn)

        await conn.execute(_section("up"))
        await conn.execute(_section("down"))
        await conn.execute(_section("down"))

        assert await _metadata(conn) == before

    @pytest.mark.asyncio
    async def test_down_before_any_up_changes_nothing(self, conn):
        before = await _metadata(conn)

        await conn.execute(_section("down"))

        assert await _metadata(conn) == before

    @pytest.mark.asyncio
    async def test_down_up_down_round_trips(self, conn):
        before = await _metadata(conn)

        for section in ("up", "down", "up", "down"):
            await conn.execute(_section(section))

        assert await _metadata(conn) == before
        assert (
            await conn.fetchval("SELECT to_regclass('xylem.retired_no_introspect')")
            is None
        )


class TestDbmateAppliesIt:
    @pytest.mark.asyncio
    async def test_up_then_rollback_through_dbmate(self, conn, database):
        before = await _metadata(conn)

        await migrate(database, up_to=VERSION)
        assert (await _metadata(conn))["frozen"] == {"note": "keep me"}

        await rollback(database)
        assert await _metadata(conn) == before
