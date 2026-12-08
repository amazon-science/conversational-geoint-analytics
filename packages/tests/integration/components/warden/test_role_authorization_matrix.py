"""Integration tests for role-based authorization matrix.

Tests verify that the workspace role system produces correct authorization
decisions for every role x action x resource combination:
- Role-action gating (viewer can't execute, non-owner can't manage)
- Seed grant enforcement (platform-level wildcard grants per role)
- Admin promotion workflows (admin creates workspace, promotes members)
- New user auto-provisioning (IDP-known user with no Fangorn state)

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/warden/test_role_authorization_matrix.py -v
"""

import os
from collections.abc import AsyncGenerator

import httpx
import pytest
from fixtures.auth import resolve_user_id

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    # Gate on Warden so an unhealthy Warden fails clearly (require_warden)
    # instead of surfacing as confusing 503/connection-refused mid-test.
    # require_keycloak no-ops under Cognito (CI) and gates Keycloak locally.
    pytest.mark.usefixtures("require_warden", "require_keycloak"),
]

GATEWAY_URL = os.getenv("FANGORN_GATEWAY_URL", "http://localhost:3000")
WARDEN_URL = f"{GATEWAY_URL}/warden"


# =============================================================================
# Helpers
# =============================================================================


async def _check_authorize(
    client: httpx.AsyncClient,
    token: str,
    action: str,
    resource: str,
    workspace_id: str | None = None,
) -> dict:
    """Call POST /authorize and return the response data."""
    headers: dict[str, str] = {"Authorization": f"Bearer {token}"}
    if workspace_id:
        headers["X-Fangorn-Workspace"] = workspace_id
    response = await client.post(
        f"{WARDEN_URL}/api/v1/authorize",
        json={"subject": "", "action": action, "resource": resource},
        headers=headers,
        timeout=10.0,
    )
    assert response.status_code == 200, f"Authorize call failed: {response.text}"
    return response.json()


async def _create_workspace(
    client: httpx.AsyncClient,
    name: str,
    workspace_type: str = "team",
) -> dict:
    """Create a workspace and return the workspace dict."""
    response = await client.post(
        f"{WARDEN_URL}/api/v1/workspaces",
        json={"name": name, "workspace_type": workspace_type},
    )
    assert response.status_code == 201, f"Create workspace failed: {response.text}"
    return response.json().get("workspace", response.json())


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
async def role_test_workspace(
    authenticated_client: httpx.AsyncClient,
    warden_url: str,
    unique_id: str,
    role_viewer_user_id: str,
    role_member_user_id: str,
) -> AsyncGenerator[dict, None]:
    """Create a workspace with all three roles populated.

    - Default test user is the owner
    - test-role-viewer added as viewer
    - test-role-member added as member

    Yields dict with workspace info and user IDs.
    """
    response = await authenticated_client.post(
        f"{warden_url}/api/v1/workspaces",
        json={"name": f"RoleMatrix {unique_id}"},
    )
    assert response.status_code == 201, f"Fixture setup failed: {response.text}"
    workspace = response.json().get("workspace", response.json())
    ws_id = workspace["id"]

    # Add members with specific roles
    for user_id, role in [
        (role_viewer_user_id, "viewer"),
        (role_member_user_id, "member"),
    ]:
        resp = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{ws_id}/members",
            json={"user_id": user_id, "role": role},
        )
        assert resp.status_code in [201, 409], f"Add {role} failed: {resp.text}"

    yield {
        "workspace": workspace,
        "workspace_id": ws_id,
        "viewer_id": role_viewer_user_id,
        "member_id": role_member_user_id,
    }

    # Cleanup
    await authenticated_client.delete(f"{warden_url}/api/v1/workspaces/{ws_id}")


# =============================================================================
# Role-Action Matrix
# =============================================================================


