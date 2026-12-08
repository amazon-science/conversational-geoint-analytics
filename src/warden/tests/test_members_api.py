"""Tests for member management API routes.

These tests verify the member management endpoints:
- GET /api/v1/workspaces/{id}/members - list members
- POST /api/v1/workspaces/{id}/members - add member
- DELETE /api/v1/workspaces/{id}/members/{userId} - remove member
- PATCH /api/v1/workspaces/{id}/members/{userId} - update role
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood.models.delegation import (
    SCHEDULED_EXECUTION_SCOPES,
    SCHEDULER_DELEGATE_ID,
)
from fangorn.warden.api.routes.members import router
from fangorn.warden.auth.jwt_validator import JWTClaims
from fangorn.warden.auth.signing import TokenSigner
from fangorn.warden.models.workspace import Workspace, WorkspaceMember


@pytest.fixture
def mock_jwt_validator():
    """Create a mock JWT validator."""
    validator = MagicMock()
    validator.validate.return_value = JWTClaims(
        sub="user-123",
        exp=int(datetime.now(UTC).timestamp()) + 3600,
        iss="http://keycloak/realms/fangorn",
    )

    async def _validate_async(token):
        return validator.validate(token)

    validator.validate_async = AsyncMock(side_effect=_validate_async)
    return validator


@pytest.fixture
def mock_workspace_store():
    """Create a mock workspace store."""
    store = MagicMock()
    store.get_workspace = AsyncMock(return_value=None)
    store.get_user_role = AsyncMock(return_value=None)
    store.list_members = AsyncMock(return_value=([], 0))
    store.add_member = AsyncMock()
    store.add_member_atomic = AsyncMock(return_value=(None, None))
    store.remove_member_atomic = AsyncMock(return_value=(True, None))
    store.update_member_role_atomic = AsyncMock(return_value=(None, None))
    return store


@pytest.fixture
def app(mock_jwt_validator, mock_workspace_store):
    """Create test app with mocked dependencies."""
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.jwt_validator = mock_jwt_validator
    app.state.jwks_ready = True
    app.state.workspace_store = mock_workspace_store
    return app


@pytest.fixture
def client(app):
    """Create test client."""
    return TestClient(app)


@pytest.fixture
def sample_workspace():
    """Create a sample workspace."""
    return Workspace(
        id="ws-abc",
        name="Test Workspace",
        workspace_type="team",
        owner_id="user-123",
        created_at=datetime.now(UTC),
    )


class TestListMembers:
    """Tests for GET /api/v1/workspaces/{id}/members."""

    def test_returns_members_for_member(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test list members returns all members for workspace member."""
        now = datetime.now(UTC)
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = "member"
        members = [
            WorkspaceMember(
                user_id="user-123",
                role="owner",
                joined_at=now,
                invited_by=None,
            ),
            WorkspaceMember(
                user_id="user-456",
                role="member",
                joined_at=now,
                invited_by="user-123",
            ),
        ]
        mock_workspace_store.list_members.return_value = (members, 2)

        response = client.get(
            "/api/v1/workspaces/ws-abc/members",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 2
        assert data["has_more"] is False
        assert data["next_cursor"] is None

    def test_returns_403_for_non_member(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test list members returns 403 for non-member."""
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = None

        response = client.get(
            "/api/v1/workspaces/ws-abc/members",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 403


class TestAddMember:
    """Tests for POST /api/v1/workspaces/{id}/members."""

    def test_adds_member_for_owner(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test add member succeeds for owner."""
        now = datetime.now(UTC)
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.side_effect = [
            "owner",  # First call for require_workspace_manager
        ]
        mock_workspace_store.add_member_atomic.return_value = (
            WorkspaceMember(
                user_id="user-456",
                role="member",
                joined_at=now,
                invited_by="user-123",
            ),
            None,
        )

        response = client.post(
            "/api/v1/workspaces/ws-abc/members",
            json={"user_id": "user-456", "role": "member"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 201
        data = response.json()
        assert data["user_id"] == "user-456"
        assert data["invited_by"] == "user-123"

    def test_returns_403_for_member(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test add member returns 403 for member (no manage permission)."""
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = "member"

        response = client.post(
            "/api/v1/workspaces/ws-abc/members",
            json={"user_id": "user-456", "role": "member"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 403
        assert "Manage access required" in response.json()["detail"]

    def test_returns_403_for_viewer(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test add member returns 403 for viewer (no manage permission)."""
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = "viewer"

        response = client.post(
            "/api/v1/workspaces/ws-abc/members",
            json={"user_id": "user-456", "role": "member"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 403
        assert "Manage access required" in response.json()["detail"]

    def test_returns_409_for_existing_member(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test add member returns 409 if user already member."""
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.side_effect = [
            "owner",  # First call for require_workspace_manager
        ]
        mock_workspace_store.add_member_atomic.return_value = (None, "conflict")

        response = client.post(
            "/api/v1/workspaces/ws-abc/members",
            json={"user_id": "user-456", "role": "member"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 409


class TestRemoveMember:
    """Tests for DELETE /api/v1/workspaces/{id}/members/{userId}."""

    def test_removes_member_for_owner(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test remove member succeeds for owner."""
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = "owner"
        mock_workspace_store.remove_member_atomic.return_value = (True, None)

        response = client.delete(
            "/api/v1/workspaces/ws-abc/members/user-456",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 204
        mock_workspace_store.remove_member_atomic.assert_called_once()

    def test_prevents_self_removal(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test owner cannot remove themselves."""
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = "owner"

        response = client.delete(
            "/api/v1/workspaces/ws-abc/members/user-123",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 400
        assert "Cannot remove yourself" in response.json()["detail"]

    def test_prevents_last_owner_removal(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test cannot remove last owner."""
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = "owner"
        mock_workspace_store.remove_member_atomic.return_value = (
            False,
            "Cannot remove the last owner",
        )

        response = client.delete(
            "/api/v1/workspaces/ws-abc/members/user-456",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 400
        assert "last owner" in response.json()["detail"].lower()

    def test_returns_403_for_member(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test remove member returns 403 for member (no manage permission)."""
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = "member"

        response = client.delete(
            "/api/v1/workspaces/ws-abc/members/user-456",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 403
        assert "Manage access required" in response.json()["detail"]

    def test_returns_403_for_viewer(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test remove member returns 403 for viewer (no manage permission)."""
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = "viewer"

        response = client.delete(
            "/api/v1/workspaces/ws-abc/members/user-456",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 403
        assert "Manage access required" in response.json()["detail"]

    def test_returns_404_for_non_member(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test remove returns 404 for non-existent member."""
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = "owner"
        mock_workspace_store.remove_member_atomic.return_value = (False, None)

        response = client.delete(
            "/api/v1/workspaces/ws-abc/members/non-member",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 404


class TestUpdateMemberRole:
    """Tests for PATCH /api/v1/workspaces/{id}/members/{userId}."""

    def test_updates_role_for_owner(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test update role succeeds for owner."""
        now = datetime.now(UTC)
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = "owner"
        updated_member = WorkspaceMember(
            user_id="user-456",
            role="viewer",
            joined_at=now,
            invited_by="user-123",
        )
        mock_workspace_store.update_member_role_atomic.return_value = (
            updated_member,
            None,
        )

        response = client.patch(
            "/api/v1/workspaces/ws-abc/members/user-456",
            json={"role": "viewer"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 200
        mock_workspace_store.update_member_role_atomic.assert_called_once()
        data = response.json()
        assert data["role"] == "viewer"

    def test_prevents_last_owner_demotion(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test cannot demote last owner."""
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = "owner"
        mock_workspace_store.update_member_role_atomic.return_value = (
            None,
            "Cannot demote the last owner",
        )

        response = client.patch(
            "/api/v1/workspaces/ws-abc/members/user-456",
            json={"role": "member"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 400
        assert "last owner" in response.json()["detail"].lower()

    def test_returns_403_for_member(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test update role returns 403 for member (no manage permission)."""
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = "member"

        response = client.patch(
            "/api/v1/workspaces/ws-abc/members/user-456",
            json={"role": "viewer"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 403
        assert "Manage access required" in response.json()["detail"]

    def test_returns_403_for_viewer(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test update role returns 403 for viewer (no manage permission)."""
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = "viewer"

        response = client.patch(
            "/api/v1/workspaces/ws-abc/members/user-456",
            json={"role": "member"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 403
        assert "Manage access required" in response.json()["detail"]

    def test_returns_404_for_non_member(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test update returns 404 for non-existent member."""
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = "owner"
        mock_workspace_store.update_member_role_atomic.return_value = (None, None)

        response = client.patch(
            "/api/v1/workspaces/ws-abc/members/non-member",
            json={"role": "viewer"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 404

    def test_owner_promotion_succeeds(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test workspace manager can promote member to owner via PATCH."""
        now = datetime.now(UTC)
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = "owner"
        mock_workspace_store.update_member_role_atomic.return_value = (
            WorkspaceMember(
                user_id="user-456",
                role="owner",
                joined_at=now,
                invited_by="user-123",
            ),
            None,
        )

        response = client.patch(
            "/api/v1/workspaces/ws-abc/members/user-456",
            json={"role": "owner"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 200
        assert response.json()["role"] == "owner"


class TestRoleValidation:
    """Tests for role validation in member operations."""

    def test_add_member_rejects_owner_role(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test cannot add member with owner role."""
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = "owner"

        response = client.post(
            "/api/v1/workspaces/ws-abc/members",
            json={"user_id": "user-456", "role": "owner"},
            headers={"Authorization": "Bearer valid-token"},
        )

        # Should fail validation - owner not in allowed roles
        assert response.status_code == 422

    def test_add_member_accepts_member_role(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test can add member with member role."""
        now = datetime.now(UTC)
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.side_effect = [
            "owner",  # First call for require_workspace_manager
        ]
        mock_workspace_store.add_member_atomic.return_value = (
            WorkspaceMember(
                user_id="user-456",
                role="member",
                joined_at=now,
                invited_by="user-123",
            ),
            None,
        )

        response = client.post(
            "/api/v1/workspaces/ws-abc/members",
            json={"user_id": "user-456", "role": "member"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 201

    def test_add_member_accepts_viewer_role(
        self, client, mock_workspace_store, sample_workspace
    ):
        """Test can add member with viewer role."""
        now = datetime.now(UTC)
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.side_effect = [
            "owner",  # First call for require_workspace_manager
        ]
        mock_workspace_store.add_member_atomic.return_value = (
            WorkspaceMember(
                user_id="user-456",
                role="viewer",
                joined_at=now,
                invited_by="user-123",
            ),
            None,
        )

        response = client.post(
            "/api/v1/workspaces/ws-abc/members",
            json={"user_id": "user-456", "role": "viewer"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 201


class TestAScheduledRunCannotChangeMembers:
    """A person's change needs ``write``, which a scheduled run's token lacks.

    The run acts as its owner, so the owner's role alone would let it through.
    """

    @pytest.mark.parametrize(
        ("method", "path", "body"),
        [
            (
                "POST",
                "/api/v1/workspaces/ws-abc/members",
                {"user_id": "user-456", "role": "member"},
            ),
            ("PATCH", "/api/v1/workspaces/ws-abc/members/user-456", {"role": "owner"}),
            ("DELETE", "/api/v1/workspaces/ws-abc/members/user-456", None),
        ],
        ids=["add", "change-role", "remove"],
    )
    def test_the_run_is_refused(
        self, client, mock_workspace_store, sample_workspace, method, path, body
    ):
        mock_workspace_store.get_workspace.return_value = sample_workspace
        mock_workspace_store.get_user_role.return_value = "owner"
        member = WorkspaceMember(
            user_id="user-456", role="owner", joined_at=datetime.now(UTC)
        )
        mock_workspace_store.add_member_atomic.return_value = (member, None)
        mock_workspace_store.update_member_role_atomic.return_value = (member, None)
        signer = TokenSigner()
        client.app.state.token_signer = signer
        token = signer.sign(
            subject="user-123",
            workspace_id="ws-abc",
            scopes=sorted(SCHEDULED_EXECUTION_SCOPES),
            delegate_id=SCHEDULER_DELEGATE_ID,
        )

        response = client.request(
            method, path, json=body, headers={"Authorization": f"Bearer {token}"}
        )

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "Missing required scope: write"
        mock_workspace_store.add_member_atomic.assert_not_awaited()
        mock_workspace_store.update_member_role_atomic.assert_not_awaited()
        mock_workspace_store.remove_member_atomic.assert_not_awaited()
