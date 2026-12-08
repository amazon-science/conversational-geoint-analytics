"""Integration tests for Warden ext_authz endpoint.

Tests the Envoy Gateway external authorization endpoint against real services.
Validates dual-path auth (execution token + JWT fallback), identity header
injection, membership checks, and fail-closed behavior.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/warden/test_ext_authz.py -v
"""

import os

import httpx
import pytest
from fixtures.auth_provider import AuthProvider

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    # Gate on Warden so an unhealthy Warden fails clearly (require_warden)
    # instead of surfacing as confusing 503/connection-refused mid-test.
    # require_keycloak no-ops under Cognito (CI) and gates Keycloak locally.
    pytest.mark.usefixtures("require_warden", "require_keycloak"),
]

GATEWAY_URL = os.getenv("FANGORN_GATEWAY_URL", "http://localhost:3000")
KEYCLOAK_URL = os.getenv("KEYCLOAK_URL", "http://localhost:8080")
KEYCLOAK_TOKEN_URL = f"{KEYCLOAK_URL}/realms/fangorn/protocol/openid-connect/token"
WARDEN_URL = f"{GATEWAY_URL}/warden"

CLIENT_ID = "fangorn-api"
CLIENT_SECRET = "fangorn-api-secret"


async def _get_client_credentials_token(client: httpx.AsyncClient) -> str:
    """Get identity JWT via client_credentials grant (service account)."""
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


async def _exchange_for_execution_token(
    client: httpx.AsyncClient,
    identity_token: str,
    workspace_id: str = "system",
    scopes: list[str] | None = None,
) -> str:
    """Exchange an identity token for a Warden execution token."""
    response = await client.post(
        f"{WARDEN_URL}/api/v1/token/exchange",
        json={
            "workspace_id": workspace_id,
            "scope": scopes or ["service"],
        },
        headers={"Authorization": f"Bearer {identity_token}"},
        timeout=10.0,
    )
    response.raise_for_status()
    return response.json()["access_token"]


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
async def user_token(auth_provider: AuthProvider) -> str:
    """Get identity JWT for the default test user (analyst)."""
    return await auth_provider.get_token("analyst")


@pytest.fixture
async def service_token(http_client: httpx.AsyncClient) -> str:
    """Get identity JWT via client_credentials (service account)."""
    return await _get_client_credentials_token(http_client)


@pytest.fixture
async def system_execution_token(
    http_client: httpx.AsyncClient,
    service_token: str,
) -> str:
    """Get a system-workspace execution token (skips membership check)."""
    return await _exchange_for_execution_token(
        http_client, service_token, workspace_id="system", scopes=["service"]
    )


# =============================================================================
# Identity JWT Path
# =============================================================================


