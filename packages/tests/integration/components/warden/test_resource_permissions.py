"""Integration tests for resource-scoped permissions.

Tests verify the full permission lifecycle against real Warden and PostgreSQL:
- CRUD operations via the management API
- Permission evaluation via /authorize with resource checks
- Fail-closed enforcement (no grant = denied)
- Privilege escalation prevention
- Cross-workspace isolation
- Wildcard and role-level grants
- Revocation and re-grant
- Expiration handling

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/warden/test_resource_permissions.py -v
"""

import asyncio
import os
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta

import httpx
import pytest
from fixtures.auth import resolve_user_id, seed_member_session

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

# Seed migrations grant owners and members read+execute on every tool, so a
# tool grant of either action can't change an answer. Both roles may perform
# ``write`` and no seed grants it on tools, so for ``write`` the grant decides.
UNSEEDED_TOOL_ACTION = "write"
_EXPIRY_WINDOW_SECONDS = 4


# =============================================================================
# Helpers
# =============================================================================


async def _create_permission(
    client: httpx.AsyncClient,
    workspace_id: str,
    subject_id: str,
    action: str,
    resource_type: str,
    resource_id: str,
    subject_type: str = "user",
    expires_at: str | None = None,
    conditions: dict | None = None,
) -> dict:
    """Create a permission and return the response data."""
    body: dict = {
        "subject_id": subject_id,
        "subject_type": subject_type,
        "action": action,
        "resource_type": resource_type,
        "resource_id": resource_id,
    }
    if expires_at is not None:
        body["expires_at"] = expires_at
    if conditions is not None:
        body["conditions"] = conditions

    response = await client.post(
        f"{WARDEN_URL}/api/v1/workspaces/{workspace_id}/permissions",
        json=body,
    )
    assert response.status_code == 201, f"Create permission failed: {response.text}"
    return response.json()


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


async def _session_execution_token(
    client: httpx.AsyncClient,
    admin_auth_token: str,
    workspace_id: str,
    role: str,
    scope: list[str],
) -> tuple[str, str]:
    """Seed an interactive user, add to workspace, return (exec_token, user_id).

    Thin wrapper over the shared ``seed_member_session`` helper that adds the
    session -> execution-token exchange (POST /token/sessions). Interactive
    users can't use /token/exchange (service-principal only).
    """
    cookies, user_id = await seed_member_session(
        client, admin_auth_token, workspace_id, role
    )
    exchange = await client.post(
        f"{WARDEN_URL}/api/v1/token/sessions",
        json={"scope": scope, "workspace_id": workspace_id},
        cookies=cookies,
        timeout=10.0,
    )
    assert exchange.status_code == 200, f"Session exchange failed: {exchange.text}"
    return exchange.json()["access_token"], user_id


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
async def owner_workspace(
    authenticated_client: httpx.AsyncClient,
    warden_url: str,
    unique_id: str,
) -> AsyncGenerator[dict, None]:
    """Create a workspace owned by the default test user. Cleans up."""
    response = await authenticated_client.post(
        f"{warden_url}/api/v1/workspaces",
        json={"name": f"PermTest {unique_id}"},
    )
    assert response.status_code == 201, f"Fixture setup failed: {response.text}"
    workspace = response.json().get("workspace", response.json())
    yield workspace
    # Cleanup: delete workspace (cascades resource_permissions via FK)
    await authenticated_client.delete(
        f"{warden_url}/api/v1/workspaces/{workspace['id']}"
    )


@pytest.fixture
async def owner_user_id(
    http_client: httpx.AsyncClient,
    auth_token: str,
) -> str:
    """Resolve the Keycloak UUID for the default test user (owner)."""
    return await resolve_user_id(http_client, auth_token)


@pytest.fixture
async def viewer_in_workspace(
    authenticated_client: httpx.AsyncClient,
    warden_url: str,
    owner_workspace: dict,
    role_viewer_user_id: str,
) -> str:
    """Add test-role-viewer as viewer to owner_workspace. Returns user ID."""
    response = await authenticated_client.post(
        f"{warden_url}/api/v1/workspaces/{owner_workspace['id']}/members",
        json={"user_id": role_viewer_user_id, "role": "viewer"},
    )
    assert response.status_code in [201, 409], f"Add viewer failed: {response.text}"
    return role_viewer_user_id


@pytest.fixture
async def member_in_workspace(
    authenticated_client: httpx.AsyncClient,
    warden_url: str,
    owner_workspace: dict,
    role_member_user_id: str,
) -> str:
    """Add test-role-member as member to owner_workspace. Returns user ID."""
    response = await authenticated_client.post(
        f"{warden_url}/api/v1/workspaces/{owner_workspace['id']}/members",
        json={"user_id": role_member_user_id, "role": "member"},
    )
    assert response.status_code in [201, 409], f"Add member failed: {response.text}"
    return role_member_user_id


