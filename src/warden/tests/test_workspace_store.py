"""Tests for workspace store methods.

These tests verify the PostgresWorkspaceStore behavior for:
- get_user_memberships
- list_workspaces_for_user
- create_workspace_with_owner
- update_workspace
- delete_workspace
- member management methods
- count_owners
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.warden.workspace.store import PostgresWorkspaceStore


class AsyncContextManager:
    """Helper class to create async context manager from mock."""

    def __init__(self, mock_conn):
        self.mock_conn = mock_conn

    async def __aenter__(self):
        return self.mock_conn

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        pass


class TestGetUserMemberships:
    """Tests for get_user_memberships method."""

    @pytest.fixture
    def mock_pool(self):
        """Create a mock asyncpg pool."""
        return MagicMock()

    @pytest.fixture
    def store(self, mock_pool):
        """Create a store with mock pool."""
        return PostgresWorkspaceStore(mock_pool)

    @pytest.mark.asyncio
    async def test_returns_all_memberships(self, store, mock_pool):
        """Test get_user_memberships returns all workspace memberships."""
        mock_conn = AsyncMock()
        now = datetime.now(UTC)
        mock_conn.fetch = AsyncMock(
            return_value=[
                {
                    "user_id": "user-123",
                    "workspace_id": "ws-abc",
                    "role": "owner",
                    "created_at": now,
                },
                {
                    "user_id": "user-123",
                    "workspace_id": "ws-def",
                    "role": "member",
                    "created_at": now,
                },
            ]
        )
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        result = await store.get_user_memberships("user-123")

        assert len(result) == 2
        assert result[0].workspace_id == "ws-abc"
        assert result[0].role == "owner"
        assert result[1].workspace_id == "ws-def"
        assert result[1].role == "member"

    @pytest.mark.asyncio
    async def test_returns_empty_for_new_user(self, store, mock_pool):
        """Test get_user_memberships returns empty list for user with no workspaces."""
        mock_conn = AsyncMock()
        mock_conn.fetch = AsyncMock(return_value=[])
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        result = await store.get_user_memberships("new-user")

        assert result == []


class TestCountOwners:
    """Tests for count_owners method.

    count_owners JOINs on workspaces to only count owners in active workspaces.
    """

    @pytest.fixture
    def mock_pool(self):
        """Create a mock asyncpg pool."""
        return MagicMock()

    @pytest.fixture
    def store(self, mock_pool):
        """Create a store with mock pool."""
        return PostgresWorkspaceStore(mock_pool)

    @pytest.mark.asyncio
    async def test_returns_owner_count(self, store, mock_pool):
        """Test count_owners returns correct count."""
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value={"count": 2})
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        result = await store.count_owners("ws-abc")

        assert result == 2

    @pytest.mark.asyncio
    async def test_returns_zero_for_no_owners(self, store, mock_pool):
        """Test count_owners returns 0 when no owners exist."""
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value={"count": 0})
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        result = await store.count_owners("ws-abc")

        assert result == 0

    @pytest.mark.asyncio
    async def test_query_filters_archived_workspaces(self, store, mock_pool):
        """count_owners must JOIN workspaces and filter archived_at."""
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value={"count": 0})
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        await store.count_owners("ws-abc")

        call_args = mock_conn.fetchrow.call_args
        sql = call_args[0][0]
        assert "JOIN workspaces" in sql
        assert "archived_at IS NULL" in sql


class TestCreateWorkspaceWithOwner:
    """Tests for create_workspace_with_owner method."""

    @pytest.fixture
    def mock_pool(self):
        """Create a mock asyncpg pool."""
        return MagicMock()

    @pytest.fixture
    def store(self, mock_pool):
        """Create a store with mock pool."""
        return PostgresWorkspaceStore(mock_pool)

    @pytest.mark.asyncio
    async def test_creates_workspace_and_membership(self, store, mock_pool):
        """Test create_workspace_with_owner creates workspace and owner membership."""
        mock_conn = AsyncMock()
        mock_conn.execute = AsyncMock()

        # Mock transaction context manager
        mock_transaction = AsyncMock()
        mock_transaction.__aenter__ = AsyncMock(return_value=None)
        mock_transaction.__aexit__ = AsyncMock(return_value=None)
        mock_conn.transaction = MagicMock(return_value=mock_transaction)

        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        result = await store.create_workspace_with_owner(
            name="Test Workspace",
            owner_id="user-123",
            workspace_type="team",
        )

        assert result.startswith("ws-")
        calls = mock_conn.execute.await_args_list
        assert len(calls) == 2
        assert "INSERT INTO workspaces" in calls[0].args[0]
        assert calls[0].args[1:] == (result, "Test Workspace", "user-123", "team")
        assert "INSERT INTO user_workspace_memberships" in calls[1].args[0]
        assert calls[1].args[1:] == ("user-123", result)


class TestEnsurePersonalWorkspace:
    """Tests for ensure_personal_workspace method."""

    @pytest.fixture
    def mock_conn(self):
        conn = AsyncMock()
        transaction = AsyncMock()
        transaction.__aenter__ = AsyncMock(return_value=None)
        transaction.__aexit__ = AsyncMock(return_value=None)
        conn.transaction = MagicMock(return_value=transaction)
        return conn

    @pytest.fixture
    def store(self, mock_conn):
        pool = MagicMock()
        pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))
        return PostgresWorkspaceStore(pool)

    @pytest.mark.asyncio
    async def test_returns_the_existing_personal_workspace(self, store, mock_conn):
        mock_conn.fetchval = AsyncMock(return_value="ws-personal")

        result = await store.ensure_personal_workspace("user-123")

        assert result == ("ws-personal", False)
        lookup_sql = mock_conn.fetchval.await_args.args[0]
        assert "workspace_type = 'personal'" in lookup_sql
        assert "archived_at IS NULL" in lookup_sql
        # Only the lock ran: nothing was inserted.
        assert mock_conn.execute.await_count == 1

    @pytest.mark.asyncio
    async def test_provisions_one_when_absent(self, store, mock_conn):
        mock_conn.fetchval = AsyncMock(return_value=None)

        workspace_id, created = await store.ensure_personal_workspace("user-123")

        assert created is True
        assert workspace_id.startswith("ws-")
        calls = mock_conn.execute.await_args_list
        assert "pg_advisory_xact_lock" in calls[0].args[0]
        assert "INSERT INTO workspaces" in calls[1].args[0]
        assert calls[1].args[1:] == (workspace_id, "Personal", "user-123", "personal")
        assert "INSERT INTO user_workspace_memberships" in calls[2].args[0]
        assert calls[2].args[1:] == ("user-123", workspace_id)

    @pytest.mark.asyncio
    async def test_locks_before_looking_up(self, store, mock_conn):
        """The lock must precede the lookup, or two first calls both insert."""
        order: list[str] = []
        mock_conn.execute = AsyncMock(side_effect=lambda *a: order.append("lock"))
        mock_conn.fetchval = AsyncMock(
            side_effect=lambda *a: order.append("lookup") or "ws-personal"
        )

        await store.ensure_personal_workspace("user-123")

        assert order == ["lock", "lookup"]


class TestListWorkspacesForUser:
    """Tests for list_workspaces_for_user method."""

    @pytest.fixture
    def mock_pool(self):
        """Create a mock asyncpg pool."""
        return MagicMock()

    @pytest.fixture
    def store(self, mock_pool):
        """Create a store with mock pool."""
        return PostgresWorkspaceStore(mock_pool)

    @pytest.mark.asyncio
    async def test_returns_workspace_summaries(self, store, mock_pool):
        """Test list_workspaces_for_user returns summaries with role and count."""
        mock_conn = AsyncMock()
        now = datetime.now(UTC)
        mock_conn.fetchval = AsyncMock(return_value=1)  # Total count
        mock_conn.fetch = AsyncMock(
            return_value=[
                {
                    "id": "ws-abc",
                    "name": "Workspace A",
                    "created_at": now,
                    "role": "owner",
                    "member_count": 3,
                },
            ]
        )
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        listing = await store.list_workspaces_for_user("user-123")

        assert len(listing.workspaces) == 1
        assert listing.total == 1
        assert listing.workspaces[0].id == "ws-abc"
        assert listing.workspaces[0].role == "owner"
        assert listing.workspaces[0].member_count == 3

    @pytest.mark.asyncio
    @pytest.mark.parametrize("workspace_type", [None, "team"])
    async def test_lists_only_memberships(self, store, mock_pool, workspace_type):
        """Only workspaces the user is a member of are listed, typed or not."""
        mock_conn = AsyncMock()
        mock_conn.fetchval = AsyncMock(return_value=0)
        mock_conn.fetch = AsyncMock(return_value=[])
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        await store.list_workspaces_for_user("user-123", workspace_type=workspace_type)

        for call in (mock_conn.fetchval.call_args, mock_conn.fetch.call_args):
            sql = call.args[0]
            assert "JOIN user_workspace_memberships m" in sql
            assert "LEFT JOIN" not in sql
            assert "m.user_id = $1" in sql
            assert call.args[1:3] == ("user-123", workspace_type)


class TestGetWorkspace:
    """Tests for get_workspace method."""

    @pytest.fixture
    def mock_pool(self):
        """Create a mock asyncpg pool."""
        return MagicMock()

    @pytest.fixture
    def store(self, mock_pool):
        """Create a store with mock pool."""
        return PostgresWorkspaceStore(mock_pool)

    @pytest.mark.asyncio
    async def test_returns_workspace(self, store, mock_pool):
        """Test get_workspace returns full workspace details."""
        mock_conn = AsyncMock()
        now = datetime.now(UTC)
        mock_conn.fetchrow = AsyncMock(
            return_value={
                "id": "ws-abc",
                "name": "Test Workspace",
                "workspace_type": "team",
                "owner_id": "user-123",
                "created_at": now,
                "archived_at": None,
                "settings": {},
            }
        )
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        result = await store.get_workspace("ws-abc")

        assert result is not None
        assert result.id == "ws-abc"
        assert result.name == "Test Workspace"
        assert result.owner_id == "user-123"
        assert result.workspace_type == "team"

    @pytest.mark.asyncio
    async def test_returns_none_for_missing(self, store, mock_pool):
        """Test get_workspace returns None for non-existent workspace."""
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value=None)
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        result = await store.get_workspace("ws-nonexistent")

        assert result is None


class TestDeleteWorkspace:
    """Tests for delete_workspace method."""

    @pytest.fixture
    def mock_pool(self):
        """Create a mock asyncpg pool."""
        return MagicMock()

    @pytest.fixture
    def store(self, mock_pool):
        """Create a store with mock pool."""
        return PostgresWorkspaceStore(mock_pool)

    @pytest.mark.asyncio
    async def test_soft_deletes_workspace(self, store, mock_pool):
        """delete_workspace sets archived_at in a single write (no grant cascade).

        Scheduled runs derive authority from live membership, so archiving a
        workspace stops them at the next run with nothing to revoke here.
        """
        mock_conn = AsyncMock()
        mock_conn.execute = AsyncMock(return_value="UPDATE 1")
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        result = await store.delete_workspace("ws-abc")

        assert result is True
        mock_conn.execute.assert_awaited_once()
        assert "UPDATE workspaces" in mock_conn.execute.await_args_list[0].args[0]

    @pytest.mark.asyncio
    async def test_returns_false_for_missing(self, store, mock_pool):
        """A missing/already-archived workspace returns False."""
        mock_conn = AsyncMock()
        mock_conn.execute = AsyncMock(return_value="UPDATE 0")
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        result = await store.delete_workspace("ws-nonexistent")

        assert result is False


class TestMemberManagement:
    """Tests for member management methods."""

    @pytest.fixture
    def mock_pool(self):
        """Create a mock asyncpg pool."""
        return MagicMock()

    @pytest.fixture
    def store(self, mock_pool):
        """Create a store with mock pool."""
        return PostgresWorkspaceStore(mock_pool)

    @pytest.mark.asyncio
    async def test_list_members(self, store, mock_pool):
        """Test list_members returns all workspace members."""
        mock_conn = AsyncMock()
        now = datetime.now(UTC)
        mock_conn.fetchval = AsyncMock(return_value=2)  # Total count
        mock_conn.fetch = AsyncMock(
            return_value=[
                {
                    "user_id": "user-123",
                    "email": "owner@fangorn.dev",
                    "name": "Owner User",
                    "role": "owner",
                    "created_at": now,
                    "invited_by": None,
                },
                {
                    "user_id": "user-456",
                    "email": "member@fangorn.dev",
                    "name": "Member User",
                    "role": "member",
                    "created_at": now,
                    "invited_by": "user-123",
                },
            ]
        )
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        members, total = await store.list_members("ws-abc")

        assert len(members) == 2
        assert total == 2
        assert members[0].user_id == "user-123"
        assert members[1].invited_by == "user-123"

    @pytest.mark.asyncio
    async def test_add_member(self, store, mock_pool):
        """Test add_member creates membership with invited_by."""
        mock_conn = AsyncMock()
        now = datetime.now(UTC)
        mock_conn.fetchrow = AsyncMock(
            return_value={
                "user_id": "user-456",
                "role": "member",
                "created_at": now,
                "invited_by": "user-123",
            }
        )
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        result = await store.add_member(
            workspace_id="ws-abc",
            user_id="user-456",
            role="member",
            invited_by="user-123",
        )

        assert result.user_id == "user-456"
        assert result.role == "member"
        assert result.invited_by == "user-123"

    @pytest.mark.asyncio
    async def test_remove_member(self, store, mock_pool):
        """Test remove_member deletes membership."""
        mock_conn = AsyncMock()
        mock_conn.execute = AsyncMock(return_value="DELETE 1")
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        result = await store.remove_member("ws-abc", "user-456")

        assert result is True

    @pytest.mark.asyncio
    async def test_update_member_role(self, store, mock_pool):
        """Test update_member_role changes role."""
        mock_conn = AsyncMock()
        mock_conn.execute = AsyncMock(return_value="UPDATE 1")
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        result = await store.update_member_role("ws-abc", "user-456", "viewer")

        assert result is True

    @pytest.mark.asyncio
    async def test_get_user_role(self, store, mock_pool):
        """Test get_user_role returns user's role."""
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value={"role": "member"})
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        result = await store.get_user_role("ws-abc", "user-456")

        assert result == "member"

    @pytest.mark.asyncio
    async def test_get_user_role_returns_none_for_non_member(self, store, mock_pool):
        """Test get_user_role returns None for non-member."""
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value=None)
        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        result = await store.get_user_role("ws-abc", "non-member")

        assert result is None