class TestExtAuthzIdentityJWT:
    """Verify ext_authz validates identity JWTs and returns identity headers."""

    async def test_valid_jwt_returns_200_with_identity_headers(
        self,
        http_client: httpx.AsyncClient,
        user_token: str,
    ) -> None:
        """Valid identity JWT returns 200 with user identity headers."""
        response = await http_client.get(
            f"{WARDEN_URL}/api/v1/ext-authz/some/path",
            headers={"Authorization": f"Bearer {user_token}"},
            timeout=10.0,
        )
        assert response.status_code == 200
        assert response.headers.get("x-fangorn-user-id")
        assert response.headers.get("x-fangorn-user-email")
        assert response.headers.get("x-webauth-user")

    async def test_jwt_identity_headers_contain_principal_id(
        self,
        http_client: httpx.AsyncClient,
        user_token: str,
    ) -> None:
        """Identity headers contain a real Keycloak UUID, not the username."""
        response = await http_client.get(
            f"{WARDEN_URL}/api/v1/ext-authz/test",
            headers={"Authorization": f"Bearer {user_token}"},
            timeout=10.0,
        )
        assert response.status_code == 200
        user_id = response.headers["x-fangorn-user-id"]
        # Keycloak: UUID (36 chars). Cognito client_credentials: client ID (26 chars).
        assert len(user_id) >= 20, f"Expected valid principal ID, got: {user_id}"

    async def test_jwt_email_header_matches_webauth_user(
        self,
        http_client: httpx.AsyncClient,
        user_token: str,
    ) -> None:
        """X-Fangorn-User-Email and X-WEBAUTH-USER headers match."""
        response = await http_client.get(
            f"{WARDEN_URL}/api/v1/ext-authz/test",
            headers={"Authorization": f"Bearer {user_token}"},
            timeout=10.0,
        )
        assert response.status_code == 200
        assert (
            response.headers["x-fangorn-user-email"]
            == response.headers["x-webauth-user"]
        )

    async def test_ext_authz_works_with_any_http_method(
        self,
        http_client: httpx.AsyncClient,
        user_token: str,
    ) -> None:
        """ext_authz is a catch-all — POST, PUT, DELETE all work."""
        headers = {"Authorization": f"Bearer {user_token}"}
        for method in ["GET", "POST", "PUT", "DELETE", "PATCH"]:
            response = await http_client.request(
                method,
                f"{WARDEN_URL}/api/v1/ext-authz/test",
                headers=headers,
                timeout=10.0,
            )
            assert response.status_code == 200, (
                f"{method} returned {response.status_code}"
            )


# =============================================================================
# Execution Token Path (Fast Local Verify)
# =============================================================================


class TestExtAuthzExecutionToken:
    """Verify ext_authz validates Warden execution tokens via local ES256 verify."""

    @pytest.mark.requires_keycloak
    async def test_system_execution_token_returns_200(
        self,
        http_client: httpx.AsyncClient,
        system_execution_token: str,
    ) -> None:
        """System workspace execution token is accepted (skips membership check)."""
        response = await http_client.get(
            f"{WARDEN_URL}/api/v1/ext-authz/mlflow/api/2.0/mlflow/experiments/list",
            headers={"Authorization": f"Bearer {system_execution_token}"},
            timeout=10.0,
        )
        assert response.status_code == 200
        assert response.headers.get("x-fangorn-user-id")

    @pytest.mark.requires_keycloak
    async def test_execution_token_returns_identity_headers(
        self,
        http_client: httpx.AsyncClient,
        system_execution_token: str,
    ) -> None:
        """Execution token path returns the same identity headers as JWT path."""
        response = await http_client.get(
            f"{WARDEN_URL}/api/v1/ext-authz/test",
            headers={"Authorization": f"Bearer {system_execution_token}"},
            timeout=10.0,
        )
        assert response.status_code == 200
        assert response.headers.get("x-fangorn-user-id")
        assert response.headers.get("x-fangorn-user-email")
        assert response.headers.get("x-webauth-user")


# =============================================================================
# Failure Modes
# =============================================================================


