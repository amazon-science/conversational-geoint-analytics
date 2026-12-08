"""Auth provider abstraction for integration tests.

Decouples token acquisition from the identity provider so tests work
identically against Keycloak (local dev) and Cognito (AWS review envs).

Provider selection is automatic based on environment variables:
- COGNITO_TEST_CLIENTS set → CognitoAuthProvider (per-user machine clients)
- Otherwise → KeycloakAuthProvider (default)

CognitoAuthProvider:
    Uses multiple persistent machine clients (client_credentials grant)
    created by CDK in the auth stack. Each test user maps to a dedicated
    client with appropriate scopes. Warden sees each client as a distinct
    principal, enabling RBAC tests.

KeycloakAuthProvider:
    Uses HTTP password grant against pre-seeded realm users.
    No setup/teardown needed.
"""

from __future__ import annotations

import base64
import os
import time
from collections.abc import Callable
from typing import Any, Protocol

import httpx
import pytest_asyncio

from .services import SERVICES

# ---------------------------------------------------------------------------
# Test user definitions — shared across providers
# ---------------------------------------------------------------------------
# Keycloak uses these passwords directly (pre-seeded in realm JSON).
# Cognito uses a single machine client token for all test identities.

TEST_USERS: dict[str, dict[str, str]] = {
    "analyst": {"username": "analyst", "password": "analyst"},
    "admin": {"username": "admin", "password": "admin"},
    "test-user-ws1": {"username": "test-user-ws1", "password": "test123"},
    "test-user-ws2": {"username": "test-user-ws2", "password": "test123"},
    "test-role-viewer": {"username": "test-role-viewer", "password": "test123"},
    "test-role-editor": {"username": "test-role-editor", "password": "test123"},
    "test-new-user": {"username": "test-new-user", "password": "test123"},
}


#: How long before its expiry a cached token is renewed, so a request that
#: picks it up is not refused while still in flight.
RENEW_BEFORE_EXPIRY_S = 60.0