class TestRoleActionMatrix:
    """Validate role-action gating for all workspace roles.

    The role-action layer (authorize.py:497-509) checks ROLE_PERMISSIONS
    before any resource-level permission check runs. These tests verify
    the role boundaries are enforced end-to-end.
    """

    @pytest.mark.parametrize("action", ["read", "write", "execute"])
    async def test_owner_allowed_for_standard_actions(
        self,
        http_client: httpx.AsyncClient,
        auth_token: str,
        role_test_workspace: dict,
        action: str,
    ) -> None:
        """Owner can perform read, write, and execute actions."""
        result = await _check_authorize(
            http_client,
            auth_token,
            action=action,
            resource="workspace",
            workspace_id=role_test_workspace["workspace_id"],
        )
        assert result["authorized"] is True

    async def test_owner_manage_allowed(
        self,
        http_client: httpx.AsyncClient,
        auth_token: str,
        role_test_workspace: dict,
    ) -> None:
        """Owner can perform manage action."""
        result = await _check_authorize(
            http_client,
            auth_token,
            action="manage",
            resource="workspace",
            workspace_id=role_test_workspace["workspace_id"],
        )
        assert result["authorized"] is True

    @pytest.mark.parametrize("action", ["read", "write", "execute"])
    async def test_member_allowed_for_standard_actions(
        self,
        http_client: httpx.AsyncClient,
        role_member_token: str,
        role_test_workspace: dict,
        action: str,
    ) -> None:
        """Member can perform read, write, and execute actions."""
        result = await _check_authorize(
            http_client,
            role_member_token,
            action=action,
            resource="workspace",
            workspace_id=role_test_workspace["workspace_id"],
        )
        assert result["authorized"] is True

    async def test_viewer_read_allowed(
        self,
        http_client: httpx.AsyncClient,
        role_viewer_token: str,
        role_test_workspace: dict,
    ) -> None:
        """Viewer can read."""
        result = await _check_authorize(
            http_client,
            role_viewer_token,
            action="read",
            resource="workspace",
            workspace_id=role_test_workspace["workspace_id"],
        )
        assert result["authorized"] is True

    @pytest.mark.failure_mode
    @pytest.mark.parametrize("action", ["write", "execute", "manage"])
    async def test_viewer_denied_for_non_read_actions(
        self,
        http_client: httpx.AsyncClient,
        role_viewer_token: str,
        role_test_workspace: dict,
        action: str,
    ) -> None:
        """Viewer denied for write, execute, and manage actions."""
        result = await _check_authorize(
            http_client,
            role_viewer_token,
            action=action,
            resource="workspace",
            workspace_id=role_test_workspace["workspace_id"],
        )
        assert result["authorized"] is False

    @pytest.mark.failure_mode
    async def test_member_manage_denied(
        self,
        http_client: httpx.AsyncClient,
        role_member_token: str,
        role_test_workspace: dict,
    ) -> None:
        """Member denied for manage action."""
        result = await _check_authorize(
            http_client,
            role_member_token,
            action="manage",
            resource="workspace",
            workspace_id=role_test_workspace["workspace_id"],
        )
        assert result["authorized"] is False


# =============================================================================
# Seed Grant Matrix
# =============================================================================


class TestSeedGrantMatrix:
    """Validate seed grants produce correct authorization for role x resource.

    Platform-level seed grants (workspace_id=NULL, resource_id='*') give:
    - owner/member: tool:read+execute, dataset:read+write
    - viewer: tool:read, dataset:read

    Viewer denial for execute/write is enforced by the role-action layer
    BEFORE resource permission checks run. Seed grants serve as
    defense-in-depth — the role ceiling is the primary enforcement.
    """

    @pytest.mark.parametrize(
        "token_fixture,action,resource",
        [
            # Owner: all tool/dataset actions
            ("auth_token", "execute", "tool:any-tool"),
            ("auth_token", "read", "tool:any-tool"),
            ("auth_token", "write", "dataset:any-dataset"),
            ("auth_token", "read", "dataset:any-dataset"),
            # Member: same as owner for tool/dataset
            ("role_member_token", "execute", "tool:any-tool"),
            ("role_member_token", "read", "tool:any-tool"),
            ("role_member_token", "write", "dataset:any-dataset"),
            ("role_member_token", "read", "dataset:any-dataset"),
            # Viewer: read-only (allowed by both role-action and seed grants)
            ("role_viewer_token", "read", "tool:any-tool"),
            ("role_viewer_token", "read", "dataset:any-dataset"),
        ],
    )
    async def test_seed_grant_allows(
        self,
        http_client: httpx.AsyncClient,
        role_test_workspace: dict,
        auth_token: str,
        role_member_token: str,
        role_viewer_token: str,
        token_fixture: str,
        action: str,
        resource: str,
    ) -> None:
        """Role x action x resource combinations that should be allowed."""
        token_map = {
            "auth_token": auth_token,
            "role_member_token": role_member_token,
            "role_viewer_token": role_viewer_token,
        }
        result = await _check_authorize(
            http_client,
            token_map[token_fixture],
            action=action,
            resource=resource,
            workspace_id=role_test_workspace["workspace_id"],
        )
        assert result["authorized"] is True, (
            f"Expected allowed for {token_fixture} {action} {resource}, got: {result}"
        )

    @pytest.mark.failure_mode
    @pytest.mark.parametrize(
        "action,resource",
        [
            ("execute", "tool:any-tool"),
            ("write", "dataset:any-dataset"),
        ],
    )
    async def test_seed_grant_viewer_denied_for_non_read(
        self,
        http_client: httpx.AsyncClient,
        role_viewer_token: str,
        role_test_workspace: dict,
        action: str,
        resource: str,
    ) -> None:
        """Viewer denied for execute/write on tools/datasets.

        The role-action layer blocks viewer before seed grants are checked.
        """
        result = await _check_authorize(
            http_client,
            role_viewer_token,
            action=action,
            resource=resource,
            workspace_id=role_test_workspace["workspace_id"],
        )
        assert result["authorized"] is False