class TestExtAuthzFailureModes:
    """Verify ext_authz denies access correctly and fails closed."""

    async def test_no_authorization_header_returns_403(
        self,
        http_client: httpx.AsyncClient,
    ) -> None:
        """Missing Authorization header returns 403."""
        response = await http_client.get(
            f"{WARDEN_URL}/api/v1/ext-authz/test",
            timeout=10.0,
        )
        assert response.status_code == 403
        data = response.json()
        assert data["error"] == "Authorization required"

    async def test_invalid_token_returns_403(
        self,
        http_client: httpx.AsyncClient,
    ) -> None:
        """Garbage token returns 403 — not a valid execution token or JWT."""
        response = await http_client.get(
            f"{WARDEN_URL}/api/v1/ext-authz/test",
            headers={"Authorization": "Bearer not-a-valid-token"},
            timeout=10.0,
        )
        assert response.status_code == 403
        assert "Invalid or expired token" in response.json()["error"]

    async def test_non_bearer_scheme_returns_403(
        self,
        http_client: httpx.AsyncClient,
    ) -> None:
        """Non-Bearer auth scheme (e.g. Basic) returns 403."""
        response = await http_client.get(
            f"{WARDEN_URL}/api/v1/ext-authz/test",
            headers={"Authorization": "Basic dXNlcjpwYXNz"},
            timeout=10.0,
        )
        assert response.status_code == 403
        assert "Authorization required" in response.json()["error"]

    async def test_tampered_jwt_returns_403(
        self,
        http_client: httpx.AsyncClient,
        user_token: str,
    ) -> None:
        """JWT with tampered signature is rejected with 403."""
        # Flip a character well inside the signature to break it.
        # Note: flipping only the LAST base64url character may only change
        # padding bits that are ignored during decoding, leaving the actual
        # signature bytes unchanged. Flip the 5th-from-last instead.
        idx = len(user_token) - 5
        replacement = "A" if user_token[idx] != "A" else "B"
        tampered = user_token[:idx] + replacement + user_token[idx + 1 :]
        response = await http_client.get(
            f"{WARDEN_URL}/api/v1/ext-authz/test",
            headers={"Authorization": f"Bearer {tampered}"},
            timeout=10.0,
        )
        assert response.status_code == 403

    async def test_valid_token_is_never_served_503_when_jwks_is_live(
        self,
        http_client: httpx.AsyncClient,
        user_token: str,
    ) -> None:
        """A valid token against a live cluster gets a real decision, never 503.

        503 from ext_authz means the identity provider's JWKS is unready or
        unreachable (``jwks_ready=False`` or ``JWKSFetchError`` — see
        ``warden/api/routes/ext_authz.py``). On a healthy deployment JWKS is
        loaded and reachable, so a real user token must resolve to a genuine
        authorization decision (200 allow / 403 deny), proving the JWKS fetch
        path is wired and live. A 503 here is a real deployment regression and
        must fail the suite — not skip.

        The fail-closed-vs-retryable *logic itself* (JWKSFetchError -> retryable
        503 not 403, and jwks-not-ready -> 503) requires injecting a failing
        validator and is covered at the unit layer in
        ``src/warden/tests/api/test_ext_authz.py`` —
        ``test_jwks_fetch_error_returns_retryable_503_not_403`` and
        ``test_jwks_not_ready_returns_retryable_503``. It cannot be forced from
        an external client (Warden does not honor a caller-supplied JWKS URI),
        so simulating it here is impossible; asserting JWKS is live is the
        meaningful integration-level guarantee.
        """
        response = await http_client.get(
            f"{WARDEN_URL}/api/v1/ext-authz/test",
            headers={"Authorization": f"Bearer {user_token}"},
            timeout=10.0,
        )
        assert response.status_code != 503, (
            "ext_authz returned 503 for a valid token — the cluster's JWKS is "
            f"unready or unreachable: {response.text}"
        )
        assert response.status_code in (200, 403), (
            f"Expected a real authz decision (200/403), got {response.status_code}: "
            f"{response.text}"
        )


# =============================================================================
# Path Passthrough
# =============================================================================


class TestExtAuthzPathPassthrough:
    """Verify ext_authz handles various path patterns correctly."""

    async def test_root_path(
        self,
        http_client: httpx.AsyncClient,
        user_token: str,
    ) -> None:
        """ext_authz with empty sub-path works."""
        response = await http_client.get(
            f"{WARDEN_URL}/api/v1/ext-authz",
            headers={"Authorization": f"Bearer {user_token}"},
            timeout=10.0,
        )
        assert response.status_code == 200

    async def test_nested_path(
        self,
        http_client: httpx.AsyncClient,
        user_token: str,
    ) -> None:
        """ext_authz with deeply nested path works (Envoy forwards original path)."""
        response = await http_client.get(
            f"{WARDEN_URL}/api/v1/ext-authz/mlflow/api/2.0/mlflow/runs/search",
            headers={"Authorization": f"Bearer {user_token}"},
            timeout=10.0,
        )
        assert response.status_code == 200
