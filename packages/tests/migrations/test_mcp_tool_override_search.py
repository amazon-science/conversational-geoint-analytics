"""Tool-override search vectors use effective definitions in PostgreSQL.

The migration swaps an existing trigger to a new effective-definition function.
A mocked driver cannot prove that a JSONB override is tokenized, that changing
the trigger target works when the original function has a different owner, or
that rollback restores raw-definition search before dropping the JSONB column.
These tests let dbmate apply (and roll back) the shipped migration over the real
managed schema, one version short of it (`dbmate_harness`).
"""

from __future__ import annotations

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
VERSION = "20260822000001"

database = managed_db(up_to=version_before(VERSION))


def _assert_shipped_shape() -> None:
    """Guard that the assertions below still describe the shipped migration."""
    assert "NEW.override_definition" in migration_section(VERSION, "up")
    assert "DROP COLUMN IF EXISTS override_definition" in migration_section(
        VERSION, "down"
    )


async def _seed(conn: asyncpg.Connection) -> None:
    """A tool indexed under raw-definition search, before the migration.

    Legacy clusters can retain ``update_tool_search_vector`` under the bootstrap
    superuser even after table ownership moved to ``xylem_user``; the forward
    migration must work without replacing it, so that ownership is restored here.
    """
    await conn.execute(
        "ALTER FUNCTION xylem.update_tool_search_vector() OWNER TO CURRENT_USER"
    )
    await conn.execute(
        """
        INSERT INTO xylem.mcp_servers (id, name, endpoint, transport)
        VALUES ('server', 'Server', 'http://server', 'http')
        """
    )
    await conn.execute(
        """
        INSERT INTO xylem.mcp_tools (
            server_id, name, title, description, input_schema
        ) VALUES (
            'server', 'CuratedTool', 'Raw title', 'obsolete wording', '{}'::jsonb
        )
        """
    )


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
        await _seed(connection)
        yield connection
    finally:
        await connection.close()


async def test_override_words_replace_raw_words_in_search_vector(
    database, conn
) -> None:
    """Updating curation changes both positive and negative lexical matches."""
    original_owner = await conn.fetchval(
        """
        SELECT pg_get_userbyid(p.proowner)
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'xylem'
          AND p.proname = 'update_tool_search_vector'
        """
    )
    await migrate(database, up_to=VERSION)
    await conn.execute(
        """
        UPDATE xylem.mcp_tools
        SET override_definition = $1::jsonb
        WHERE server_id = 'server' AND name = 'CuratedTool'
        """,
        '{"title":"Curated title","description":"earthquake catalogue"}',
    )

    matches = await conn.fetchrow(
        """
        SELECT
            search_vector @@ plainto_tsquery('english', 'earthquake') AS curated,
            search_vector @@ plainto_tsquery('english', 'obsolete') AS raw
        FROM xylem.mcp_tools
        WHERE server_id = 'server' AND name = 'CuratedTool'
        """
    )

    assert matches["curated"] is True
    assert matches["raw"] is False
    assert (
        await conn.fetchval(
            """
            SELECT pg_get_userbyid(p.proowner)
            FROM pg_proc p
            JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = 'xylem'
              AND p.proname = 'update_tool_search_vector'
            """
        )
        == original_owner
    )
    assert (
        await conn.fetchval(
            """
        SELECT p.proname
        FROM pg_trigger t
        JOIN pg_proc p ON p.oid = t.tgfoid
        WHERE t.tgname = 'trg_update_tool_search_vector'
          AND t.tgrelid = 'xylem.mcp_tools'::regclass
        """
        )
        == "update_effective_tool_search_vector"
    )


async def test_rollback_restores_raw_search_and_original_trigger(
    database, conn
) -> None:
    """Down migration stops referencing the removed override column."""
    await migrate(database, up_to=VERSION)
    await conn.execute(
        """
        UPDATE xylem.mcp_tools
        SET override_definition = $1::jsonb
        WHERE server_id = 'server' AND name = 'CuratedTool'
        """,
        '{"description":"earthquake catalogue"}',
    )

    await rollback(database)

    matches = await conn.fetchrow(
        """
        SELECT
            search_vector @@ plainto_tsquery('english', 'earthquake') AS curated,
            search_vector @@ plainto_tsquery('english', 'obsolete') AS raw
        FROM xylem.mcp_tools
        WHERE server_id = 'server' AND name = 'CuratedTool'
        """
    )
    assert matches["curated"] is False
    assert matches["raw"] is True
    assert (
        await conn.fetchval(
            """
        SELECT p.proname
        FROM pg_trigger t
        JOIN pg_proc p ON p.oid = t.tgfoid
        WHERE t.tgname = 'trg_update_tool_search_vector'
          AND t.tgrelid = 'xylem.mcp_tools'::regclass
        """
        )
        == "update_tool_search_vector"
    )
    assert not await conn.fetchval(
        """
        SELECT EXISTS (
            SELECT 1
            FROM information_schema.columns
            WHERE table_schema = 'xylem'
              AND table_name = 'mcp_tools'
              AND column_name = 'override_definition'
        )
        """
    )
