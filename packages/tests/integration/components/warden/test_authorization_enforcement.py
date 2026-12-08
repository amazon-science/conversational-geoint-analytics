"""Integration tests for Warden authorization enforcement.

Tests verify that role-action gating, scope ceiling, management route
protection, and execution token hardening work against real services.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/warden/test_authorization_enforcement.py -v
"""

import os
from collections.abc import AsyncGenerator

import httpx
import pytest
from fixtures.auth import resolve_user_id
from fixtures.auth import seed_member_session as _seeded_member_session
from fixtures.auth_provider import AuthProvider

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

GATEWAY_URL = os.getenv("FANGORN_GATEWAY_URL", "http://localhost:3000")
KEYCLOAK_URL = os.getenv("KEYCLOAK_URL", "http://localhost:8080")
KEYCLOAK_TOKEN_URL = f"{KEYCLOAK_URL}/realms/fangorn/protocol/openid-connect/token"
WARDEN_URL = f"{GATEWAY_URL}/warden"

CLIENT_ID = "fangorn-api"
CLIENT_SECRET = "fangorn-api-secret"


async def _get_client_credentials_token(client: httpx.AsyncClient) -> str:
    """Get identity JWT via client_credentials grant."""
    response = await client.post(
        KEYCLOAK_TOKEN_URL,
        data={
            "grant_type": "client_credentials",
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
        },
        timeout=10.0,
    )
    response.raise_for_status()
    return response.json()["access_token"]


@pytest.fixture
async def owner_workspace(
    authenticated_client: httpx.AsyncClient,
    warden_url: str,
    unique_id: str,
) -> AsyncGenerator[dict, None]:
    """Create a workspace owned by the default test user (analyst). Cleans up."""
    response = await authenticated_client.post(
        f"{warden_url}/api/v1/workspaces",
        json={"name": f"Enforcement Test {unique_id}"},
    )
    assert response.status_code == 201, f"Fixture setup failed: {response.text}"
    workspace = response.json().get("workspace", response.json())
    yield workspace
    await authenticated_client.delete(
        f"{warden_url}/api/v1/workspaces/{workspace['id']}"
    )


@pytest.fixture
async def viewer_token(auth_provider: AuthProvider) -> str:
    """Get auth token for test-user-ws1."""
    return await auth_provider.get_token("test-user-ws1")


@pytest.fixture
async def viewer_user_id(
    http_client: httpx.AsyncClient,
    viewer_token: str,
) -> str:
    """Resolve the Keycloak UUID for the viewer user."""
    return await resolve_user_id(http_client, viewer_token)


@pytest.fixture
async def viewer_in_workspace(
    authenticated_client: httpx.AsyncClient,
    warden_url: str,
    owner_workspace: dict,
    viewer_user_id: str,
) -> str:
    """Add viewer user to owner_workspace. Returns Keycloak user ID (UUID)."""
    response = await authenticated_client.post(
        f"{warden_url}/api/v1/workspaces/{owner_workspace['id']}/members",
        json={"user_id": viewer_user_id, "role": "viewer"},
    )
    assert response.status_code in [201, 409], f"Adding viewer failed: {response.text}"
    return viewer_user_id


@pytest.fixture
async def member_token(auth_provider: AuthProvider) -> str:
    """Get auth token for test-user-ws2 (used as member)."""
    return await auth_provider.get_token("test-user-ws2")


@pytest.fixture
async def member_user_id(
    http_client: httpx.AsyncClient,
    member_token: str,
) -> str:
    """Resolve the Keycloak UUID for the member user."""
    return await resolve_user_id(http_client, member_token)


@pytest.fixture
async def member_in_workspace(
    authenticated_client: httpx.AsyncClient,
    warden_url: str,
    owner_workspace: dict,
    member_user_id: str,
) -> str:
    """Add member user to owner_workspace. Returns Keycloak user ID (UUID)."""
    response = await authenticated_client.post(
        f"{warden_url}/api/v1/workspaces/{owner_workspace['id']}/members",
        json={"user_id": member_user_id, "role": "member"},
    )
    assert response.status_code in [201, 409], f"Adding member failed: {response.text}"
    return member_user_id