class TokenCache:
    """Access tokens by key, each kept only until shortly before it expires.

    A suite outlives one token: the Keycloak dev realm issues an hour, and a
    full run with the LLM legs can take longer, so a token cached for the
    session turns every later test into a 401.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._tokens: dict[str, tuple[str, float]] = {}

    def get(self, key: str) -> str | None:
        """The cached token for ``key``, or None when absent or due for renewal."""
        cached = self._tokens.get(key)
        if cached is None or self._clock() >= cached[1]:
            return None
        return cached[0]

    def put(self, key: str, grant: dict[str, Any]) -> str:
        """Cache an OAuth token response's access token until it nears expiry.

        Args:
            key: What the token is for (a username, or the service account).
            grant: The token endpoint's JSON, carrying ``access_token`` and
                ``expires_in``.

        Returns:
            The access token.
        """
        token = grant["access_token"]
        renew_at = self._clock() + float(grant["expires_in"]) - RENEW_BEFORE_EXPIRY_S
        self._tokens[key] = (token, renew_at)
        return token


class AuthProvider(Protocol):
    """Protocol for auth providers."""

    async def get_token(self, username: str) -> str:
        """Get an access token for the given username."""
        ...

    async def get_service_token(self) -> str:
        """Get a service account token (client_credentials grant)."""
        ...

    async def setup(self) -> None:
        """Create any resources needed (e.g. ephemeral Cognito users)."""
        ...

    async def teardown(self) -> None:
        """Clean up resources (e.g. delete ephemeral Cognito users)."""
        ...


# ---------------------------------------------------------------------------
# Keycloak provider — HTTP password grant against pre-seeded realm
# ---------------------------------------------------------------------------


class KeycloakAuthProvider:
    """Auth provider for Keycloak (local dev, future non-Cognito envs).

    Creates a fresh httpx.AsyncClient per token request (cached tokens
    avoid the extra cost). Holding a session-scoped client causes
    "Event loop is closed" at teardown under pytest-asyncio auto mode
    because the session scope's loop is terminated before the fixture
    teardown fires. Per-request clients have no cross-loop state.
    """

    def __init__(self) -> None:
        self._realm = os.getenv("KEYCLOAK_REALM", "fangorn")
        self._client_id = os.getenv("KEYCLOAK_CLIENT_ID", "fangorn-api")
        self._client_secret = os.getenv("KEYCLOAK_CLIENT_SECRET", "fangorn-api-secret")
        self._tokens = TokenCache()

    async def setup(self) -> None:
        pass  # Users pre-seeded in realm JSON

    async def teardown(self) -> None:
        pass  # No shared client to close

    async def get_token(self, username: str) -> str:
        if cached := self._tokens.get(username):
            return cached

        user = TEST_USERS.get(username)
        if not user:
            raise ValueError(f"Unknown test user: {username}")

        keycloak = SERVICES["keycloak"]
        token_url = f"{keycloak.url}/realms/{self._realm}/protocol/openid-connect/token"
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                token_url,
                data={
                    "grant_type": "password",
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "username": user["username"],
                    "password": user["password"],
                },
            )
            response.raise_for_status()
        return self._tokens.put(username, response.json())

    async def get_service_token(self) -> str:
        if cached := self._tokens.get("_service"):
            return cached

        keycloak = SERVICES["keycloak"]
        token_url = f"{keycloak.url}/realms/{self._realm}/protocol/openid-connect/token"
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                token_url,
                data={
                    "grant_type": "client_credentials",
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                },
            )
            response.raise_for_status()
        return self._tokens.put("_service", response.json())


# ---------------------------------------------------------------------------
# Cognito provider — persistent machine client (client_credentials)
# ---------------------------------------------------------------------------


class CognitoAuthProvider:
    """Auth provider for Cognito (AWS review/staging/prod environments).

    Uses multiple persistent machine clients created by CDK (auth-stack.ts),
    one per test identity. Each client has appropriate scopes so Warden
    assigns the correct platform roles.

    Required env vars (set by CI setup:cognito-test-credentials):
        COGNITO_TEST_CLIENTS: JSON with {user}_client_id and {user}_client_secret
        COGNITO_DOMAIN: Cognito domain for token endpoint
    """

    # Scope mapping per test user — must match CDK auth-stack.ts
    _SCOPES: dict[str, str] = {
        "admin": "fangorn-api/admin fangorn-api/read fangorn-api/write",
        "analyst": "fangorn-api/read fangorn-api/write",
        "test-user-ws1": "fangorn-api/read fangorn-api/write",
        "test-user-ws2": "fangorn-api/read fangorn-api/write",
        "test-role-viewer": "fangorn-api/read",
        "test-role-editor": "fangorn-api/read fangorn-api/write",
        "test-new-user": "fangorn-api/read",
    }

    def __init__(self) -> None:
        import json

        self._clients = json.loads(os.environ["COGNITO_TEST_CLIENTS"])
        self._domain = os.environ["COGNITO_DOMAIN"]
        self._tokens = TokenCache()

    async def setup(self) -> None:
        pass

    async def teardown(self) -> None:
        pass

    async def get_token(self, username: str) -> str:
        """Get an access token for a specific test user via client_credentials."""
        if cached := self._tokens.get(username):
            return cached

        client_id = self._clients.get(f"{username}_client_id")
        client_secret = self._clients.get(f"{username}_client_secret")
        if not client_id or not client_secret:
            raise ValueError(
                f"No Cognito test client for '{username}'. "
                f"Available: {[k.removesuffix('_client_id') for k in self._clients if k.endswith('_client_id')]}"
            )

        domain = self._domain.rstrip("/")
        if not domain.startswith("https://"):
            domain = f"https://{domain}"
        token_url = f"{domain}/oauth2/token"

        credentials = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()

        scopes = self._SCOPES.get(username, "fangorn-api/read")

        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                token_url,
                headers={
                    "Authorization": f"Basic {credentials}",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                data={
                    "grant_type": "client_credentials",
                    "scope": scopes,
                },
            )
            response.raise_for_status()
        return self._tokens.put(username, response.json())

    async def get_service_token(self) -> str:
        """Service account token — reuse admin client (has full scopes)."""
        return await self.get_token("admin")


# ---------------------------------------------------------------------------
# Provider detection
# ---------------------------------------------------------------------------


def _is_cognito_env() -> bool:
    """Detect if running in a Cognito environment (AWS)."""
    return bool(os.getenv("COGNITO_TEST_CLIENTS"))


# ---------------------------------------------------------------------------
# Pytest fixture
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def auth_provider() -> AuthProvider:
    """Session-scoped auth provider — auto-detects Cognito vs Keycloak.

    For Cognito: uses persistent machine client (client_credentials grant).
    For Keycloak: uses pre-seeded realm users (password grant).
    Tokens are cached until shortly before they expire.

    Each provider owns its own HTTP client, created in ``setup`` against
    the fixture's loop and closed in ``teardown`` on the same loop.
    """
    if _is_cognito_env():
        provider = CognitoAuthProvider()
    else:
        provider = KeycloakAuthProvider()

    await provider.setup()
    yield provider  # type: ignore[misc]
    await provider.teardown()
