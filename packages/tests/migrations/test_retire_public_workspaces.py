"""Retiring public workspaces, against a real PostgreSQL.

``20261103000001`` turns every public workspace into a team workspace and
tightens the ``workspace_type`` CHECK to personal/team. The constraint it
replaces is the one PostgreSQL named when the baseline declared it inline, so
the shipped up and down bodies run verbatim over the real managed schema one
version short of it (``dbmate_harness``): if the generated name were not the one
the migration drops, the old CHECK would survive alongside the new one and
these tests would see it. dbmate itself applies and rolls the migration back
once.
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
VERSION = "20261103000001"

#: (id, workspace_type, archived) as rows carried them before the migration.
ROWS = [
    ("ws-personal", "personal", False),
    ("ws-team", "team", False),
    ("ws-public", "public", False),
    ("ws-public-archived", "public", True),
]

database = managed_db(up_to=version_before(VERSION))


def _section(name: str) -> str:
    return migration_section(VERSION, name)


@pytest.fixture
async def conn(database: str) -> AsyncIterator[asyncpg.Connection]:
    """A superuser connection to the managed schema, seeded one version short."""
    connection = await asyncpg.connect(
        database, server_settings={"search_path": "warden"}
    )
    try:
        await connection.executemany(
            """INSERT INTO warden.workspaces (id, name, workspace_type, archived_at)
               VALUES ($1, $1, $2, CASE WHEN $3 THEN NOW() END)""",
            ROWS,
        )
        yield connection
    finally:
        await connection.close()


async def _types(conn: asyncpg.Connection) -> dict[str, tuple[str, bool]]:
    rows = await conn.fetch(
        "SELECT id, workspace_type, archived_at IS NOT NULL AS archived "
        "FROM warden.workspaces"
    )
    return {r["id"]: (r["workspace_type"], r["archived"]) for r in rows}


async def _type_checks(conn: asyncpg.Connection) -> list[str]:
    rows = await conn.fetch(
        """SELECT pg_get_constraintdef(c.oid) AS def
           FROM pg_constraint c
           WHERE c.conrelid = 'warden.workspaces'::regclass
             AND c.contype = 'c'
             AND pg_get_constraintdef(c.oid) LIKE '%workspace_type%'"""
    )
    return [r["def"] for r in rows]


async def _insert(conn: asyncpg.Connection, workspace_type: str) -> None:
    await conn.execute(
        "INSERT INTO warden.workspaces (id, name, workspace_type) VALUES ($1, $1, $2)",
        f"ws-new-{workspace_type}",
        workspace_type,
    )


class TestPublicWorkspacesAreRetired:
    @pytest.mark.asyncio
    async def test_up_turns_public_rows_into_team_rows(self, conn):
        await conn.execute(_section("up"))

        assert await _types(conn) == {
            "ws-personal": ("personal", False),
            "ws-team": ("team", False),
            "ws-public": ("team", False),
            "ws-public-archived": ("team", True),
        }

    @pytest.mark.asyncio
    async def test_up_leaves_exactly_one_tightened_check(self, conn):
        before = await _type_checks(conn)
        assert len(before) == 1
        assert "'public'" in before[0]

        await conn.execute(_section("up"))

        checks = await _type_checks(conn)
        assert len(checks) == 1
        assert "'public'" not in checks[0]

    @pytest.mark.asyncio
    async def test_up_rejects_a_new_public_workspace(self, conn):
        await conn.execute(_section("up"))

        with pytest.raises(asyncpg.CheckViolationError):
            await _insert(conn, "public")
        await _insert(conn, "team")

    @pytest.mark.asyncio
    async def test_running_up_twice_is_harmless(self, conn):
        await conn.execute(_section("up"))
        await conn.execute(_section("up"))

        assert len(await _type_checks(conn)) == 1
        assert (await _types(conn))["ws-public"] == ("team", False)

    @pytest.mark.asyncio
    async def test_down_widens_the_check_but_reopens_nothing(self, conn):
        await conn.execute(_section("up"))
        await conn.execute(_section("down"))

        assert len(await _type_checks(conn)) == 1
        await _insert(conn, "public")
        assert (await _types(conn))["ws-public"] == ("team", False)


class TestDbmateAppliesIt:
    @pytest.mark.asyncio
    async def test_up_then_rollback_through_dbmate(self, conn, database):
        await migrate(database, up_to=VERSION)
        assert (await _types(conn))["ws-public"] == ("team", False)

        await rollback(database)
        assert len(await _type_checks(conn)) == 1
        await _insert(conn, "public")
        assert (await _types(conn))["ws-public"] == ("team", False)