@pytest.fixture
async def viewer_client(viewer_token: str) -> AsyncGenerator[httpx.AsyncClient, None]:
    """Authenticated HTTP client for the viewer user."""
    async with httpx.AsyncClient(
        timeout=30.0,
        headers={
            "Authorization": f"Bearer {viewer_token}",
            "Content-Type": "application/json",
        },
    ) as client:
        yield client


# =============================================================================
# Role-Action Gating
# =============================================================================


class TestRoleActionGating:
    """Verify /authorize enforces role-action permissions against real services.

    Member role is used to test action gating at a non-owner level.
    """

    async def test_owner_can_read(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        auth_token: str,
    ) -> None:
        """Owner role is authorized for read action."""
        response = await authenticated_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "data"},
            headers={
                "Authorization": f"Bearer {auth_token}",
                "X-Fangorn-Workspace": owner_workspace["id"],
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is True

    async def test_owner_can_manage(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        auth_token: str,
    ) -> None:
        """Owner role is authorized for manage action."""
        response = await authenticated_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "manage", "resource": "workspace"},
            headers={
                "Authorization": f"Bearer {auth_token}",
                "X-Fangorn-Workspace": owner_workspace["id"],
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is True

    async def test_member_can_read(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        member_in_workspace: str,
        member_token: str,
    ) -> None:
        """Member role is authorized for read action."""
        response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "data"},
            headers={
                "Authorization": f"Bearer {member_token}",
                "X-Fangorn-Workspace": owner_workspace["id"],
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is True

    async def test_member_can_write(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        member_in_workspace: str,
        member_token: str,
    ) -> None:
        """Member role is authorized for write action."""
        response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "write", "resource": "data"},
            headers={
                "Authorization": f"Bearer {member_token}",
                "X-Fangorn-Workspace": owner_workspace["id"],
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is True

    async def test_member_can_execute(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        member_in_workspace: str,
        member_token: str,
    ) -> None:
        """Member role is authorized for execute action."""
        response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "execute", "resource": "agent"},
            headers={
                "Authorization": f"Bearer {member_token}",
                "X-Fangorn-Workspace": owner_workspace["id"],
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is True


class TestRoleActionGatingFailureModes:
    """Failure mode tests for role-action enforcement.

    Member can set X-Fangorn-Workspace but cannot manage.
    Viewer can target a workspace but is denied non-read actions.
    """

    @pytest.mark.failure_mode
    async def test_member_cannot_manage(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        member_in_workspace: str,
        member_token: str,
    ) -> None:
        """Member role is denied manage action."""
        response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "manage", "resource": "workspace"},
            headers={
                "Authorization": f"Bearer {member_token}",
                "X-Fangorn-Workspace": owner_workspace["id"],
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False

    async def test_viewer_can_read_in_workspace(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        viewer_in_workspace: str,
        viewer_token: str,
    ) -> None:
        """Viewer can target a workspace via X-Fangorn-Workspace and read."""
        response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "data"},
            headers={
                "Authorization": f"Bearer {viewer_token}",
                "X-Fangorn-Workspace": owner_workspace["id"],
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is True

    @pytest.mark.failure_mode
    async def test_viewer_denied_write_in_workspace(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        viewer_in_workspace: str,
        viewer_token: str,
    ) -> None:
        """Viewer denied for write action even when targeting their workspace."""
        response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "write", "resource": "data"},
            headers={
                "Authorization": f"Bearer {viewer_token}",
                "X-Fangorn-Workspace": owner_workspace["id"],
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False

    @pytest.mark.failure_mode
    async def test_unknown_action_denied(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        auth_token: str,
    ) -> None:
        """Unknown actions are denied even for owner role."""
        response = await authenticated_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "destroy", "resource": "data"},
            headers={
                "Authorization": f"Bearer {auth_token}",
                "X-Fangorn-Workspace": owner_workspace["id"],
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False

    @pytest.mark.failure_mode
    async def test_empty_action_skips_check(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        auth_token: str,
    ) -> None:
        """Empty action string skips role-action check (backward compat)."""
        response = await authenticated_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "", "resource": "workspace"},
            headers={
                "Authorization": f"Bearer {auth_token}",
                "X-Fangorn-Workspace": owner_workspace["id"],
            },
        )
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is True


