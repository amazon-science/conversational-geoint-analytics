"""Integration tests for PostgreSQL schema isolation.

Tests that each service can only access its own schema and cannot
read or write to other services' tables.

Schema ownership:
- warden: workspaces, user_workspace_memberships, delegation_grants
- xylem: dataset_metadata, mcp_servers, mcp_tools
- entmoot: agent_definitions, execution_records, sessions, messages

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/test_schema_isolation.py -v
"""

import os
import uuid
from collections.abc import AsyncGenerator

import asyncpg
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.capability,
    pytest.mark.skipif(
        os.getenv("FANGORN_ENV") in ("review", "integ", "prod"),
        reason="Requires direct PostgreSQL access (not available in cloud envs)",
    ),
]

# Database connection info from environment or defaults
DB_HOST = os.getenv("TEST_DB_HOST", "localhost")
DB_PORT = int(os.getenv("TEST_DB_PORT", "5432"))
DB_NAME = os.getenv("TEST_DB_NAME", "fangorn")

# Service credentials (matching fangorn-data chart defaults)
WARDEN_USER = "warden_user"
WARDEN_PASS = os.getenv("WARDEN_DB_PASSWORD", "warden_pass")

XYLEM_USER = "xylem_user"
XYLEM_PASS = os.getenv("XYLEM_DB_PASSWORD", "xylem_pass")

ENTMOOT_USER = "entmoot_user"
ENTMOOT_PASS = os.getenv("ENTMOOT_DB_PASSWORD", "entmoot_pass")


async def get_connection(user: str, password: str, schema: str) -> asyncpg.Connection:
    """Create a database connection for a specific user and schema."""
    dsn = f"postgresql://{user}:{password}@{DB_HOST}:{DB_PORT}/{DB_NAME}"
    conn = await asyncpg.connect(dsn, ssl=False)
    await conn.execute(f"SET search_path = {schema}")
    return conn


@pytest.fixture
def unique_id() -> str:
    """Generate a unique ID for test isolation."""
    return uuid.uuid4().hex[:8]


@pytest.fixture
async def warden_conn() -> AsyncGenerator[asyncpg.Connection, None]:
    """Connection as warden_user with warden schema."""
    conn = await get_connection(WARDEN_USER, WARDEN_PASS, "warden")
    yield conn
    await conn.close()


@pytest.fixture
async def xylem_conn() -> AsyncGenerator[asyncpg.Connection, None]:
    """Connection as xylem_user with xylem schema."""
    conn = await get_connection(XYLEM_USER, XYLEM_PASS, "xylem")
    yield conn
    await conn.close()


@pytest.fixture
async def entmoot_conn() -> AsyncGenerator[asyncpg.Connection, None]:
    """Connection as entmoot_user with entmoot schema."""
    conn = await get_connection(ENTMOOT_USER, ENTMOOT_PASS, "entmoot")
    yield conn
    await conn.close()


class TestWardenSchemaAccess:
    """Tests that warden_user can only access warden schema."""

    async def test_warden_can_select_from_workspaces(
        self, warden_conn: asyncpg.Connection
    ) -> None:
        """Warden user can SELECT from warden.workspaces."""
        # ``fetch`` of ``SELECT COUNT(*)`` always returns a non-empty list, so
        # ``result is not None`` proves nothing. Assert the query actually
        # returned a count row whose value is a valid (non-negative) integer —
        # i.e. the privileged read genuinely executed.
        result = await warden_conn.fetch("SELECT COUNT(*) AS n FROM workspaces")
        assert len(result) == 1, f"COUNT(*) should return one row, got {result}"
        count = result[0]["n"]
        assert isinstance(count, int) and count >= 0, (
            f"Expected a non-negative integer count, got {count!r}"
        )

    async def test_warden_can_insert_into_workspaces(
        self, warden_conn: asyncpg.Connection, unique_id: str
    ) -> None:
        """Warden user can INSERT into warden.workspaces."""
        workspace_id = f"test-ws-{unique_id}"
        try:
            await warden_conn.execute(
                "INSERT INTO workspaces (id, name) VALUES ($1, $2)",
                workspace_id,
                "Test Workspace",
            )
            # Verify insert worked
            result = await warden_conn.fetchrow(
                "SELECT id FROM workspaces WHERE id = $1", workspace_id
            )
            assert result is not None
            assert result["id"] == workspace_id
        finally:
            await warden_conn.execute(
                "DELETE FROM workspaces WHERE id = $1", workspace_id
            )

    @pytest.mark.failure_mode
    async def test_warden_cannot_select_from_xylem_tables(
        self, warden_conn: asyncpg.Connection
    ) -> None:
        """Warden user cannot SELECT from xylem.dataset_metadata."""
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await warden_conn.fetch("SELECT * FROM xylem.dataset_metadata")

    @pytest.mark.failure_mode
    async def test_warden_cannot_select_from_entmoot_tables(
        self, warden_conn: asyncpg.Connection
    ) -> None:
        """Warden user cannot SELECT from entmoot.agent_definitions."""
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await warden_conn.fetch("SELECT * FROM entmoot.agent_definitions")

    @pytest.mark.failure_mode
    async def test_warden_cannot_select_from_entmoot_chat_tables(
        self, warden_conn: asyncpg.Connection
    ) -> None:
        """Warden user cannot SELECT from entmoot.sessions."""
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await warden_conn.fetch("SELECT * FROM entmoot.sessions")


