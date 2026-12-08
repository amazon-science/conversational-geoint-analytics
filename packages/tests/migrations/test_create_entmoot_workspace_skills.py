"""Workspace skills table, against a real PostgreSQL.

`20261119000001_create_entmoot_workspace_skills.sql` adds
``entmoot.workspace_skills`` beside the platform agent-context tables. Which
rows it accepts and where its revisions come from are the table's own
behaviour, so the shipped up and down bodies run verbatim over the real managed
schema one version short of it (``dbmate_harness``), seeded with one platform
skill.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import asyncpg
import pytest

from packages.tests.migrations.dbmate_harness import (
    managed_db,
    migration_section,
    version_before,
)

#: The migration under test, and the agent-context one it builds on.
VERSION = "20261119000001"
AGENT_CONTEXT = "20261024000001"

database = managed_db(up_to=version_before(VERSION))


def _section(name: str, version: str = VERSION) -> str:
    return migration_section(version, name)


@pytest.fixture
async def conn(database: str) -> AsyncIterator[asyncpg.Connection]:
    """The managed entmoot schema, one version short, with one platform skill."""
    connection = await asyncpg.connect(database)
    try:
        await connection.execute(
            """INSERT INTO entmoot.skills (name, description, instructions)
               VALUES ('spatial-analytics', 'd', 'i')"""
        )
        yield connection
    finally:
        await connection.close()


async def _insert(
    conn: asyncpg.Connection, workspace_id: str, name: str
) -> asyncpg.Record:
    return await conn.fetchrow(
        """INSERT INTO entmoot.workspace_skills
               (workspace_id, name, description, instructions, created_by)
           VALUES ($1, $2, 'd', 'i', 'owner')
           RETURNING *""",
        workspace_id,
        name,
    )


class TestUp:
    async def test_a_skill_gets_defaults_and_a_shared_revision(self, conn):
        await conn.execute(_section("up"))
        platform = await conn.fetchval(
            "SELECT revision FROM entmoot.skills WHERE name = 'spatial-analytics'"
        )

        row = await _insert(conn, "ws-a", "port-calls")

        assert (row["sdk_scopes"], row["lead_only"], row["enabled"]) == (
            [],
            False,
            True,
        )
        assert (row["created_by"], row["updated_by"]) == ("owner", None)
        assert row["created_at"] is not None and row["updated_at"] is not None
        assert row["revision"] > platform

    async def test_a_name_is_unique_per_workspace_only(self, conn):
        await conn.execute(_section("up"))
        await _insert(conn, "ws-a", "port-calls")
        await _insert(conn, "ws-b", "port-calls")

        with pytest.raises(asyncpg.UniqueViolationError):
            await _insert(conn, "ws-a", "port-calls")

    @pytest.mark.parametrize("name", ["Port-Calls", "port_calls", "-port", "a--b"])
    async def test_a_name_must_be_a_slug(self, conn, name):
        await conn.execute(_section("up"))

        with pytest.raises(asyncpg.CheckViolationError):
            await _insert(conn, "ws-a", name)

    async def test_the_table_belongs_to_the_entmoot_role(self, conn):
        await conn.execute(_section("up"))

        owner = await conn.fetchval(
            """SELECT tableowner FROM pg_tables
               WHERE schemaname = 'entmoot' AND tablename = 'workspace_skills'"""
        )

        assert owner == "entmoot_user"

    async def test_running_up_twice_is_harmless(self, conn):
        await conn.execute(_section("up"))
        await _insert(conn, "ws-a", "port-calls")

        await conn.execute(_section("up"))

        assert await conn.fetchval("SELECT count(*) FROM entmoot.workspace_skills") == 1


class TestDown:
    async def test_down_drops_only_the_workspace_skills(self, conn):
        await conn.execute(_section("up"))
        await _insert(conn, "ws-a", "port-calls")

        await conn.execute(_section("down"))

        assert (
            await conn.fetchval("SELECT to_regclass('entmoot.workspace_skills')")
            is None
        )
        assert await conn.fetchval("SELECT count(*) FROM entmoot.skills") == 1

    async def test_after_down_the_agent_context_migration_rolls_back(self, conn):
        """The table's revision default depends on the shared sequence, so it
        must be gone before the earlier migration's down drops the sequence."""
        await conn.execute(_section("up"))
        await conn.execute(_section("down"))

        await conn.execute(_section("down", AGENT_CONTEXT))

        assert (
            await conn.fetchval("SELECT to_regclass('entmoot.agent_context_revisions')")
            is None
        )