class TestAtomicMemberOperations:
    """Tests for atomic member operations with last-owner protection."""

    @pytest.fixture
    def mock_pool(self):
        """Create a mock asyncpg pool."""
        return MagicMock()

    @pytest.fixture
    def store(self, mock_pool):
        """Create a store with mock pool."""
        return PostgresWorkspaceStore(mock_pool)

    @pytest.mark.asyncio
    async def test_remove_member_atomic_success(self, store, mock_pool):
        """Test remove_member_atomic succeeds for non-owner."""
        mock_conn = AsyncMock()
        # First fetchrow: workspace liveness check
        # Second fetchrow: membership SELECT FOR UPDATE
        mock_conn.fetchrow = AsyncMock(
            side_effect=[
                {"id": "ws-abc"},  # Active workspace
                {"role": "member"},  # Member role
            ]
        )
        mock_conn.execute = AsyncMock()

        mock_transaction = AsyncMock()
        mock_transaction.__aenter__ = AsyncMock(return_value=None)
        mock_transaction.__aexit__ = AsyncMock(return_value=None)
        mock_conn.transaction = MagicMock(return_value=mock_transaction)

        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        success, error = await store.remove_member_atomic("ws-abc", "user-456")

        assert success is True
        assert error is None

    @pytest.mark.asyncio
    async def test_remove_member_atomic_not_found(self, store, mock_pool):
        """Test remove_member_atomic returns False for non-existent member."""
        mock_conn = AsyncMock()
        # Workspace exists but member does not
        mock_conn.fetchrow = AsyncMock(
            side_effect=[
                {"id": "ws-abc"},  # Active workspace
                None,  # Member not found
            ]
        )

        mock_transaction = AsyncMock()
        mock_transaction.__aenter__ = AsyncMock(return_value=None)
        mock_transaction.__aexit__ = AsyncMock(return_value=None)
        mock_conn.transaction = MagicMock(return_value=mock_transaction)

        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        success, error = await store.remove_member_atomic("ws-abc", "non-member")

        assert success is False
        assert error is None

    @pytest.mark.asyncio
    async def test_remove_member_atomic_archived_workspace(self, store, mock_pool):
        """Test remove_member_atomic rejects archived workspace."""
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value=None)  # Workspace archived

        mock_transaction = AsyncMock()
        mock_transaction.__aenter__ = AsyncMock(return_value=None)
        mock_transaction.__aexit__ = AsyncMock(return_value=None)
        mock_conn.transaction = MagicMock(return_value=mock_transaction)

        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        success, error = await store.remove_member_atomic("ws-archived", "user-456")

        assert success is False
        assert error is None
        # Should only call fetchrow once (workspace check), not reach membership
        assert mock_conn.fetchrow.call_count == 1

    @pytest.mark.asyncio
    async def test_remove_member_atomic_last_owner_protection(self, store, mock_pool):
        """Test remove_member_atomic prevents removing last owner."""
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(
            side_effect=[
                {"id": "ws-abc"},  # Active workspace
                {"role": "owner"},  # Member is owner
            ]
        )
        mock_conn.fetch = AsyncMock(return_value=[{"user_id": "user-123"}])

        mock_transaction = AsyncMock()
        mock_transaction.__aenter__ = AsyncMock(return_value=None)
        mock_transaction.__aexit__ = AsyncMock(return_value=None)
        mock_conn.transaction = MagicMock(return_value=mock_transaction)

        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        success, error = await store.remove_member_atomic("ws-abc", "user-123")

        assert success is False
        assert error == "Cannot remove the last owner"

    @pytest.mark.asyncio
    async def test_remove_member_atomic_allows_owner_with_multiple(
        self, store, mock_pool
    ):
        """Test remove_member_atomic allows removing owner when multiple exist."""
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(
            side_effect=[
                {"id": "ws-abc"},  # Active workspace
                {"role": "owner"},  # Member is owner
            ]
        )
        mock_conn.fetch = AsyncMock(
            return_value=[{"user_id": "user-123"}, {"user_id": "user-456"}]
        )
        mock_conn.execute = AsyncMock()

        mock_transaction = AsyncMock()
        mock_transaction.__aenter__ = AsyncMock(return_value=None)
        mock_transaction.__aexit__ = AsyncMock(return_value=None)
        mock_conn.transaction = MagicMock(return_value=mock_transaction)

        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        success, error = await store.remove_member_atomic("ws-abc", "user-123")

        assert success is True
        assert error is None

    @pytest.mark.asyncio
    async def test_update_member_role_atomic_success(self, store, mock_pool):
        """Test update_member_role_atomic succeeds and returns updated member."""
        mock_conn = AsyncMock()
        now = datetime.now(UTC)
        # First: workspace check, second: membership, third: UPDATE RETURNING
        mock_conn.fetchrow = AsyncMock(
            side_effect=[
                {"id": "ws-abc"},  # Active workspace
                {"role": "member"},  # Current role
                {
                    "user_id": "user-456",
                    "role": "viewer",
                    "created_at": now,
                    "invited_by": "user-123",
                },  # Updated member
            ]
        )

        mock_transaction = AsyncMock()
        mock_transaction.__aenter__ = AsyncMock(return_value=None)
        mock_transaction.__aexit__ = AsyncMock(return_value=None)
        mock_conn.transaction = MagicMock(return_value=mock_transaction)

        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        member, error = await store.update_member_role_atomic(
            "ws-abc", "user-456", "viewer"
        )

        assert member is not None
        assert member.user_id == "user-456"
        assert member.role == "viewer"
        assert error is None

    @pytest.mark.asyncio
    async def test_update_member_role_atomic_not_found(self, store, mock_pool):
        """Test update_member_role_atomic returns None for non-existent member."""
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(
            side_effect=[
                {"id": "ws-abc"},  # Active workspace
                None,  # Member not found
            ]
        )

        mock_transaction = AsyncMock()
        mock_transaction.__aenter__ = AsyncMock(return_value=None)
        mock_transaction.__aexit__ = AsyncMock(return_value=None)
        mock_conn.transaction = MagicMock(return_value=mock_transaction)

        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        member, error = await store.update_member_role_atomic(
            "ws-abc", "non-member", "viewer"
        )

        assert member is None
        assert error is None

    @pytest.mark.asyncio
    async def test_update_member_role_atomic_archived_workspace(self, store, mock_pool):
        """Test update_member_role_atomic rejects archived workspace."""
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(return_value=None)  # Workspace archived

        mock_transaction = AsyncMock()
        mock_transaction.__aenter__ = AsyncMock(return_value=None)
        mock_transaction.__aexit__ = AsyncMock(return_value=None)
        mock_conn.transaction = MagicMock(return_value=mock_transaction)

        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        member, error = await store.update_member_role_atomic(
            "ws-archived", "user-456", "viewer"
        )

        assert member is None
        assert error is None
        assert mock_conn.fetchrow.call_count == 1

    @pytest.mark.asyncio
    async def test_update_member_role_atomic_last_owner_demotion(
        self, store, mock_pool
    ):
        """Test update_member_role_atomic prevents demoting last owner."""
        mock_conn = AsyncMock()
        mock_conn.fetchrow = AsyncMock(
            side_effect=[
                {"id": "ws-abc"},  # Active workspace
                {"role": "owner"},  # Current role is owner
            ]
        )
        mock_conn.fetch = AsyncMock(return_value=[{"user_id": "user-123"}])

        mock_transaction = AsyncMock()
        mock_transaction.__aenter__ = AsyncMock(return_value=None)
        mock_transaction.__aexit__ = AsyncMock(return_value=None)
        mock_conn.transaction = MagicMock(return_value=mock_transaction)

        mock_pool.acquire = MagicMock(return_value=AsyncContextManager(mock_conn))

        member, error = await store.update_member_role_atomic(
            "ws-abc", "user-123", "member"
        )

        assert member is None
        assert error == "Cannot demote the last owner"