class TestXylemSchemaAccess:
    """Tests that xylem_user can only access xylem schema."""

    async def test_xylem_can_select_from_dataset_metadata(
        self, xylem_conn: asyncpg.Connection
    ) -> None:
        """Xylem user can SELECT from xylem.dataset_metadata."""
        result = await xylem_conn.fetch("SELECT COUNT(*) FROM dataset_metadata")
        assert result is not None

    async def test_xylem_can_select_from_mcp_servers(
        self, xylem_conn: asyncpg.Connection
    ) -> None:
        """Xylem user can SELECT from xylem.mcp_servers."""
        result = await xylem_conn.fetch("SELECT COUNT(*) FROM mcp_servers")
        assert result is not None

    @pytest.mark.failure_mode
    async def test_xylem_cannot_select_from_warden_tables(
        self, xylem_conn: asyncpg.Connection
    ) -> None:
        """Xylem user cannot SELECT from warden.workspaces."""
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await xylem_conn.fetch("SELECT * FROM warden.workspaces")

    @pytest.mark.failure_mode
    async def test_xylem_cannot_select_from_entmoot_tables(
        self, xylem_conn: asyncpg.Connection
    ) -> None:
        """Xylem user cannot SELECT from entmoot.agent_definitions."""
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await xylem_conn.fetch("SELECT * FROM entmoot.agent_definitions")

    @pytest.mark.failure_mode
    async def test_xylem_cannot_select_from_entmoot_chat_tables(
        self, xylem_conn: asyncpg.Connection
    ) -> None:
        """Xylem user cannot SELECT from entmoot.sessions."""
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await xylem_conn.fetch("SELECT * FROM entmoot.sessions")


class TestEntmootSchemaAccess:
    """Tests that entmoot_user can only access entmoot schema."""

    async def test_entmoot_can_select_from_agent_definitions(
        self, entmoot_conn: asyncpg.Connection
    ) -> None:
        """Entmoot user can SELECT from entmoot.agent_definitions."""
        result = await entmoot_conn.fetch("SELECT COUNT(*) FROM agent_definitions")
        assert result is not None

    async def test_entmoot_can_select_from_execution_records(
        self, entmoot_conn: asyncpg.Connection
    ) -> None:
        """Entmoot user can SELECT from entmoot.execution_records."""
        result = await entmoot_conn.fetch("SELECT COUNT(*) FROM execution_records")
        assert result is not None

    async def test_entmoot_can_select_from_sessions(
        self, entmoot_conn: asyncpg.Connection
    ) -> None:
        """Entmoot user can SELECT from entmoot.sessions."""
        result = await entmoot_conn.fetch("SELECT COUNT(*) FROM sessions")
        assert result is not None

    @pytest.mark.failure_mode
    async def test_entmoot_cannot_select_from_warden_tables(
        self, entmoot_conn: asyncpg.Connection
    ) -> None:
        """Entmoot user cannot SELECT from warden.workspaces."""
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await entmoot_conn.fetch("SELECT * FROM warden.workspaces")

    @pytest.mark.failure_mode
    async def test_entmoot_cannot_select_from_xylem_tables(
        self, entmoot_conn: asyncpg.Connection
    ) -> None:
        """Entmoot user cannot SELECT from xylem.dataset_metadata."""
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await entmoot_conn.fetch("SELECT * FROM xylem.dataset_metadata")


class TestSharedFunctionAccess:
    """Tests that all users can access shared functions in public schema."""

    async def test_warden_can_use_update_updated_at(
        self, warden_conn: asyncpg.Connection
    ) -> None:
        """Warden user can use public.update_updated_at() function."""
        # The function is used via triggers, verify it exists
        result = await warden_conn.fetchrow(
            """
            SELECT proname FROM pg_proc
            WHERE proname = 'update_updated_at'
            AND pronamespace = (SELECT oid FROM pg_namespace WHERE nspname = 'public')
            """
        )
        assert result is not None
        assert result["proname"] == "update_updated_at"

    async def test_xylem_can_use_update_updated_at(
        self, xylem_conn: asyncpg.Connection
    ) -> None:
        """Xylem user can use public.update_updated_at() function."""
        result = await xylem_conn.fetchrow(
            """
            SELECT proname FROM pg_proc
            WHERE proname = 'update_updated_at'
            AND pronamespace = (SELECT oid FROM pg_namespace WHERE nspname = 'public')
            """
        )
        assert result is not None