# =============================================================================
# Admin Promotion
# =============================================================================


class TestAdminPromotion:
    """Test admin user creating workspaces and promoting members.

    The admin/admin Keycloak user has realm roles [admin, analyst].
    ROLE_PERMISSIONS gives admin wildcard {"*"}, which passes
    require_workspace_manager (action_allowed("admin", "manage") = True).
    """

    async def test_admin_creates_team_workspace(
        self,
        admin_client: httpx.AsyncClient,
        warden_url: str,
        unique_id: str,
    ) -> None:
        """Admin can create a team workspace."""
        ws = await _create_workspace(admin_client, f"Admin Team {unique_id}")
        try:
            assert ws["id"].startswith("ws-")
        finally:
            await admin_client.delete(f"{warden_url}/api/v1/workspaces/{ws['id']}")

    async def test_admin_promotes_member_to_owner(
        self,
        admin_client: httpx.AsyncClient,
        warden_url: str,
        unique_id: str,
        role_member_user_id: str,
    ) -> None:
        """Admin creates workspace, adds member, promotes to owner."""
        ws = await _create_workspace(admin_client, f"Promotion {unique_id}")
        ws_id = ws["id"]
        try:
            # Add as member
            resp = await admin_client.post(
                f"{warden_url}/api/v1/workspaces/{ws_id}/members",
                json={"user_id": role_member_user_id, "role": "member"},
            )
            assert resp.status_code == 201

            # Promote to owner via PATCH
            resp = await admin_client.patch(
                f"{warden_url}/api/v1/workspaces/{ws_id}/members/{role_member_user_id}",
                json={"role": "owner"},
            )
            assert resp.status_code == 200
            assert resp.json()["role"] == "owner"
        finally:
            await admin_client.delete(f"{warden_url}/api/v1/workspaces/{ws_id}")

    async def test_promoted_owner_can_manage(
        self,
        admin_client: httpx.AsyncClient,
        role_member_client: httpx.AsyncClient,
        http_client: httpx.AsyncClient,
        role_member_token: str,
        warden_url: str,
        unique_id: str,
        role_member_user_id: str,
    ) -> None:
        """User promoted to owner gains manage permission."""
        ws = await _create_workspace(admin_client, f"ManageTest {unique_id}")
        ws_id = ws["id"]
        try:
            # Add as member, then promote to owner
            await admin_client.post(
                f"{warden_url}/api/v1/workspaces/{ws_id}/members",
                json={"user_id": role_member_user_id, "role": "member"},
            )
            await admin_client.patch(
                f"{warden_url}/api/v1/workspaces/{ws_id}/members/{role_member_user_id}",
                json={"role": "owner"},
            )

            # Promoted user can now perform manage action
            result = await _check_authorize(
                http_client,
                role_member_token,
                action="manage",
                resource="workspace",
                workspace_id=ws_id,
            )
            assert result["authorized"] is True
        finally:
            await admin_client.delete(f"{warden_url}/api/v1/workspaces/{ws_id}")

    async def test_admin_full_promotion_chain(
        self,
        admin_client: httpx.AsyncClient,
        warden_url: str,
        unique_id: str,
        role_viewer_user_id: str,
    ) -> None:
        """Admin promotes user through viewer -> member -> owner."""
        ws = await _create_workspace(admin_client, f"ChainPromo {unique_id}")
        ws_id = ws["id"]
        try:
            # Start as viewer
            resp = await admin_client.post(
                f"{warden_url}/api/v1/workspaces/{ws_id}/members",
                json={"user_id": role_viewer_user_id, "role": "viewer"},
            )
            assert resp.status_code == 201

            # Promote through each role
            for target_role in ["member", "owner"]:
                resp = await admin_client.patch(
                    f"{warden_url}/api/v1/workspaces/{ws_id}/members/{role_viewer_user_id}",
                    json={"role": target_role},
                )
                assert resp.status_code == 200
                assert resp.json()["role"] == target_role
        finally:
            await admin_client.delete(f"{warden_url}/api/v1/workspaces/{ws_id}")

    @pytest.mark.failure_mode
    async def test_member_cannot_promote(
        self,
        admin_client: httpx.AsyncClient,
        role_member_client: httpx.AsyncClient,
        warden_url: str,
        unique_id: str,
        role_member_user_id: str,
        role_viewer_user_id: str,
    ) -> None:
        """Member (non-manager) cannot promote members."""
        ws = await _create_workspace(admin_client, f"NoPromo {unique_id}")
        ws_id = ws["id"]
        try:
            # Add member and viewer
            await admin_client.post(
                f"{warden_url}/api/v1/workspaces/{ws_id}/members",
                json={"user_id": role_member_user_id, "role": "member"},
            )
            await admin_client.post(
                f"{warden_url}/api/v1/workspaces/{ws_id}/members",
                json={"user_id": role_viewer_user_id, "role": "viewer"},
            )

            # Member tries to promote viewer -> 403
            resp = await role_member_client.patch(
                f"{warden_url}/api/v1/workspaces/{ws_id}/members/{role_viewer_user_id}",
                json={"role": "member"},
            )
            assert resp.status_code == 403
        finally:
            await admin_client.delete(f"{warden_url}/api/v1/workspaces/{ws_id}")