# =============================================================================
# Permission CRUD Lifecycle
# =============================================================================


class TestPermissionCRUD:
    """Tests for create, list, revoke permission operations."""

    async def test_create_and_get_permission(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        owner_user_id: str,
    ) -> None:
        """Owner can create a permission and it appears in the list."""
        ws_id = owner_workspace["id"]

        # Create
        data = await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=owner_user_id,
            action="execute",
            resource_type="tool",
            resource_id="esri.QueryFeatures",
        )
        perm = data["permission"]
        assert perm["id"].startswith("perm-")
        assert perm["workspace_id"] == ws_id
        assert perm["action"] == "execute"
        assert perm["resource_type"] == "tool"
        assert perm["resource_id"] == "esri.QueryFeatures"
        assert perm["revoked_at"] is None

        # Verify it appears in the list
        list_response = await authenticated_client.get(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions",
        )
        assert list_response.status_code == 200
        items = list_response.json()["items"]
        perm_ids = [p["id"] for p in items]
        assert perm["id"] in perm_ids

    async def test_create_and_revoke_permission(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        owner_user_id: str,
    ) -> None:
        """Owner can revoke a permission they created."""
        ws_id = owner_workspace["id"]

        data = await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=owner_user_id,
            action="read",
            resource_type="dataset",
            resource_id="ds-test-1",
        )
        perm_id = data["permission"]["id"]

        # Revoke
        response = await authenticated_client.delete(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions/{perm_id}",
        )
        assert response.status_code == 204

    async def test_list_filters_by_resource_type(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        owner_user_id: str,
    ) -> None:
        """List endpoint filters by resource_type query param."""
        ws_id = owner_workspace["id"]

        # Create tool and dataset permissions
        await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=owner_user_id,
            action="execute",
            resource_type="tool",
            resource_id="esri.Query",
        )
        await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=owner_user_id,
            action="read",
            resource_type="dataset",
            resource_id="ds-1",
        )

        # Filter by tool
        response = await authenticated_client.get(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions",
            params={"resource_type": "tool"},
        )
        assert response.status_code == 200
        items = response.json()["items"]
        assert all(p["resource_type"] == "tool" for p in items)
        assert len(items) >= 1

    async def test_list_filters_by_subject_id(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        owner_user_id: str,
        viewer_in_workspace: str,
    ) -> None:
        """List endpoint filters by subject_id query param."""
        ws_id = owner_workspace["id"]

        # Create permissions for both owner and viewer
        await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=owner_user_id,
            action="execute",
            resource_type="tool",
            resource_id="t1",
        )
        await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=viewer_in_workspace,
            action="read",
            resource_type="tool",
            resource_id="t2",
        )

        # Filter by viewer's subject_id
        response = await authenticated_client.get(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions",
            params={"subject_id": viewer_in_workspace},
        )
        assert response.status_code == 200
        items = response.json()["items"]
        assert all(p["subject_id"] == viewer_in_workspace for p in items)

    @pytest.mark.failure_mode
    async def test_revoke_already_revoked(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        owner_user_id: str,
    ) -> None:
        """Revoking an already-revoked permission returns 400."""
        ws_id = owner_workspace["id"]

        data = await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=owner_user_id,
            action="read",
            resource_type="tool",
            resource_id="t-revoke-test",
        )
        perm_id = data["permission"]["id"]

        # Revoke first time
        response = await authenticated_client.delete(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions/{perm_id}",
        )
        assert response.status_code == 204

        # Revoke second time
        response = await authenticated_client.delete(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions/{perm_id}",
        )
        assert response.status_code == 400

    @pytest.mark.failure_mode
    async def test_revoke_nonexistent_permission(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
    ) -> None:
        """Revoking a nonexistent permission returns 404."""
        ws_id = owner_workspace["id"]
        response = await authenticated_client.delete(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions/perm-doesnotexist",
        )
        assert response.status_code == 404


# =============================================================================
# Fail-Closed Enforcement
# =============================================================================


