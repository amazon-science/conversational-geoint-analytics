"""Integration tests for Warden Admin API.

Tests workspace and member management against real PostgreSQL and Keycloak.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/warden/test_admin_api.py -v
"""

from collections.abc import AsyncGenerator

import httpx
import pytest
from fixtures.auth import list_workspaces

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    # Gate on Warden so an unhealthy Warden fails clearly (require_warden)
    # instead of surfacing as confusing 503/connection-refused mid-test.
    # require_keycloak no-ops under Cognito (CI) and gates Keycloak locally.
    pytest.mark.usefixtures("require_warden", "require_keycloak"),
]


@pytest.fixture
async def test_workspace(
    authenticated_client: httpx.AsyncClient,
    warden_url: str,
    unique_id: str,
) -> AsyncGenerator[dict, None]:
    """Create a workspace for testing. Cleans up after test."""
    response = await authenticated_client.post(
        f"{warden_url}/api/v1/workspaces",
        json={"name": f"Test Workspace {unique_id}"},
    )
    assert response.status_code == 201, f"Fixture setup failed: {response.text}"

    # CreateWorkspaceResponse wraps workspace in "workspace" key
    data = response.json()
    workspace = data.get("workspace", data)
    yield workspace

    # Cleanup - soft delete the workspace
    await authenticated_client.delete(
        f"{warden_url}/api/v1/workspaces/{workspace['id']}"
    )


class TestWorkspaceLifecycle:
    """Tests for workspace CRUD operations against real PostgreSQL."""

    async def test_create_workspace_returns_201(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        unique_id: str,
    ) -> None:
        """Creating a workspace returns 201 with workspace data."""
        response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces",
            json={"name": f"Integration Test Workspace {unique_id}"},
        )

        assert response.status_code == 201
        data = response.json()
        # CreateWorkspaceResponse wraps workspace in "workspace" key
        workspace = data["workspace"]
        assert "id" in workspace
        assert workspace["name"] == f"Integration Test Workspace {unique_id}"
        assert workspace["workspace_type"] == "team"

        # Cleanup
        await authenticated_client.delete(
            f"{warden_url}/api/v1/workspaces/{workspace['id']}"
        )

    async def test_list_workspaces_includes_created_workspace(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
    ) -> None:
        """The new workspace is in the owner's ``GET /workspaces`` listing."""
        listed = await list_workspaces(authenticated_client, warden_url)
        assert test_workspace["id"] in listed, "new workspace missing from the listing"
        assert listed[test_workspace["id"]]["name"] == test_workspace["name"]
        assert listed[test_workspace["id"]]["role"] == "owner"

    async def test_get_workspace_returns_details(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
    ) -> None:
        """Getting a workspace returns full details."""
        response = await authenticated_client.get(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}"
        )

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == test_workspace["id"]
        assert data["name"] == test_workspace["name"]

    async def test_update_workspace_changes_name(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
    ) -> None:
        """Updating a workspace changes its properties."""
        new_name = f"{test_workspace['name']} - Updated"
        response = await authenticated_client.patch(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}",
            json={"name": new_name},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["name"] == new_name

    async def test_delete_workspace_soft_deletes(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        unique_id: str,
    ) -> None:
        """Deleting a workspace soft-deletes it."""
        # Create a workspace to delete
        create_response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces",
            json={"name": f"To Delete {unique_id}"},
        )
        assert create_response.status_code == 201
        # CreateWorkspaceResponse wraps workspace in "workspace" key
        workspace_id = create_response.json()["workspace"]["id"]

        # Delete it
        delete_response = await authenticated_client.delete(
            f"{warden_url}/api/v1/workspaces/{workspace_id}"
        )
        assert delete_response.status_code == 204

        # Verify it's no longer accessible
        get_response = await authenticated_client.get(
            f"{warden_url}/api/v1/workspaces/{workspace_id}"
        )
        assert get_response.status_code == 404


