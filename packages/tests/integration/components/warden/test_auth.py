"""Integration tests for Warden authentication flows.

Tests authentication and token validation against real Warden and Keycloak.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/warden/test_auth.py -v
"""

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    # Gate on Warden so an unhealthy Warden fails clearly (require_warden)
    # instead of surfacing as confusing 503/connection-refused mid-test.
    # require_keycloak no-ops under Cognito (CI) and gates Keycloak locally.
    pytest.mark.usefixtures("require_warden", "require_keycloak"),
]


class TestTokenValidation:
    """Tests for JWT token validation."""

    async def test_valid_token_accepted(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        auth_token: str,
    ) -> None:
        """Valid JWT token is accepted by Warden health endpoint."""
        response = await http_client.get(
            f"{warden_url}/health",
            headers={"Authorization": f"Bearer {auth_token}"},
        )
        assert response.status_code == 200


class TestTokenValidationFailureModes:
    """Failure mode tests for token validation."""

    @pytest.mark.failure_mode
    async def test_invalid_token_rejected(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Invalid JWT token results in authorization denied."""
        response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
            headers={"Authorization": "Bearer invalid-token-12345"},
        )
        # Warden returns 200 with authorized=false for invalid tokens
        assert response.status_code == 200
        data = response.json()
        assert data.get("authorized") is False

    @pytest.mark.failure_mode
    async def test_missing_token_rejected(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Request without token results in authorization denied."""
        response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
        )
        # Warden returns 200 with authorized=false for missing tokens
        assert response.status_code == 200
        data = response.json()
        assert data.get("authorized") is False

    @pytest.mark.failure_mode
    async def test_malformed_auth_header_rejected(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Malformed Authorization header results in authorization denied."""
        response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
            headers={"Authorization": "NotBearer token"},
        )
        # Warden returns 200 with authorized=false for malformed headers
        assert response.status_code == 200
        data = response.json()
        assert data.get("authorized") is False


@pytest.mark.requires_keycloak
class TestExecutionTokenAuth:
    """Tests for token exchange and execution token authorization."""

    async def _get_identity_token(
        self, client: httpx.AsyncClient, keycloak_url: str
    ) -> str:
        """Get identity JWT via client_credentials grant."""
        response = await client.post(
            f"{keycloak_url}/realms/fangorn/protocol/openid-connect/token",
            data={
                "grant_type": "client_credentials",
                "client_id": "fangorn-api",
                "client_secret": "fangorn-api-secret",
            },
            timeout=10.0,
        )
        response.raise_for_status()
        return response.json()["access_token"]

    async def _exchange_token(
        self,
        client: httpx.AsyncClient,
        warden_url: str,
        identity_token: str,
        *,
        scope: list[str] | None = None,
        workspace_id: str = "system",
    ) -> dict:
        """Exchange identity JWT for execution token."""
        response = await client.post(
            f"{warden_url}/api/v1/token/exchange",
            json={
                "scope": scope or ["service"],
                "workspace_id": workspace_id,
            },
            headers={"Authorization": f"Bearer {identity_token}"},
            timeout=10.0,
        )
        assert response.status_code == 200, f"Exchange failed: {response.text}"
        return response.json()

    async def test_exchange_and_authorize_execution_token(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        keycloak_url: str,
    ) -> None:
        """Exchange identity JWT for execution token, then authorize with it."""
        identity_token = await self._get_identity_token(http_client, keycloak_url)
        exchange_data = await self._exchange_token(
            http_client, warden_url, identity_token, scope=["service", "read"]
        )
        assert exchange_data["token_type"] == "Bearer"
        assert exchange_data["expires_in"] > 0
        execution_token = exchange_data["access_token"]

        authz_response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
            headers={"Authorization": f"Bearer {execution_token}"},
        )
        assert authz_response.status_code == 200
        authz_data = authz_response.json()
        assert authz_data["authorized"] is True
        assert authz_data["principal"]["principal_type"] == "execution"
        assert authz_data["principal"]["workspace_id"] == "system"

    async def test_execution_token_workspace_from_claims(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
        keycloak_url: str,
    ) -> None:
        """Execution token workspace comes from JWT claims, not header override."""
        identity_token = await self._get_identity_token(http_client, keycloak_url)
        exchange_data = await self._exchange_token(
            http_client,
            warden_url,
            identity_token,
            scope=["service", "read"],
            workspace_id="system",
        )
        execution_token = exchange_data["access_token"]

        # X-Fangorn-Workspace header should be ignored for execution tokens
        authz_response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
            headers={
                "Authorization": f"Bearer {execution_token}",
                "X-Fangorn-Workspace": "ws-overridden",
            },
        )
        assert authz_response.status_code == 200
        authz_data = authz_response.json()
        assert authz_data["authorized"] is True
        assert authz_data["principal"]["workspace_id"] == "system"


class TestExecutionTokenFailureModes:
    """Failure mode tests for execution token authorization."""

    @pytest.mark.failure_mode
    async def test_tampered_execution_token_rejected(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Tampered execution token is rejected."""
        # Use a JWT-like string with tampered signature
        authz_response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
            headers={
                "Authorization": "Bearer eyJhbGciOiJFUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.tamperedsignature"
            },
        )
        assert authz_response.status_code == 200
        assert authz_response.json()["authorized"] is False

    @pytest.mark.failure_mode
    async def test_fabricated_execution_token_rejected(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Completely fabricated token is rejected."""
        authz_response = await http_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
            headers={"Authorization": "Bearer not.a.valid.jwt.at.all"},
        )
        assert authz_response.status_code == 200
        assert authz_response.json()["authorized"] is False


@pytest.mark.requires_keycloak
class TestKeycloakIntegration:
    """Tests for Keycloak integration."""

    async def test_token_acquisition_succeeds(
        self,
        http_client: httpx.AsyncClient,
        keycloak_url: str,
    ) -> None:
        """Can acquire token from Keycloak with valid credentials."""
        token_url = f"{keycloak_url}/realms/fangorn/protocol/openid-connect/token"

        response = await http_client.post(
            token_url,
            data={
                "grant_type": "password",
                "client_id": "fangorn-api",
                "client_secret": "fangorn-api-secret",
                "username": "analyst",
                "password": "analyst",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert "access_token" in data
        assert "token_type" in data
        assert data["token_type"].lower() == "bearer"


@pytest.mark.requires_keycloak
class TestKeycloakFailureModes:
    """Failure mode tests for Keycloak integration."""

    @pytest.mark.failure_mode
    async def test_invalid_password_rejected(
        self,
        http_client: httpx.AsyncClient,
        keycloak_url: str,
    ) -> None:
        """Invalid password is rejected by Keycloak.

        Per OAuth2 (RFC 6749 §5.2), bad resource-owner credentials return
        ``invalid_grant`` with HTTP 400 (not 401, which is reserved for
        client-authentication failures).
        """
        token_url = f"{keycloak_url}/realms/fangorn/protocol/openid-connect/token"

        response = await http_client.post(
            token_url,
            data={
                "grant_type": "password",
                "client_id": "fangorn-api",
                "client_secret": "fangorn-api-secret",
                "username": "analyst",
                "password": "wrong-password",
            },
        )
        # Bad user credentials are an OAuth2 ``invalid_grant`` error, which the
        # spec (RFC 6749 §5.2) maps to HTTP 400 — not 401. Keycloak returns 400.
        # (Client-auth failures DO get 401 — see test_invalid_client_secret.)
        assert response.status_code == 400, (
            f"Expected 400 invalid_grant, got {response.status_code}: {response.text}"
        )
        assert response.json().get("error") == "invalid_grant"

    @pytest.mark.failure_mode
    async def test_invalid_username_rejected(
        self,
        http_client: httpx.AsyncClient,
        keycloak_url: str,
    ) -> None:
        """Invalid username is rejected by Keycloak.

        Per OAuth2 (RFC 6749 §5.2), an unknown resource owner returns
        ``invalid_grant`` with HTTP 400 (not 401, which is reserved for
        client-authentication failures).
        """
        token_url = f"{keycloak_url}/realms/fangorn/protocol/openid-connect/token"

        response = await http_client.post(
            token_url,
            data={
                "grant_type": "password",
                "client_id": "fangorn-api",
                "client_secret": "fangorn-api-secret",
                "username": "nonexistent-user",
                "password": "password",
            },
        )
        # Unknown user is ``invalid_grant`` → HTTP 400 (RFC 6749 §5.2), same as
        # a wrong password. Keycloak does not leak user-existence via the code.
        assert response.status_code == 400, (
            f"Expected 400 invalid_grant, got {response.status_code}: {response.text}"
        )
        assert response.json().get("error") == "invalid_grant"

    @pytest.mark.failure_mode
    async def test_invalid_client_secret_rejected(
        self,
        http_client: httpx.AsyncClient,
        keycloak_url: str,
    ) -> None:
        """Invalid client secret is rejected by Keycloak with 401."""
        token_url = f"{keycloak_url}/realms/fangorn/protocol/openid-connect/token"

        response = await http_client.post(
            token_url,
            data={
                "grant_type": "password",
                "client_id": "fangorn-api",
                "client_secret": "wrong-secret",
                "username": "analyst",
                "password": "analyst",
            },
        )
        assert response.status_code == 401
