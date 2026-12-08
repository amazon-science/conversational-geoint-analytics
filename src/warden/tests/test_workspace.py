"""Tests for workspace module."""

import re
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.warden.workspace.generator import generate_workspace_id
from fangorn.warden.workspace.store import PostgresWorkspaceStore


class TestGenerateWorkspaceId:
    """Tests for workspace ID generation."""

    def test_generate_workspace_id_format(self):
        """Test that generated ID has correct format."""
        workspace_id = generate_workspace_id()
        assert workspace_id.startswith("ws-")
        assert len(workspace_id) == 15  # "ws-" + 12 hex chars

    def test_generate_workspace_id_hex_suffix(self):
        """Test that suffix is valid hex."""
        workspace_id = generate_workspace_id()
        suffix = workspace_id[3:]  # Remove "ws-" prefix
        assert re.match(r"^[0-9a-f]{12}$", suffix)

    def test_generate_workspace_id_uniqueness(self):
        """Test that generated IDs are unique."""
        ids = {generate_workspace_id() for _ in range(100)}
        assert len(ids) == 100


class TestPostgresWorkspaceStore:
    """Tests for PostgresWorkspaceStore."""

    @pytest.fixture
    def mock_pool(self):
        """Create a mock asyncpg pool."""
        pool = MagicMock()
        return pool

    @pytest.fixture
    def store(self, mock_pool):
        """Create a store with mock pool."""
        return PostgresWorkspaceStore(mock_pool)

    @pytest.mark.asyncio
    async def test_get_workspace_for_user_found(self, store, mock_pool):
        """Test get_workspace_for_user returns correct workspace."""
        # Setup mock
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value={"workspace_id": "ws-demo-fangorn"})
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        result = await store.get_workspace_for_user("analyst")

        assert result == "ws-demo-fangorn"
        mock_conn.fetchrow.assert_called_once()
        call_args = mock_conn.fetchrow.call_args
        assert "archived_at IS NULL" in call_args[0][0]
        assert call_args[0][1] == "analyst"

    @pytest.mark.asyncio
    async def test_get_workspace_for_user_not_found(self, store, mock_pool):
        """Test get_workspace_for_user returns None for unknown user."""
        # Setup mock
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value=None)
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        result = await store.get_workspace_for_user("unknown-user")

        assert result is None

    @pytest.mark.asyncio
    async def test_create_workspace(self, store, mock_pool):
        """Test create_workspace creates and returns workspace ID."""
        # Setup mock
        mock_conn = AsyncMock()
        mock_conn.execute = AsyncMock()
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        result = await store.create_workspace("Test Workspace")

        assert result.startswith("ws-")
        assert len(result) == 15
        mock_conn.execute.assert_called_once()
        call_args = mock_conn.execute.call_args
        assert "INSERT INTO workspaces" in call_args[0][0]
        assert call_args[0][2] == "Test Workspace"

    @pytest.mark.asyncio
    async def test_add_user_to_workspace(self, store, mock_pool):
        """Test add_user_to_workspace adds user with role."""
        # Setup mock
        mock_conn = AsyncMock()
        mock_conn.execute = AsyncMock()
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        await store.add_user_to_workspace("user-123", "ws-demo-fangorn", "admin")

        mock_conn.execute.assert_called_once()
        call_args = mock_conn.execute.call_args
        assert "INSERT INTO user_workspace_memberships" in call_args[0][0]
        assert call_args[0][1] == "user-123"
        assert call_args[0][2] == "ws-demo-fangorn"
        assert call_args[0][3] == "admin"

    @pytest.mark.asyncio
    async def test_add_user_to_workspace_default_role(self, store, mock_pool):
        """Test add_user_to_workspace uses default member role."""
        # Setup mock
        mock_conn = AsyncMock()
        mock_conn.execute = AsyncMock()
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        await store.add_user_to_workspace("user-456", "ws-demo-fangorn")

        call_args = mock_conn.execute.call_args
        assert call_args[0][3] == "member"


class AsyncContextManager:
    """Helper class to create async context manager from mock."""

    def __init__(self, mock_conn):
        self.mock_conn = mock_conn

    async def __aenter__(self):
        return self.mock_conn

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        pass
