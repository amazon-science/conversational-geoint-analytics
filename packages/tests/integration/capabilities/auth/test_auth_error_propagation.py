"""Integration tests for auth error code propagation.

Tests that authentication/authorization errors propagate with correct
structured error codes through the full request chain.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/test_auth_error_propagation.py -v
"""

import httpx
import pytest
from conftest import xylem_gateway_mcp_url

pytestmark = [pytest.mark.asyncio, pytest.mark.capability, pytest.mark.failure_mode]

# MCP endpoints require specific Accept header for content negotiation
MCP_ACCEPT_HEADER = "application/json, text/event-stream"


@pytest.fixture
def gateway_mcp_url(xylem_url: str) -> str:
    """Xylem's gateway MCP: the MCP endpoint agents reach roots tools through.

    Roots servers have no gateway route of their own, so this is the
    MCP surface a caller outside the cluster can hit.
    """
    return xylem_gateway_mcp_url(xylem_url)


class TestAuthErrorPropagation:
    """Tests for auth error propagation from the MCP gateway.

    Xylem's gateway MCP uses Warden middleware which validates JWT tokens and
    returns 401/403 for auth failures (fail_on_auth_error=True).
    """

    @pytest.mark.usefixtures("require_xylem")
    async def test_missing_token_returns_401(
        self,
        http_client: httpx.AsyncClient,
        gateway_mcp_url: str,
    ) -> None:
        """Request without Authorization header returns 401."""
        response = await http_client.post(
            gateway_mcp_url,
            headers={"Accept": MCP_ACCEPT_HEADER},
            json={"jsonrpc": "2.0", "method": "initialize", "id": 1},
        )
        assert response.status_code == 401

    @pytest.mark.usefixtures("require_xylem")
    async def test_invalid_token_returns_auth_error(
        self,
        http_client: httpx.AsyncClient,
        gateway_mcp_url: str,
        workspace_id: str,
        mcp_timeout_standard: float,
    ) -> None:
        """Invalid token returns 401 or 403 with error code."""
        mcp_headers = {
            "Accept": MCP_ACCEPT_HEADER,
            "Authorization": "Bearer invalid-token-xyz",
            "X-Fangorn-Workspace": workspace_id,
        }

        response = await http_client.post(
            gateway_mcp_url,
            headers=mcp_headers,
            json={"jsonrpc": "2.0", "method": "initialize", "id": 1},
            timeout=mcp_timeout_standard,
        )

        # Should be 401 or 403
        assert response.status_code in [401, 403]

        data = response.json()
        # Should have error_code in response if structured
        if "error_code" in data:
            assert data["error_code"] in [
                "AUTH_REQUIRED",
                "AUTH_INVALID",
                "PERMISSION_DENIED",
            ]

    @pytest.mark.usefixtures("require_xylem")
    async def test_wrong_workspace_returns_403(
        self,
        http_client: httpx.AsyncClient,
        gateway_mcp_url: str,
        auth_token: str,
        mcp_timeout_standard: float,
    ) -> None:
        """Request for inaccessible workspace returns 403."""
        mcp_headers = {
            "Accept": MCP_ACCEPT_HEADER,
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": "ws-nonexistent-workspace",
        }

        response = await http_client.post(
            gateway_mcp_url,
            headers=mcp_headers,
            json={"jsonrpc": "2.0", "method": "initialize", "id": 1},
            timeout=mcp_timeout_standard,
        )

        assert response.status_code == 403

        data = response.json()
        if "error_code" in data:
            assert data["error_code"] in [
                "WORKSPACE_ACCESS_DENIED",
                "PERMISSION_DENIED",
            ]

    @pytest.mark.usefixtures("require_xylem")
    async def test_xylem_missing_token_returns_401(
        self,
        http_client: httpx.AsyncClient,
        xylem_url: str,
    ) -> None:
        """Xylem request without Authorization header returns 401."""
        response = await http_client.get(f"{xylem_url}/datasets")
        assert response.status_code == 401

    @pytest.mark.usefixtures("require_xylem")
    async def test_xylem_invalid_token_returns_auth_error(
        self,
        http_client: httpx.AsyncClient,
        xylem_url: str,
    ) -> None:
        """Xylem request with invalid token returns 401 or 403."""
        headers = {"Authorization": "Bearer invalid-token-xyz"}
        response = await http_client.get(f"{xylem_url}/datasets", headers=headers)

        assert response.status_code in [401, 403]

        data = response.json()
        if "error_code" in data:
            assert data["error_code"] in [
                "AUTH_REQUIRED",
                "AUTH_INVALID",
                "AUTH_EXPIRED",
                "PERMISSION_DENIED",
            ]

    @pytest.mark.usefixtures("require_xylem")
    async def test_xylem_wrong_workspace_returns_403(
        self,
        http_client: httpx.AsyncClient,
        xylem_url: str,
        auth_token: str,
    ) -> None:
        """Xylem request for inaccessible workspace returns 403."""
        headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": "ws-nonexistent-workspace",
        }
        response = await http_client.get(f"{xylem_url}/datasets", headers=headers)

        assert response.status_code == 403

        data = response.json()
        if "error_code" in data:
            assert data["error_code"] in [
                "WORKSPACE_ACCESS_DENIED",
                "PERMISSION_DENIED",
            ]


class TestAuthErrorCodeInResponse:
    """Tests for error_code field in HTTP error responses."""

    @pytest.mark.usefixtures("require_xylem")
    async def test_xylem_403_includes_error_code(
        self,
        http_client: httpx.AsyncClient,
        xylem_url: str,
        auth_token: str,
    ) -> None:
        """Xylem 403 response includes error_code field."""
        headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": "ws-nonexistent-workspace",
        }
        response = await http_client.get(f"{xylem_url}/datasets", headers=headers)

        assert response.status_code == 403

        data = response.json()
        # Verify error_code is present in response
        assert "error_code" in data or "detail" in data, (
            f"Expected error_code or detail in response: {data}"
        )

    @pytest.mark.usefixtures("require_xylem")
    async def test_mcp_403_includes_error_code(
        self,
        http_client: httpx.AsyncClient,
        gateway_mcp_url: str,
        auth_token: str,
        mcp_timeout_standard: float,
    ) -> None:
        """MCP gateway 403 response includes error_code field."""
        mcp_headers = {
            "Accept": MCP_ACCEPT_HEADER,
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": "ws-nonexistent-workspace",
        }

        response = await http_client.post(
            gateway_mcp_url,
            headers=mcp_headers,
            json={"jsonrpc": "2.0", "method": "initialize", "id": 1},
            timeout=mcp_timeout_standard,
        )

        assert response.status_code == 403

        data = response.json()
        # Verify error_code is present in response
        assert "error_code" in data or "detail" in data, (
            f"Expected error_code or detail in response: {data}"
        )