# =============================================================================
# New User Auto-Provisioning
# =============================================================================


class TestNewUserProvisioning:
    """An IdP user unknown to Fangorn gets a workspace only by asking for one.

    The test-new-user account exists in Keycloak (IDP knows them, they can
    get a valid JWT) but Fangorn/Warden has never seen them. ``/authorize``
    never picks or provisions a workspace; ``POST /workspaces/personal`` does.
    """

    async def test_authorize_without_a_workspace_is_refused(
        self,
        http_client: httpx.AsyncClient,
        new_user_token: str,
    ) -> None:
        """No declared workspace is refused, never resolved to a guessed one."""
        result = await _check_authorize(
            http_client,
            new_user_token,
            action="read",
            resource="workspace",
        )
        assert result["authorized"] is False
        assert result["error_code"] == "WORKSPACE_REQUIRED"

    async def test_personal_workspace_is_provisioned_once_and_owned(
        self,
        http_client: httpx.AsyncClient,
        new_user_token: str,
        warden_url: str,
    ) -> None:
        """Repeated calls return the same personal workspace, owned by the caller,
        in which the caller can execute."""
        headers = {"Authorization": f"Bearer {new_user_token}"}
        first = await http_client.post(
            f"{warden_url}/api/v1/workspaces/personal", headers=headers
        )
        second = await http_client.post(
            f"{warden_url}/api/v1/workspaces/personal", headers=headers
        )
        assert first.status_code in (200, 201), first.text
        assert second.status_code == 200, second.text
        workspace = first.json()["workspace"]
        assert second.json()["workspace"]["id"] == workspace["id"]
        assert workspace["workspace_type"] == "personal"

        result = await _check_authorize(
            http_client,
            new_user_token,
            action="execute",
            resource="workspace",
            workspace_id=workspace["id"],
        )
        assert result["authorized"] is True
        assert result["principal"]["principal_id"] == workspace["owner_id"]

    async def test_auto_provisioned_user_added_to_team_as_member(
        self,
        admin_client: httpx.AsyncClient,
        http_client: httpx.AsyncClient,
        new_user_token: str,
        warden_url: str,
        unique_id: str,
    ) -> None:
        """Admin adds the new user to a team workspace as member.

        Full lifecycle: IDP user -> personal workspace -> admin invites
        to team -> gets member role in that workspace.
        """
        user_id = await resolve_user_id(http_client, new_user_token)

        # Admin creates team workspace and adds the user as member
        ws = await _create_workspace(admin_client, f"NewUserTeam {unique_id}")
        ws_id = ws["id"]
        try:
            resp = await admin_client.post(
                f"{warden_url}/api/v1/workspaces/{ws_id}/members",
                json={"user_id": user_id, "role": "member"},
            )
            assert resp.status_code == 201
            assert resp.json()["role"] == "member"

            # Verify the user can execute in the team workspace (member can execute)
            result = await _check_authorize(
                http_client,
                new_user_token,
                action="execute",
                resource="workspace",
                workspace_id=ws_id,
            )
            assert result["authorized"] is True

            # Verify the user is denied manage in the team workspace
            result = await _check_authorize(
                http_client,
                new_user_token,
                action="manage",
                resource="workspace",
                workspace_id=ws_id,
            )
            assert result["authorized"] is False
        finally:
            await admin_client.delete(f"{warden_url}/api/v1/workspaces/{ws_id}")