class TestFailClosedEnforcement:
    """No grant = denied. Zero trust — no fail-open fallback."""

    async def test_authorize_denies_viewer_execute(
        self,
        http_client: httpx.AsyncClient,
        role_viewer_token: str,
        owner_workspace: dict,
        viewer_in_workspace: str,
    ) -> None:
        """Viewer is denied execute action regardless of resource grants.

        The role-action layer denies viewer for execute before resource
        permission checks run. This is fail-closed at the role level.
        """
        ws_id = owner_workspace["id"]
        result = await _check_authorize(
            http_client,
            role_viewer_token,
            action="execute",
            resource="tool:some-tool-never-permissioned",
            workspace_id=ws_id,
        )
        assert result["authorized"] is False

    async def test_check_endpoint_denies_with_no_permissions_defined(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        owner_user_id: str,
    ) -> None:
        """Check endpoint returns denied when no matching grant exists."""
        ws_id = owner_workspace["id"]
        response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions/check",
            json={
                "subject_id": owner_user_id,
                "action": "execute",
                "resource_type": "unpermissioned_type",
                "resource_id": "anything",
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["allowed"] is False
        assert "No matching permission" in data["reason"]


# =============================================================================
# Permission Enforcement via /authorize
# =============================================================================


class TestPermissionEnforcement:
    """Test that resource permissions are enforced during authorization.

    Every grant test first proves the subject is DENIED, then grants, then
    proves it is allowed, using ``UNSEEDED_TOOL_ACTION`` on tools.
    """

    async def test_granted_user_authorized(
        self,
        authenticated_client: httpx.AsyncClient,
        http_client: httpx.AsyncClient,
        auth_token: str,
        owner_workspace: dict,
        owner_user_id: str,
    ) -> None:
        """An owner denied on a tool is authorized once granted that tool."""
        ws_id = owner_workspace["id"]
        resource = "tool:esri.QueryFeatures"

        before = await _check_authorize(
            http_client, auth_token, UNSEEDED_TOOL_ACTION, resource, ws_id
        )
        assert before["authorized"] is False, before

        await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=owner_user_id,
            action=UNSEEDED_TOOL_ACTION,
            resource_type="tool",
            resource_id="esri.QueryFeatures",
        )

        after = await _check_authorize(
            http_client, auth_token, UNSEEDED_TOOL_ACTION, resource, ws_id
        )
        assert after["authorized"] is True, after

    @pytest.mark.failure_mode
    async def test_viewer_denied_for_tool_execute_even_with_grants(
        self,
        authenticated_client: httpx.AsyncClient,
        http_client: httpx.AsyncClient,
        owner_workspace: dict,
        owner_user_id: str,
        viewer_in_workspace: str,
        role_viewer_token: str,
    ) -> None:
        """Viewer denied for execute even when explicit grants exist for the tool.

        The role-action layer denies viewer for execute before resource
        permissions are checked. Even if someone grants the viewer execute
        on a specific tool, the role ceiling blocks it.
        """
        ws_id = owner_workspace["id"]

        # Create execute grant for the viewer user on a specific tool
        await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=viewer_in_workspace,
            action="execute",
            resource_type="tool",
            resource_id="widget-123",
        )

        # Viewer is still denied — role-action layer blocks execute
        result = await _check_authorize(
            http_client,
            role_viewer_token,
            action="execute",
            resource="tool:widget-123",
            workspace_id=ws_id,
        )
        assert result["authorized"] is False

    async def test_wildcard_resource_id_grants_all(
        self,
        authenticated_client: httpx.AsyncClient,
        http_client: httpx.AsyncClient,
        owner_workspace: dict,
        member_in_workspace: str,
        role_member_token: str,
    ) -> None:
        """Wildcard resource_id='*' grants access to any tool."""
        ws_id = owner_workspace["id"]
        tools = ["tool:some.random.ToolName", "tool:another.Tool"]

        for resource in tools:
            before = await _check_authorize(
                http_client, role_member_token, UNSEEDED_TOOL_ACTION, resource, ws_id
            )
            assert before["authorized"] is False, (resource, before)

        await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=member_in_workspace,
            action=UNSEEDED_TOOL_ACTION,
            resource_type="tool",
            resource_id="*",
        )

        for resource in tools:
            after = await _check_authorize(
                http_client, role_member_token, UNSEEDED_TOOL_ACTION, resource, ws_id
            )
            assert after["authorized"] is True, (resource, after)

    async def test_multiple_action_grants_on_same_resource(
        self,
        authenticated_client: httpx.AsyncClient,
        http_client: httpx.AsyncClient,
        owner_workspace: dict,
        member_in_workspace: str,
        role_member_token: str,
    ) -> None:
        """Each action grant on one resource takes effect independently.

        Uses custom_widget (no seed grants for any action) so both actions
        start denied. Granting one leaves the other denied.
        """
        ws_id = owner_workspace["id"]
        resource = "custom_widget:multi-action"

        for action in ("execute", "read"):
            before = await _check_authorize(
                http_client, role_member_token, action, resource, ws_id
            )
            assert before["authorized"] is False, (action, before)

        await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=member_in_workspace,
            action="execute",
            resource_type="custom_widget",
            resource_id="multi-action",
        )
        execute = await _check_authorize(
            http_client, role_member_token, "execute", resource, ws_id
        )
        assert execute["authorized"] is True, execute
        read = await _check_authorize(
            http_client, role_member_token, "read", resource, ws_id
        )
        assert read["authorized"] is False, read

        await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=member_in_workspace,
            action="read",
            resource_type="custom_widget",
            resource_id="multi-action",
        )
        read = await _check_authorize(
            http_client, role_member_token, "read", resource, ws_id
        )
        assert read["authorized"] is True, read

    @pytest.mark.failure_mode
    async def test_wildcard_action_grant_blocked_for_non_admin(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        member_in_workspace: str,
    ) -> None:
        """Owner cannot grant action='*' — only admin role has wildcard action."""
        ws_id = owner_workspace["id"]
        response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions",
            json={
                "subject_id": member_in_workspace,
                "subject_type": "user",
                "action": "*",
                "resource_type": "tool",
                "resource_id": "esri.Query",
            },
        )
        assert response.status_code == 403

    async def test_role_level_grant(
        self,
        authenticated_client: httpx.AsyncClient,
        http_client: httpx.AsyncClient,
        auth_token: str,
        owner_workspace: dict,
        member_in_workspace: str,
        role_member_token: str,
    ) -> None:
        """Role-level grant (subject_type=role) applies only to that role."""
        ws_id = owner_workspace["id"]
        resource = "tool:esri.QueryFeatures"

        before = await _check_authorize(
            http_client, role_member_token, UNSEEDED_TOOL_ACTION, resource, ws_id
        )
        assert before["authorized"] is False, before

        await _create_permission(
            authenticated_client,
            ws_id,
            subject_id="member",
            action=UNSEEDED_TOOL_ACTION,
            resource_type="tool",
            resource_id="*",
            subject_type="role",
        )

        member = await _check_authorize(
            http_client, role_member_token, UNSEEDED_TOOL_ACTION, resource, ws_id
        )
        assert member["authorized"] is True, member
        # The owner holds a different role, so the member-role grant is not theirs.
        owner = await _check_authorize(
            http_client, auth_token, UNSEEDED_TOOL_ACTION, resource, ws_id
        )
        assert owner["authorized"] is False, owner