# =============================================================================
# Scope Ceiling on Token Exchange
# =============================================================================


class TestScopeCeiling:
    """Verify token exchange enforces scope ceiling for non-system workspaces."""

    @pytest.mark.requires_keycloak
    async def test_system_workspace_allows_any_scope(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        require_keycloak,
        require_warden,
    ) -> None:
        """System workspace is exempt from scope ceiling."""
        identity_token = await _get_client_credentials_token(http_client)
        response = await http_client.post(
            f"{warden_url}/api/v1/token/exchange",
            json={
                "scope": ["service", "read", "write", "execute", "manage"],
                "workspace_id": "system",
            },
            headers={"Authorization": f"Bearer {identity_token}"},
            timeout=10.0,
        )
        assert response.status_code == 200


class TestScopeCeilingFailureModes:
    """Failure mode tests for scope ceiling enforcement."""

    @pytest.mark.failure_mode
    async def test_non_member_cannot_exchange(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        auth_provider: AuthProvider,
    ) -> None:
        """Non-member is denied token exchange for a workspace."""
        # test-user-ws2 is not a member of owner_workspace
        ws2_token = await auth_provider.get_token("test-user-ws2")
        response = await http_client.post(
            f"{warden_url}/api/v1/token/exchange",
            json={
                "scope": ["read"],
                "workspace_id": owner_workspace["id"],
            },
            headers={"Authorization": f"Bearer {ws2_token}"},
            timeout=10.0,
        )
        assert response.status_code == 403


# =============================================================================
# Management Route Protection
# =============================================================================


class TestManagementRouteProtection:
    """Verify workspace management routes require manage permission."""

    @pytest.mark.failure_mode
    async def test_viewer_cannot_add_member(
        self,
        viewer_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        viewer_in_workspace: str,
    ) -> None:
        """Viewer cannot add members to workspace."""
        response = await viewer_client.post(
            f"{warden_url}/api/v1/workspaces/{owner_workspace['id']}/members",
            json={"user_id": "test-intruder", "role": "viewer"},
        )
        assert response.status_code == 403

    @pytest.mark.failure_mode
    async def test_viewer_cannot_remove_member(
        self,
        viewer_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        viewer_in_workspace: str,
    ) -> None:
        """Viewer cannot remove members from workspace."""
        response = await viewer_client.delete(
            f"{warden_url}/api/v1/workspaces/{owner_workspace['id']}/members/{viewer_in_workspace}"
        )
        assert response.status_code == 403

    @pytest.mark.failure_mode
    async def test_viewer_cannot_update_workspace(
        self,
        viewer_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        viewer_in_workspace: str,
    ) -> None:
        """Viewer cannot update workspace properties."""
        response = await viewer_client.patch(
            f"{warden_url}/api/v1/workspaces/{owner_workspace['id']}",
            json={"name": "Hijacked Workspace"},
        )
        assert response.status_code == 403

    @pytest.mark.failure_mode
    async def test_viewer_cannot_delete_workspace(
        self,
        viewer_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        viewer_in_workspace: str,
    ) -> None:
        """Viewer cannot delete workspace."""
        response = await viewer_client.delete(
            f"{warden_url}/api/v1/workspaces/{owner_workspace['id']}"
        )
        assert response.status_code == 403

    async def test_owner_can_manage_members(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        unique_id: str,
    ) -> None:
        """Owner can add and remove members."""
        test_user = f"mgmt-test-{unique_id}"

        # Add member
        add_response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{owner_workspace['id']}/members",
            json={"user_id": test_user, "role": "viewer"},
        )
        assert add_response.status_code == 201

        # Remove member
        remove_response = await authenticated_client.delete(
            f"{warden_url}/api/v1/workspaces/{owner_workspace['id']}/members/{test_user}"
        )
        assert remove_response.status_code == 204


# =============================================================================
# Execution Token Hardening
# =============================================================================


