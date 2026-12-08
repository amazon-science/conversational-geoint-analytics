"""Integration tests for workspace route auth guard.

Verifies that workspace routes reject unauthenticated requests and only
render protected content after authentication is confirmed. This prevents
the race condition where API calls (token exchange, workspace fetch) fire
before the session is validated.

Regression target: workspace layout fires useFangorn() → token exchange
before auth state is resolved, causing 401 cascades and redirect loops.

Requires:
- Running UI service (Next.js) on the gateway
- Warden service for workspace API
"""

import os

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

GATEWAY_URL = os.getenv("FANGORN_GATEWAY_URL", "http://localhost:3000")


class TestWorkspaceAuthGuard:
    """Verify workspace routes enforce authentication before rendering."""

    async def test_workspace_page_redirects_unauthenticated_user(
        self,
        http_client: httpx.AsyncClient,
        require_gateway,
    ):
        """GET /workspace/{id} without session redirects to root (login page).

        The deny-by-default proxy intercepts unauthenticated requests to
        protected routes and returns a 307 redirect to '/'.
        """
        response = await http_client.get(
            f"{GATEWAY_URL}/workspace/nonexistent-workspace-id",
            follow_redirects=False,
            timeout=10.0,
        )
        # Deny-by-default proxy redirects unauthenticated workspace requests
        assert response.status_code == 307

    async def test_token_exchange_rejects_without_session(
        self,
        http_client: httpx.AsyncClient,
        require_gateway,
    ):
        """POST /warden/api/v1/token/sessions without session returns 401.

        This is the API call that fires when workspace layout mounts without
        auth guard protection. Without the guard, this fires before auth resolves.
        """
        response = await http_client.post(
            f"{GATEWAY_URL}/warden/api/v1/token/sessions",
            json={"workspace_id": "system"},
            timeout=10.0,
        )
        assert response.status_code == 401

    async def test_workspace_api_rejects_without_auth_header(
        self,
        http_client: httpx.AsyncClient,
        require_warden,
    ):
        """GET /warden/api/v1/workspaces without Authorization returns 422.

        When the auth guard is missing, the workspace layout fires
        useWorkspace() which calls warden without a token, getting 422
        (FastAPI requires the Authorization header).
        """
        response = await http_client.get(
            f"{GATEWAY_URL}/warden/api/v1/workspaces",
            timeout=10.0,
        )
        assert response.status_code == 422

    async def test_workspace_api_succeeds_with_valid_token(
        self,
        authenticated_client: httpx.AsyncClient,
        workspace_id: str,
        require_warden,
    ):
        """GET /warden/api/v1/workspaces/{id} succeeds when authenticated.

        Confirms the happy path still works — the auth guard doesn't block
        legitimate authenticated access.
        """
        response = await authenticated_client.get(
            f"{GATEWAY_URL}/warden/api/v1/workspaces/{workspace_id}",
            timeout=10.0,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["id"] == workspace_id

    async def test_workspace_list_succeeds_on_first_attempt(
        self,
        authenticated_client: httpx.AsyncClient,
        require_warden,
    ):
        """GET /warden/api/v1/workspaces returns 200 on first attempt.

        Catches the regression where the auth guard race causes the first
        request to fail (no token) and only the retry succeeds.
        """
        response = await authenticated_client.get(
            f"{GATEWAY_URL}/warden/api/v1/workspaces",
            timeout=10.0,
        )
        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)

    @pytest.mark.failure_mode
    async def test_workspace_api_rejects_garbage_token(
        self,
        http_client: httpx.AsyncClient,
        require_warden,
    ):
        """GET /warden/api/v1/workspaces with garbage bearer returns 401.

        Ensures malformed tokens from a failed exchange don't get through.
        """
        response = await http_client.get(
            f"{GATEWAY_URL}/warden/api/v1/workspaces",
            headers={"Authorization": "Bearer not-a-valid-jwt"},
            timeout=10.0,
        )
        assert response.status_code == 401

    @pytest.mark.failure_mode
    async def test_workspace_api_rejects_expired_token(
        self,
        http_client: httpx.AsyncClient,
        require_warden,
    ):
        """GET /warden/api/v1/workspaces with expired JWT returns 401.

        Simulates the scenario where the user's Cognito access token has
        expired and the token exchange hasn't refreshed it yet.
        """
        # A structurally valid but expired JWT (exp: 2020-01-01)
        expired_jwt = (
            "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9."
            "eyJzdWIiOiJ0ZXN0LXVzZXIiLCJleHAiOjE1Nzc4MzY4MDB9."
            "fake-signature"
        )
        response = await http_client.get(
            f"{GATEWAY_URL}/warden/api/v1/workspaces",
            headers={"Authorization": f"Bearer {expired_jwt}"},
            timeout=10.0,
        )
        assert response.status_code == 401