class TestResourceGrantRequired:
    """A role that may perform an action still needs a grant for the resource."""

    @pytest.mark.failure_mode
    @pytest.mark.parametrize("subject", ["owner", "member"])
    async def test_no_grant_for_resource_is_refused(
        self,
        http_client: httpx.AsyncClient,
        auth_token: str,
        role_member_token: str,
        owner_workspace: dict,
        member_in_workspace: str,
        subject: str,
    ) -> None:
        """The role ceiling passes, but no grant covers the resource: denied.

        The un-scoped request proves the role allows the action, so the denial
        on the scoped request can only come from the resource check.
        """
        ws_id = owner_workspace["id"]
        token = auth_token if subject == "owner" else role_member_token

        role_only = await _check_authorize(
            http_client, token, UNSEEDED_TOOL_ACTION, "workspace", ws_id
        )
        assert role_only["authorized"] is True, role_only

        for resource in ("tool:never-granted", "custom_widget:never-granted"):
            result = await _check_authorize(
                http_client, token, UNSEEDED_TOOL_ACTION, resource, ws_id
            )
            assert result["authorized"] is False, (resource, result)
            assert result["error_code"] == "PERMISSION_DENIED", result


class TestPermissionExpiry:
    """A grant stops granting access once its expires_at passes."""

    @pytest.mark.failure_mode
    async def test_expired_grant_stops_granting(
        self,
        authenticated_client: httpx.AsyncClient,
        http_client: httpx.AsyncClient,
        owner_workspace: dict,
        member_in_workspace: str,
        role_member_token: str,
    ) -> None:
        """Allowed before expires_at, denied after, with nothing revoked."""
        ws_id = owner_workspace["id"]
        resource = "tool:expiring-tool"

        # Anchor expiry to the database clock (expiry is compared with NOW()),
        # read from a throwaway grant, so runner clock skew can't flake this.
        probe = await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=member_in_workspace,
            action="read",
            resource_type="custom_widget",
            resource_id="clock-probe",
        )
        db_now = datetime.fromisoformat(probe["permission"]["created_at"])
        expires_at = db_now + timedelta(seconds=_EXPIRY_WINDOW_SECONDS)

        created = await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=member_in_workspace,
            action=UNSEEDED_TOOL_ACTION,
            resource_type="tool",
            resource_id="expiring-tool",
            expires_at=expires_at.isoformat(),
        )
        assert created["permission"]["expires_at"] is not None

        live = await _check_authorize(
            http_client, role_member_token, UNSEEDED_TOOL_ACTION, resource, ws_id
        )
        assert live["authorized"] is True, live

        await asyncio.sleep(_EXPIRY_WINDOW_SECONDS + 1)
        expired = await _check_authorize(
            http_client, role_member_token, UNSEEDED_TOOL_ACTION, resource, ws_id
        )
        assert expired["authorized"] is False, expired

        listed = await authenticated_client.get(
            f"{WARDEN_URL}/api/v1/workspaces/{ws_id}/permissions",
            params={"resource_type": "tool"},
        )
        assert listed.status_code == 200, listed.text
        (row,) = [
            p for p in listed.json()["items"] if p["id"] == created["permission"]["id"]
        ]
        assert row["revoked_at"] is None