class TestExecutionTokenHardening:
    """Verify execution token TTL cap and audience claim."""

    @pytest.mark.requires_keycloak
    async def test_ttl_capped_at_4_hours(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        require_keycloak,
        require_warden,
    ) -> None:
        """Token exchange TTL never exceeds 14400 seconds (4 hours)."""
        identity_token = await _get_client_credentials_token(http_client)
        response = await http_client.post(
            f"{warden_url}/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": f"Bearer {identity_token}"},
            timeout=10.0,
        )
        assert response.status_code == 200
        data = response.json()
        assert data["expires_in"] <= 14400

    @pytest.mark.requires_keycloak
    async def test_execution_token_accepted_by_authorize(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        require_keycloak,
        require_warden,
    ) -> None:
        """Execution token with aud=fangorn-platform passes /authorize."""
        identity_token = await _get_client_credentials_token(http_client)
        exchange_response = await http_client.post(
            f"{warden_url}/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": f"Bearer {identity_token}"},
            timeout=10.0,
        )
        assert exchange_response.status_code == 200
        execution_token = exchange_response.json()["access_token"]

        authz_response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "data"},
            headers={"Authorization": f"Bearer {execution_token}"},
            timeout=10.0,
        )
        assert authz_response.status_code == 200
        data = authz_response.json()
        assert data["authorized"] is True
        assert data["principal"]["principal_type"] == "execution"


# =============================================================================
# Execution Token Membership Re-validation
# =============================================================================


class TestExecutionTokenRevalidation:
    """Verify execution tokens re-check workspace membership at authorize time."""

    async def test_revoked_member_denied_at_authorize(
        self,
        authenticated_client: httpx.AsyncClient,
        http_client: httpx.AsyncClient,
        warden_url: str,
        owner_workspace: dict,
        auth_token: str,
    ) -> None:
        """Member removed after token exchange is denied at authorize time.

        Uses the session flow (cookie -> execution token) since interactive
        users can no longer call /token/exchange directly. The execution token
        re-checks workspace membership on every /authorize, so removing the
        member must flip the decision to denied even on a still-valid token.
        """
        # Step 1: Seed a member and exchange their session for an execution token.
        cookies, member_id = await _seeded_member_session(
            http_client, auth_token, owner_workspace["id"], role="member"
        )
        exchange_response = await http_client.post(
            f"{warden_url}/api/v1/token/sessions",
            json={"scope": ["read"], "workspace_id": owner_workspace["id"]},
            cookies=cookies,
            timeout=10.0,
        )
        assert exchange_response.status_code == 200, (
            f"Session exchange failed: {exchange_response.text}"
        )
        execution_token = exchange_response.json()["access_token"]

        # Step 2: Verify execution token works while member
        authz_response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "data"},
            headers={"Authorization": f"Bearer {execution_token}"},
            timeout=10.0,
        )
        assert authz_response.status_code == 200
        assert authz_response.json()["authorized"] is True

        # Step 3: Owner removes the member from the workspace
        remove_response = await authenticated_client.delete(
            f"{warden_url}/api/v1/workspaces/{owner_workspace['id']}/members/{member_id}"
        )
        assert remove_response.status_code == 204

        # Step 4: Execution token should now be denied (membership re-validated)
        authz_response2 = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "data"},
            headers={"Authorization": f"Bearer {execution_token}"},
            timeout=10.0,
        )
        assert authz_response2.status_code == 200
        assert authz_response2.json()["authorized"] is False

    @pytest.mark.requires_keycloak
    async def test_system_workspace_exempt_from_revalidation(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        require_keycloak,
        require_warden,
    ) -> None:
        """System workspace execution tokens are not re-validated."""
        identity_token = await _get_client_credentials_token(http_client)
        exchange_response = await http_client.post(
            f"{warden_url}/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": f"Bearer {identity_token}"},
            timeout=10.0,
        )
        assert exchange_response.status_code == 200
        execution_token = exchange_response.json()["access_token"]

        authz_response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "data"},
            headers={"Authorization": f"Bearer {execution_token}"},
            timeout=10.0,
        )
        assert authz_response.status_code == 200
        assert authz_response.json()["authorized"] is True