class TestWorkspaceFailureModes:
    """Failure mode tests for workspace operations."""

    @pytest.mark.failure_mode
    async def test_list_workspaces_without_auth_returns_401(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Listing workspaces with no token is refused by the token check.

        An empty Authorization header gets past FastAPI's required-header
        validation (a missing one is a 422 before any auth code runs), so this
        reaches the bearer check itself.
        """
        response = await http_client.get(
            f"{warden_url}/api/v1/workspaces", headers={"Authorization": ""}
        )
        assert response.status_code == 401, response.text
        assert response.json()["detail"] == "Authentication required"

    @pytest.mark.failure_mode
    async def test_create_workspace_without_auth_returns_401(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Creating a workspace with no token is refused by the token check.

        An empty Authorization header gets past FastAPI's required-header
        validation (a missing one is a 422 before any auth code runs), so this
        reaches the bearer check itself.
        """
        response = await http_client.post(
            f"{warden_url}/api/v1/workspaces",
            json={"name": "Unauthorized Workspace"},
            headers={"Authorization": ""},
        )
        assert response.status_code == 401, response.text
        assert response.json()["detail"] == "Authentication required"

    @pytest.mark.failure_mode
    async def test_get_nonexistent_workspace_returns_404(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Getting a non-existent workspace returns 404."""
        response = await authenticated_client.get(
            f"{warden_url}/api/v1/workspaces/ws-does-not-exist"
        )
        assert response.status_code == 404, (
            f"Expected 404 for missing workspace, got {response.status_code}"
        )

    @pytest.mark.failure_mode
    async def test_update_nonexistent_workspace_returns_404(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Updating a non-existent workspace returns 404."""
        response = await authenticated_client.patch(
            f"{warden_url}/api/v1/workspaces/ws-does-not-exist",
            json={"name": "New Name"},
        )
        assert response.status_code == 404, (
            f"Expected 404 for missing workspace, got {response.status_code}"
        )

    @pytest.mark.failure_mode
    async def test_delete_nonexistent_workspace_returns_404(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Deleting a non-existent workspace returns 404."""
        response = await authenticated_client.delete(
            f"{warden_url}/api/v1/workspaces/ws-does-not-exist"
        )
        assert response.status_code == 404, (
            f"Expected 404 for missing workspace, got {response.status_code}"
        )


class TestMemberManagement:
    """Tests for member management operations."""

    async def test_list_members_includes_owner(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
    ) -> None:
        """Listing members includes the workspace owner."""
        response = await authenticated_client.get(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members"
        )

        assert response.status_code == 200
        data = response.json()
        # PaginatedResponse uses "items" key
        assert "items" in data
        assert len(data["items"]) >= 1

        # Owner should be in the list
        roles = [m["role"] for m in data["items"]]
        assert "owner" in roles

    async def test_add_member_succeeds(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
    ) -> None:
        """Adding a member to a workspace succeeds."""
        # Use a test user ID that exists in Keycloak
        test_user_id = "test-member-user"

        response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members",
            json={"user_id": test_user_id, "role": "viewer"},
        )

        # Should succeed or conflict if already exists
        assert response.status_code in [201, 409]

        if response.status_code == 201:
            data = response.json()
            assert data["user_id"] == test_user_id
            assert data["role"] == "viewer"

    async def test_update_member_role_succeeds(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
    ) -> None:
        """Updating a member's role succeeds."""
        # First add a member
        test_user_id = "test-role-update-user"
        add_response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members",
            json={"user_id": test_user_id, "role": "viewer"},
        )

        # Add is setup on an enabled, reachable Warden — a failure here is a real
        # backend bug, not a reason to skip the role-update assertion below.
        assert add_response.status_code in [201, 409], (
            f"Setup add-member failed (status {add_response.status_code}): "
            f"{add_response.text}"
        )

        # Update their role
        response = await authenticated_client.patch(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members/{test_user_id}",
            json={"role": "member"},
        )

        assert response.status_code == 200
        # Prove the role actually changed, not merely that the call returned 200.
        assert response.json()["role"] == "member"

    async def test_remove_member_succeeds(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
    ) -> None:
        """Removing a member from a workspace succeeds."""
        # First add a member to remove
        test_user_id = "test-remove-user"
        add_response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members",
            json={"user_id": test_user_id, "role": "viewer"},
        )

        # Add is setup on an enabled, reachable Warden — a failure is a real bug.
        assert add_response.status_code in [201, 409], (
            f"Setup add-member failed (status {add_response.status_code}): "
            f"{add_response.text}"
        )

        # Remove them
        response = await authenticated_client.delete(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members/{test_user_id}"
        )

        assert response.status_code == 204
        # Prove removal actually took effect: the member is gone from the list.
        members = await authenticated_client.get(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members"
        )
        assert members.status_code == 200
        member_ids = {m["user_id"] for m in members.json()["items"]}
        assert test_user_id not in member_ids


class TestMemberManagementFailureModes:
    """Failure mode tests for member management."""

    @pytest.mark.failure_mode
    async def test_self_removal_returns_400(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
        auth_token: str,
    ) -> None:
        """Owner cannot remove themselves from workspace."""
        # Get the current user's ID from the workspace members
        members_response = await authenticated_client.get(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members"
        )
        assert members_response.status_code == 200

        # PaginatedResponse uses "items" key
        owner = next(
            (m for m in members_response.json()["items"] if m["role"] == "owner"),
            None,
        )
        assert owner is not None, "Could not find owner in members list"

        # Try to remove self
        response = await authenticated_client.delete(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members/{owner['user_id']}"
        )

        assert response.status_code == 400

    @pytest.mark.failure_mode
    async def test_last_owner_demotion_returns_400(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
    ) -> None:
        """Cannot demote the last owner of a workspace."""
        # Get the owner
        members_response = await authenticated_client.get(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members"
        )
        assert members_response.status_code == 200

        # PaginatedResponse uses "items" key
        owner = next(
            (m for m in members_response.json()["items"] if m["role"] == "owner"),
            None,
        )
        assert owner is not None, "Could not find owner in members list"

        # Try to demote the last owner
        response = await authenticated_client.patch(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members/{owner['user_id']}",
            json={"role": "viewer"},
        )

        assert response.status_code == 400

    @pytest.mark.failure_mode
    async def test_list_members_without_auth_returns_401(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
    ) -> None:
        """Listing members with no token is refused by the token check.

        An empty Authorization header gets past FastAPI's required-header
        validation (a missing one is a 422 before any auth code runs), so this
        reaches the bearer check itself.
        """
        response = await http_client.get(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members",
            headers={"Authorization": ""},
        )
        assert response.status_code == 401, response.text
        assert response.json()["detail"] == "Authentication required"

    @pytest.mark.failure_mode
    async def test_add_member_with_owner_role_returns_422(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
    ) -> None:
        """Cannot add member with owner role via API."""
        response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members",
            json={"user_id": "test-user", "role": "owner"},
        )
        assert response.status_code == 422

    @pytest.mark.failure_mode
    async def test_add_duplicate_member_returns_409(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
        unique_id: str,
    ) -> None:
        """Adding same member twice returns 409."""
        test_user_id = f"test-duplicate-{unique_id}"

        # Add member first time
        first_response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members",
            json={"user_id": test_user_id, "role": "viewer"},
        )
        assert first_response.status_code == 201

        # Try to add same member again
        second_response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members",
            json={"user_id": test_user_id, "role": "member"},
        )
        assert second_response.status_code == 409

    @pytest.mark.failure_mode
    async def test_remove_nonexistent_member_returns_404(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
    ) -> None:
        """Removing non-existent member returns 404."""
        response = await authenticated_client.delete(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members/nonexistent-user"
        )
        assert response.status_code == 404

    @pytest.mark.failure_mode
    async def test_update_nonexistent_member_returns_404(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
    ) -> None:
        """Updating non-existent member returns 404."""
        response = await authenticated_client.patch(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members/nonexistent-user",
            json={"role": "member"},
        )
        assert response.status_code == 404

    @pytest.mark.failure_mode
    async def test_update_member_to_owner_succeeds(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
        unique_id: str,
    ) -> None:
        """Owner can promote a member to owner via PATCH."""
        test_user_id = f"test-promote-{unique_id}"

        # Add member first
        add_response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members",
            json={"user_id": test_user_id, "role": "viewer"},
        )
        assert add_response.status_code == 201

        # Promote to owner
        response = await authenticated_client.patch(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members/{test_user_id}",
            json={"role": "owner"},
        )
        assert response.status_code == 200
        assert response.json()["role"] == "owner"