# =============================================================================
# Revocation and Re-grant
# =============================================================================


class TestRevocationAndRegrant:
    """Test that revoking a permission denies access, and re-granting restores it."""

    async def test_revoke_then_deny(
        self,
        authenticated_client: httpx.AsyncClient,
        http_client: httpx.AsyncClient,
        owner_workspace: dict,
        member_in_workspace: str,
        role_member_token: str,
    ) -> None:
        """After revocation, user is denied access.

        Uses custom_widget resource type (no seed grants) because members
        have platform-level wildcard grants for tool/dataset. A custom type
        isolates the revocation test — revoking the grant leaves no fallback.
        """
        ws_id = owner_workspace["id"]

        # Grant on a custom resource type with no seed grants
        data = await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=member_in_workspace,
            action="execute",
            resource_type="custom_widget",
            resource_id="revoke-test-widget",
        )
        perm_id = data["permission"]["id"]

        # Verify access works
        result = await _check_authorize(
            http_client,
            role_member_token,
            action="execute",
            resource="custom_widget:revoke-test-widget",
            workspace_id=ws_id,
        )
        assert result["authorized"] is True

        # Revoke
        revoke_response = await authenticated_client.delete(
            f"{WARDEN_URL}/api/v1/workspaces/{ws_id}/permissions/{perm_id}",
        )
        assert revoke_response.status_code == 204

        # Now denied — fail-closed, revoked grant means no access
        result = await _check_authorize(
            http_client,
            role_member_token,
            action="execute",
            resource="custom_widget:revoke-test-widget",
            workspace_id=ws_id,
        )
        assert result["authorized"] is False

    async def test_revoke_then_regrant(
        self,
        authenticated_client: httpx.AsyncClient,
        http_client: httpx.AsyncClient,
        owner_workspace: dict,
        member_in_workspace: str,
        role_member_token: str,
    ) -> None:
        """Access follows the grant: allowed, revoked → denied, re-granted → allowed."""
        ws_id = owner_workspace["id"]
        resource = "tool:regrant-test-tool"

        async def authorized() -> bool:
            result = await _check_authorize(
                http_client, role_member_token, UNSEEDED_TOOL_ACTION, resource, ws_id
            )
            return result["authorized"]

        data = await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=member_in_workspace,
            action=UNSEEDED_TOOL_ACTION,
            resource_type="tool",
            resource_id="regrant-test-tool",
        )
        assert await authorized() is True

        revoke = await authenticated_client.delete(
            f"{WARDEN_URL}/api/v1/workspaces/{ws_id}/permissions/"
            f"{data['permission']['id']}",
        )
        assert revoke.status_code == 204, revoke.text
        assert await authorized() is False

        # Re-grant (new permission, old one is soft-revoked)
        await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=member_in_workspace,
            action=UNSEEDED_TOOL_ACTION,
            resource_type="tool",
            resource_id="regrant-test-tool",
        )
        assert await authorized() is True


# =============================================================================
# Privilege Escalation Prevention
# =============================================================================


class TestPrivilegeEscalation:
    """Verify users cannot grant permissions beyond their own role."""

    @pytest.mark.failure_mode
    async def test_viewer_cannot_create_permissions(
        self,
        role_viewer_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        viewer_in_workspace: str,
    ) -> None:
        """Viewer (non-manager) cannot create permissions."""
        ws_id = owner_workspace["id"]
        response = await role_viewer_client.post(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions",
            json={
                "subject_id": viewer_in_workspace,
                "action": "execute",
                "resource_type": "tool",
                "resource_id": "esri.Query",
            },
        )
        assert response.status_code == 403

    @pytest.mark.failure_mode
    async def test_member_cannot_grant_manage(
        self,
        role_member_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        member_in_workspace: str,
    ) -> None:
        """Member (non-manager) cannot grant 'manage' permission."""
        ws_id = owner_workspace["id"]

        # Member isn't a manager, so create will return 403
        response = await role_member_client.post(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions",
            json={
                "subject_id": "someone",
                "action": "manage",
                "resource_type": "tool",
                "resource_id": "*",
            },
        )
        assert response.status_code == 403

    @pytest.mark.failure_mode
    async def test_viewer_cannot_revoke_permissions(
        self,
        authenticated_client: httpx.AsyncClient,
        role_viewer_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        owner_user_id: str,
        viewer_in_workspace: str,
    ) -> None:
        """Viewer cannot revoke permissions."""
        ws_id = owner_workspace["id"]

        # Owner creates a permission
        data = await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=owner_user_id,
            action="read",
            resource_type="tool",
            resource_id="viewer-revoke-test",
        )
        perm_id = data["permission"]["id"]

        # Viewer tries to revoke
        response = await role_viewer_client.delete(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions/{perm_id}",
        )
        assert response.status_code == 403


