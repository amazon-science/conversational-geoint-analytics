"""Integration tests for token exchange: Keycloak client_credentials -> Warden execution token.

Tests the full flow:
1. Acquire identity JWT via Keycloak client_credentials grant
2. Exchange identity JWT for Warden execution token
3. Use execution token to authorize downstream requests
"""

import os

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.requires_keycloak]

GATEWAY_URL = os.getenv("FANGORN_GATEWAY_URL", "http://localhost:3000")
KEYCLOAK_URL = os.getenv("KEYCLOAK_URL", "http://localhost:8080")

KEYCLOAK_TOKEN_URL = f"{KEYCLOAK_URL}/realms/fangorn/protocol/openid-connect/token"
WARDEN_URL = f"{GATEWAY_URL}/warden"

# Same client credentials used in auth.py fixtures
CLIENT_ID = "fangorn-api"
CLIENT_SECRET = "fangorn-api-secret"


async def _get_client_credentials_token(client: httpx.AsyncClient) -> str:
    """Get an identity JWT via client_credentials grant."""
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


@pytest.mark.component
class TestTokenExchange:
    """Token exchange integration tests."""

    async def test_client_credentials_to_execution_token(
        self,
        http_client: httpx.AsyncClient,
        require_keycloak,
        require_warden,
    ):
        """Full flow: Keycloak client_credentials -> Warden execution token."""
        # Step 1: Get identity JWT from Keycloak
        identity_token = await _get_client_credentials_token(http_client)
        assert identity_token

        # Step 2: Exchange for execution token at Warden
        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/exchange",
            json={
                "scope": ["service", "mlflow:read"],
                "workspace_id": "system",
            },
            headers={"Authorization": f"Bearer {identity_token}"},
            timeout=10.0,
        )
        assert response.status_code == 200

        data = response.json()
        assert data["token_type"] == "Bearer"
        assert data["expires_in"] > 0
        assert "service" in data["scope"]
        assert data["access_token"]

    async def test_execution_token_authorizes_downstream(
        self,
        http_client: httpx.AsyncClient,
        require_keycloak,
        require_warden,
    ):
        """Execution token is accepted by /authorize endpoint."""
        # Get identity JWT and exchange for execution token
        identity_token = await _get_client_credentials_token(http_client)
        exchange_response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/exchange",
            json={
                "scope": ["service", "mlflow:read", "mlflow:write"],
                "workspace_id": "system",
            },
            headers={"Authorization": f"Bearer {identity_token}"},
            timeout=10.0,
        )
        assert exchange_response.status_code == 200
        execution_token = exchange_response.json()["access_token"]

        # Use execution token to call /authorize
        authz_response = await http_client.post(
            f"{WARDEN_URL}/api/v1/authorize",
            json={
                "subject": "service:test",
                "action": "read",
                "resource": "mlflow",
            },
            headers={"Authorization": f"Bearer {execution_token}"},
            timeout=10.0,
        )
        assert authz_response.status_code == 200
        data = authz_response.json()
        assert data["authorized"] is True
        assert data["principal"]["principal_type"] == "execution"
        assert data["principal"]["workspace_id"] == "system"
        assert "service" in data["principal"]["scopes"]

    async def test_exchange_without_auth_returns_401(
        self,
        http_client: httpx.AsyncClient,
        require_warden,
    ):
        """Token exchange without Authorization header returns 401."""
        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            timeout=10.0,
        )
        assert response.status_code == 401

    async def test_exchange_with_invalid_jwt_returns_403(
        self,
        http_client: httpx.AsyncClient,
        require_warden,
    ):
        """Token exchange with invalid JWT returns 403."""
        response = await http_client.post(
            f"{WARDEN_URL}/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer not-a-valid-jwt"},
            timeout=10.0,
        )
        assert response.status_code == 403