class TestAuthorizeWorkspaceValidation:
    """Tests for /authorize workspace validation."""

    async def test_authorize_with_valid_workspace_succeeds(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
        auth_token: str,
    ) -> None:
        """Authorize succeeds when user has access to requested workspace."""
        response = await authenticated_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
            headers={
                "Authorization": f"Bearer {auth_token}",
                "X-Fangorn-Workspace": test_workspace["id"],
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data.get("authorized") is True
        assert "principal" in data
        assert data["principal"]["workspace_id"] == test_workspace["id"]

    @pytest.mark.failure_mode
    async def test_authorize_with_invalid_workspace_returns_unauthorized(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        auth_token: str,
    ) -> None:
        """Authorize fails when user lacks access to requested workspace."""
        response = await authenticated_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
            headers={
                "Authorization": f"Bearer {auth_token}",
                "X-Fangorn-Workspace": "ws-nonexistent-workspace",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data.get("authorized") is False
        assert "reason" in data

    @pytest.mark.failure_mode
    async def test_authorize_without_workspace_returns_workspace_required(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        auth_token: str,
    ) -> None:
        """An identity token with no declared workspace is denied.

        Uses the bare client: ``authenticated_client`` injects
        ``X-Fangorn-Workspace`` on every request.
        """
        response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
            headers={"Authorization": f"Bearer {auth_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data.get("authorized") is False
        assert data.get("error_code") == "WORKSPACE_REQUIRED"

    @pytest.mark.failure_mode
    async def test_authorize_without_token_returns_unauthorized(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Authorize without token returns authorized=false."""
        response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data.get("authorized") is False
        assert "Authentication required" in data.get("reason", "")

    @pytest.mark.failure_mode
    async def test_authorize_with_invalid_token_returns_unauthorized(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Authorize with invalid token returns authorized=false."""
        response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
            headers={"Authorization": "Bearer invalid-token-here"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data.get("authorized") is False
        assert data.get("reason") == "Access denied"