# =============================================================================
# Cross-Workspace Isolation
# =============================================================================


class TestCrossWorkspaceIsolation:
    """Permissions in one workspace don't leak to another."""

    async def test_permission_in_workspace_a_not_visible_in_workspace_b(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        owner_user_id: str,
        unique_id: str,
    ) -> None:
        """Permission created in workspace A is not listed in workspace B."""
        ws_a = owner_workspace["id"]

        # Create workspace B
        response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces",
            json={"name": f"PermTest-B {unique_id}"},
        )
        assert response.status_code == 201
        ws_b = response.json().get("workspace", response.json())["id"]

        try:
            # Create permission in workspace A
            await _create_permission(
                authenticated_client,
                ws_a,
                subject_id=owner_user_id,
                action="execute",
                resource_type="tool",
                resource_id="isolation-test-tool",
            )

            # List permissions in workspace B — should not contain the one from A
            list_response = await authenticated_client.get(
                f"{warden_url}/api/v1/workspaces/{ws_b}/permissions",
            )
            assert list_response.status_code == 200
            items = list_response.json()["items"]
            tool_perms = [p for p in items if p["resource_id"] == "isolation-test-tool"]
            assert len(tool_perms) == 0
        finally:
            await authenticated_client.delete(f"{warden_url}/api/v1/workspaces/{ws_b}")

    @pytest.mark.failure_mode
    async def test_cannot_revoke_permission_from_wrong_workspace(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        owner_user_id: str,
        unique_id: str,
    ) -> None:
        """Cannot revoke a permission via a different workspace's endpoint."""
        ws_a = owner_workspace["id"]

        # Create workspace B
        response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces",
            json={"name": f"PermTest-XWS {unique_id}"},
        )
        assert response.status_code == 201
        ws_b = response.json().get("workspace", response.json())["id"]

        try:
            # Create permission in workspace A
            data = await _create_permission(
                authenticated_client,
                ws_a,
                subject_id=owner_user_id,
                action="execute",
                resource_type="tool",
                resource_id="xws-test",
            )
            perm_id = data["permission"]["id"]

            # Try to revoke it from workspace B
            response = await authenticated_client.delete(
                f"{warden_url}/api/v1/workspaces/{ws_b}/permissions/{perm_id}",
            )
            assert response.status_code == 404
        finally:
            await authenticated_client.delete(f"{warden_url}/api/v1/workspaces/{ws_b}")

    @pytest.mark.failure_mode
    async def test_grant_in_workspace_a_does_not_authorize_workspace_b(
        self,
        authenticated_client: httpx.AsyncClient,
        http_client: httpx.AsyncClient,
        auth_token: str,
        owner_workspace: dict,
        owner_user_id: str,
        unique_id: str,
    ) -> None:
        """Permission grant in workspace A does not authorize in workspace B.

        Uses custom_widget resource type (no seed grants) because the owner
        has platform-level wildcard grants for tool/dataset. A custom type
        isolates the cross-workspace boundary test.
        """
        ws_a = owner_workspace["id"]

        # Create workspace B
        response = await authenticated_client.post(
            f"{WARDEN_URL}/api/v1/workspaces",
            json={"name": f"PermTest-AuthzIso {unique_id}"},
        )
        assert response.status_code == 201
        ws_b = response.json().get("workspace", response.json())["id"]

        try:
            # Create permission in workspace A for a custom resource type
            # (no seed grants) to isolate from platform-level role grants
            await _create_permission(
                authenticated_client,
                ws_a,
                subject_id=owner_user_id,
                action="execute",
                resource_type="custom_widget",
                resource_id="cross-ws-widget",
            )

            # Also create a permission in workspace B for a DIFFERENT resource,
            # to activate enforcement for this type in workspace B
            await _create_permission(
                authenticated_client,
                ws_b,
                subject_id=owner_user_id,
                action="execute",
                resource_type="custom_widget",
                resource_id="other-widget",
            )

            # Authorize in workspace B for the resource granted only in A → denied
            result = await _check_authorize(
                http_client,
                auth_token,
                action="execute",
                resource="custom_widget:cross-ws-widget",
                workspace_id=ws_b,
            )
            assert result["authorized"] is False
        finally:
            await authenticated_client.delete(f"{WARDEN_URL}/api/v1/workspaces/{ws_b}")


