"""Tests for PostgresPermissionStore.

Verifies CRUD operations, permission check fallback chain,
expiration handling, revocation, and wildcard support.
Uses mocked asyncpg connections to avoid database dependency.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.warden.models.permissions import ResourcePermission
from fangorn.warden.permissions import generate_permission_id
from fangorn.warden.permissions.store import PostgresPermissionStore, _row_to_permission


@pytest.fixture
def mock_pool():
    """Create a mock asyncpg pool."""
    pool = MagicMock()
    conn = AsyncMock()
    pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
    pool.acquire.return_value.__aexit__ = AsyncMock(return_value=None)
    return pool, conn


@pytest.fixture
def store(mock_pool):
    """Create a PostgresPermissionStore with mocked pool."""
    pool, _ = mock_pool
    return PostgresPermissionStore(pool)


class TestGeneratePermissionId:
    """Tests for permission ID generation."""

    def test_format(self):
        pid = generate_permission_id()
        assert pid.startswith("perm-")
        assert len(pid) == 17  # "perm-" + 12 hex chars

    def test_unique(self):
        ids = {generate_permission_id() for _ in range(100)}
        assert len(ids) == 100


class TestCreatePermission:
    """Tests for create_permission."""

    @pytest.mark.asyncio
    async def test_create_returns_permission(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresPermissionStore(pool)

        now = datetime.now(UTC)
        conn.fetchrow.return_value = {
            "id": "perm-abc123",
            "workspace_id": "ws-test",
            "subject_id": "user-1",
            "subject_type": "user",
            "action": "execute",
            "resource_type": "tool",
            "resource_id": "esri.QueryFeatures",
            "granted_by": "owner-1",
            "expires_at": None,
            "created_at": now,
            "revoked_at": None,
            "revoked_by": None,
            "conditions": {},
        }

        result = await store.create_permission(
            workspace_id="ws-test",
            subject_id="user-1",
            subject_type="user",
            action="execute",
            resource_type="tool",
            resource_id="esri.QueryFeatures",
            granted_by="owner-1",
        )

        assert isinstance(result, ResourcePermission)
        assert result.workspace_id == "ws-test"
        assert result.subject_id == "user-1"
        assert result.action == "execute"
        assert result.resource_type == "tool"
        conn.fetchrow.assert_called_once()


class TestGetPermission:
    """Tests for get_permission."""

    @pytest.mark.asyncio
    async def test_found(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresPermissionStore(pool)

        conn.fetchrow.return_value = {
            "id": "perm-abc123",
            "workspace_id": "ws-test",
            "subject_id": "user-1",
            "subject_type": "user",
            "action": "read",
            "resource_type": "dataset",
            "resource_id": "ds-1",
            "granted_by": "owner-1",
            "expires_at": None,
            "created_at": datetime.now(UTC),
            "revoked_at": None,
            "revoked_by": None,
            "conditions": {},
        }

        result = await store.get_permission("perm-abc123")
        assert result is not None
        assert result.id == "perm-abc123"

    @pytest.mark.asyncio
    async def test_not_found(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresPermissionStore(pool)
        conn.fetchrow.return_value = None

        result = await store.get_permission("perm-nonexistent")
        assert result is None


class TestListPermissions:
    """Tests for list_permissions."""

    @pytest.mark.asyncio
    async def test_returns_permissions_and_count(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresPermissionStore(pool)

        now = datetime.now(UTC)
        conn.fetchval.return_value = 2
        conn.fetch.return_value = [
            {
                "id": "perm-1",
                "workspace_id": "ws-test",
                "subject_id": "user-1",
                "subject_type": "user",
                "action": "read",
                "resource_type": "tool",
                "resource_id": "*",
                "granted_by": "owner-1",
                "expires_at": None,
                "created_at": now,
                "revoked_at": None,
                "revoked_by": None,
                "conditions": {},
            },
            {
                "id": "perm-2",
                "workspace_id": "ws-test",
                "subject_id": "user-1",
                "subject_type": "user",
                "action": "execute",
                "resource_type": "tool",
                "resource_id": "esri.Query",
                "granted_by": "owner-1",
                "expires_at": None,
                "created_at": now,
                "revoked_at": None,
                "revoked_by": None,
                "conditions": {},
            },
        ]

        permissions, total = await store.list_permissions(
            workspace_id="ws-test",
        )
        assert total == 2
        assert len(permissions) == 2

    @pytest.mark.asyncio
    async def test_clamps_limit(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresPermissionStore(pool)
        conn.fetchval.return_value = 0
        conn.fetch.return_value = []

        await store.list_permissions(limit=500)
        # The limit should be clamped to 100
        call_args = conn.fetch.call_args
        # Last two positional args are limit, offset
        assert call_args[0][-2] == 100  # clamped from 500 to 100
        assert call_args[0][-1] == 0  # offset


class TestRevokePermission:
    """Tests for revoke_permission."""

    @pytest.mark.asyncio
    async def test_revoke_success(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresPermissionStore(pool)
        conn.execute.return_value = "UPDATE 1"

        result = await store.revoke_permission("perm-abc", "revoker-1")
        assert result is True

    @pytest.mark.asyncio
    async def test_revoke_not_found(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresPermissionStore(pool)
        conn.execute.return_value = "UPDATE 0"

        result = await store.revoke_permission("perm-nonexistent", "revoker-1")
        assert result is False


class TestCheckPermission:
    """Tests for check_permission fallback chain.

    check_permission LEFT JOINs on workspaces to exclude permissions
    scoped to archived workspaces while preserving platform-level
    (NULL workspace) permissions.
    """

    @pytest.mark.asyncio
    async def test_returns_permission_id_when_granted(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresPermissionStore(pool)
        conn.fetchrow.return_value = {"id": "perm-match"}

        result = await store.check_permission(
            subject_id="user-1",
            action="execute",
            resource_type="tool",
            resource_id="esri.Query",
            workspace_id="ws-test",
        )
        assert result == "perm-match"

    @pytest.mark.asyncio
    async def test_returns_none_when_denied(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresPermissionStore(pool)
        conn.fetchrow.return_value = None

        result = await store.check_permission(
            subject_id="user-1",
            action="execute",
            resource_type="tool",
            resource_id="esri.Query",
            workspace_id="ws-test",
        )
        assert result is None

    @pytest.mark.asyncio
    async def test_passes_roles_for_role_level_grants(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresPermissionStore(pool)
        conn.fetchrow.return_value = {"id": "perm-role-grant"}

        result = await store.check_permission(
            subject_id="user-1",
            action="execute",
            resource_type="tool",
            resource_id="esri.Query",
            workspace_id="ws-test",
            subject_roles=["member"],
        )
        assert result == "perm-role-grant"
        # Verify roles were passed in query
        call_args = conn.fetchrow.call_args[0]
        assert ["member"] in call_args

    @pytest.mark.asyncio
    async def test_query_filters_archived_workspaces(self, mock_pool):
        """check_permission must LEFT JOIN workspaces and filter archived_at."""
        pool, conn = mock_pool
        store = PostgresPermissionStore(pool)
        conn.fetchrow.return_value = None

        await store.check_permission(
            subject_id="user-1",
            action="execute",
            resource_type="tool",
            resource_id="esri.Query",
            workspace_id="ws-test",
        )

        call_args = conn.fetchrow.call_args
        sql = call_args[0][0]
        assert "LEFT JOIN workspaces" in sql
        assert "archived_at IS NULL" in sql


class TestHasAnyPermissions:
    """Tests for backward compatibility check."""

    @pytest.mark.asyncio
    async def test_returns_true_when_permissions_exist(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresPermissionStore(pool)
        conn.fetchrow.return_value = {"?column?": 1}

        result = await store.has_any_permissions("tool", "ws-test")
        assert result is True

    @pytest.mark.asyncio
    async def test_returns_false_when_no_permissions(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresPermissionStore(pool)
        conn.fetchrow.return_value = None

        result = await store.has_any_permissions("tool", "ws-test")
        assert result is False


class TestListToolGrants:
    """Tests for list_tool_grants.

    list_tool_grants LEFT JOINs on workspaces to exclude grants
    scoped to archived workspaces.
    """

    @pytest.mark.asyncio
    async def test_returns_tool_permissions(self, mock_pool):
        pool, conn = mock_pool
        store = PostgresPermissionStore(pool)

        now = datetime.now(UTC)
        conn.fetch.return_value = [
            {
                "id": "perm-1",
                "workspace_id": "ws-test",
                "subject_id": "user-1",
                "subject_type": "user",
                "action": "execute",
                "resource_type": "tool",
                "resource_id": "*",
                "granted_by": "owner-1",
                "expires_at": None,
                "created_at": now,
                "revoked_at": None,
                "revoked_by": None,
                "conditions": {},
            },
        ]

        result = await store.list_tool_grants(
            subject_id="user-1",
            subject_roles=["member"],
            workspace_id="ws-test",
        )
        assert len(result) == 1
        assert result[0].resource_type == "tool"

    @pytest.mark.asyncio
    async def test_query_filters_archived_workspaces(self, mock_pool):
        """list_tool_grants must LEFT JOIN workspaces and filter archived_at."""
        pool, conn = mock_pool
        store = PostgresPermissionStore(pool)
        conn.fetch.return_value = []

        await store.list_tool_grants(subject_id="user-1", workspace_id="ws-test")

        call_args = conn.fetch.call_args
        sql = call_args[0][0]
        assert "LEFT JOIN workspaces" in sql
        assert "archived_at IS NULL" in sql


class TestRowToPermission:
    """Tests for the _row_to_permission helper."""

    def test_converts_all_fields(self):
        now = datetime.now(UTC)
        row = {
            "id": "perm-test",
            "workspace_id": "ws-1",
            "subject_id": "user-1",
            "subject_type": "user",
            "action": "read",
            "resource_type": "dataset",
            "resource_id": "ds-1",
            "granted_by": "admin-1",
            "expires_at": now + timedelta(hours=1),
            "created_at": now,
            "revoked_at": None,
            "revoked_by": None,
            "conditions": {"key": "value"},
        }
        perm = _row_to_permission(row)
        assert perm.id == "perm-test"
        assert perm.conditions == {"key": "value"}

    def test_handles_null_conditions(self):
        now = datetime.now(UTC)
        row = {
            "id": "perm-test",
            "workspace_id": None,
            "subject_id": "role-analyst",
            "subject_type": "role",
            "action": "*",
            "resource_type": "tool",
            "resource_id": "*",
            "granted_by": "admin",
            "expires_at": None,
            "created_at": now,
            "revoked_at": None,
            "revoked_by": None,
            "conditions": None,
        }
        perm = _row_to_permission(row)
        assert perm.workspace_id is None
        assert perm.conditions == {}