# =============================================================================
# Permission Check Endpoint (Dry-Run)
# =============================================================================


class TestPermissionCheck:
    """Tests for the /permissions/check dry-run endpoint."""

    async def test_check_allowed_with_grant(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        owner_user_id: str,
    ) -> None:
        """Check returns allowed=True when a matching grant exists."""
        ws_id = owner_workspace["id"]

        await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=owner_user_id,
            action="execute",
            resource_type="tool",
            resource_id="check-test-tool",
        )

        response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions/check",
            json={
                "subject_id": owner_user_id,
                "action": "execute",
                "resource_type": "tool",
                "resource_id": "check-test-tool",
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["allowed"] is True
        assert data["matched_permission_id"] is not None

    @pytest.mark.failure_mode
    async def test_check_denied_without_grant(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        owner_user_id: str,
        member_in_workspace: str,
    ) -> None:
        """Check returns allowed=False when no matching grant exists."""
        ws_id = owner_workspace["id"]

        # Create permission for owner only (to activate enforcement)
        await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=owner_user_id,
            action="execute",
            resource_type="tool",
            resource_id="check-deny-tool",
        )

        # Check for member — no grant
        response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions/check",
            json={
                "subject_id": member_in_workspace,
                "action": "execute",
                "resource_type": "tool",
                "resource_id": "check-deny-tool",
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["allowed"] is False


class TestBatchPermissionCheck:
    """POST /permissions/check/batch answers each item on its own, in order."""

    async def test_batch_returns_per_item_answers(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        member_in_workspace: str,
        viewer_in_workspace: str,
    ) -> None:
        """Granted, ungranted, seeded-by-role and other-subject items differ."""
        ws_id = owner_workspace["id"]
        granted = await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=member_in_workspace,
            action="write",
            resource_type="tool",
            resource_id="batch-granted",
        )
        checks = [
            # Granted to the member directly.
            (member_in_workspace, "write", "tool", "batch-granted"),
            # Same member and action, a tool nobody was granted.
            (member_in_workspace, "write", "tool", "batch-ungranted"),
            # Same grant, but asked for another subject.
            (viewer_in_workspace, "write", "tool", "batch-granted"),
            # No user grant; the member role's dataset seed answers.
            (member_in_workspace, "read", "dataset", "any-dataset"),
        ]
        response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions/check/batch",
            json={
                "checks": [
                    {
                        "subject_id": subject,
                        "action": action,
                        "resource_type": rtype,
                        "resource_id": rid,
                    }
                    for subject, action, rtype, rid in checks
                ],
                "subject_roles": ["member"],
            },
        )
        assert response.status_code == 200, response.text
        results = response.json()["results"]

        assert [
            (r["action"], r["resource_type"], r["resource_id"]) for r in results
        ] == [(action, rtype, rid) for _, action, rtype, rid in checks]
        assert [r["allowed"] for r in results] == [True, False, False, True]
        assert results[0]["matched_permission_id"] == granted["permission"]["id"]
        assert results[1]["matched_permission_id"] is None
        assert results[2]["matched_permission_id"] is None
        assert results[3]["matched_permission_id"] == "seed-role-member-read-dataset"


# =============================================================================
# Duplicate Grant Prevention
# =============================================================================


class TestDuplicateGrantPrevention:
    """Unique partial index prevents duplicate active grants."""

    @pytest.mark.failure_mode
    async def test_duplicate_active_grant_rejected(
        self,
        authenticated_client: httpx.AsyncClient,
        owner_workspace: dict,
        owner_user_id: str,
    ) -> None:
        """Creating the same active permission twice is rejected by the DB."""
        ws_id = owner_workspace["id"]

        # First grant succeeds
        await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=owner_user_id,
            action="execute",
            resource_type="tool",
            resource_id="dup-test-tool",
        )

        # Second identical grant should fail (unique partial index)
        response = await authenticated_client.post(
            f"{WARDEN_URL}/api/v1/workspaces/{ws_id}/permissions",
            json={
                "subject_id": owner_user_id,
                "subject_type": "user",
                "action": "execute",
                "resource_type": "tool",
                "resource_id": "dup-test-tool",
            },
        )
        assert response.status_code == 409


# =============================================================================
# Authentication Edge Cases
# =============================================================================


class TestAuthenticationEdgeCases:
    """Edge cases around authentication for permission endpoints."""

    @pytest.mark.failure_mode
    async def test_no_token_returns_401(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
    ) -> None:
        """A grant with no token is refused by the token check.

        An empty Authorization header gets past FastAPI's required-header
        validation (a missing one is a 422 before any auth code runs), so this
        reaches the bearer check itself.
        """
        ws_id = owner_workspace["id"]
        response = await http_client.post(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions",
            json={
                "subject_id": "anyone",
                "action": "read",
                "resource_type": "tool",
                "resource_id": "*",
            },
            headers={"Authorization": ""},
        )
        assert response.status_code == 401, response.text
        assert response.json()["detail"] == "Authentication required"

    @pytest.mark.failure_mode
    async def test_invalid_token_returns_401(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
    ) -> None:
        """Invalid Bearer token returns 401."""
        ws_id = owner_workspace["id"]
        response = await http_client.post(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions",
            json={
                "subject_id": "anyone",
                "action": "read",
                "resource_type": "tool",
                "resource_id": "*",
            },
            headers={"Authorization": "Bearer invalid-garbage-token"},
        )
        assert response.status_code == 401

    @pytest.mark.failure_mode
    async def test_non_member_cannot_list_permissions(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        role_member_token: str,
    ) -> None:
        """Non-member of workspace cannot list permissions."""
        ws_id = owner_workspace["id"]
        # role_member_token user is not a member of owner_workspace (unless added)
        response = await http_client.get(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions",
            headers={"Authorization": f"Bearer {role_member_token}"},
        )
        assert response.status_code == 403

    @pytest.mark.failure_mode
    async def test_non_member_cannot_check_permissions(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        role_member_token: str,
    ) -> None:
        """Non-member of workspace cannot use check endpoint."""
        ws_id = owner_workspace["id"]
        response = await http_client.post(
            f"{warden_url}/api/v1/workspaces/{ws_id}/permissions/check",
            json={
                "subject_id": "anyone",
                "action": "read",
                "resource_type": "tool",
                "resource_id": "*",
            },
            headers={"Authorization": f"Bearer {role_member_token}"},
        )
        assert response.status_code == 403


# =============================================================================
# Execution Token + Resource Permissions
# =============================================================================


class TestExecutionTokenResourcePermissions:
    """Test resource permission enforcement with execution tokens."""

    async def test_execution_token_with_grant_authorized(
        self,
        authenticated_client: httpx.AsyncClient,
        http_client: httpx.AsyncClient,
        auth_token: str,
        warden_url: str,
        owner_workspace: dict,
    ) -> None:
        """An execution token is denied on a tool until its user is granted it.

        Uses the session flow: a seeded member exchanges their session for a
        write-scoped execution token, which is refused on an ungranted tool and
        authorized once the owner grants that tool.
        """
        ws_id = owner_workspace["id"]
        resource = "tool:exec-token-tool"

        execution_token, member_id = await _session_execution_token(
            http_client,
            auth_token,
            ws_id,
            role="member",
            scope=["read", "write", "execute"],
        )

        before = await _check_authorize(
            http_client, execution_token, UNSEEDED_TOOL_ACTION, resource
        )
        assert before["authorized"] is False, before

        await _create_permission(
            authenticated_client,
            ws_id,
            subject_id=member_id,
            action=UNSEEDED_TOOL_ACTION,
            resource_type="tool",
            resource_id="exec-token-tool",
        )

        after = await _check_authorize(
            http_client, execution_token, UNSEEDED_TOOL_ACTION, resource
        )
        assert after["authorized"] is True, after

    @pytest.mark.failure_mode
    async def test_execution_token_viewer_denied_for_execute(
        self,
        authenticated_client: httpx.AsyncClient,
        http_client: httpx.AsyncClient,
        auth_token: str,
        warden_url: str,
        owner_workspace: dict,
    ) -> None:
        """Viewer's execution token denied for execute action.

        A viewer can exchange a session for a read-scoped execution token, but
        the authorize endpoint enforces the role-action ceiling: viewer cannot
        execute. Uses the session flow (interactive users can't /token/exchange).
        """
        ws_id = owner_workspace["id"]

        # Seed a viewer and mint a read-scoped execution token via the session.
        execution_token, _ = await _session_execution_token(
            http_client,
            auth_token,
            ws_id,
            role="viewer",
            scope=["read"],
        )

        # Authorize with execution token — viewer role blocks execute.
        result = await _check_authorize(
            http_client,
            execution_token,
            action="execute",
            resource="tool:exec-token-denied-tool",
        )
        assert result["authorized"] is False
