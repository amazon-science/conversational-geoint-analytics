"""Authentication helpers for integration tests.

Provides utilities to obtain JWT tokens from Keycloak for authenticated
API calls during integration testing.
"""

import os

import httpx

# Keycloak configuration from environment or defaults
KEYCLOAK_URL = os.getenv("KEYCLOAK_URL", "http://localhost:8080")
KEYCLOAK_REALM = os.getenv("KEYCLOAK_REALM", "fangorn")
KEYCLOAK_CLIENT_ID = os.getenv("KEYCLOAK_CLIENT_ID", "fangorn-api")
KEYCLOAK_CLIENT_SECRET = os.getenv("KEYCLOAK_CLIENT_SECRET", "fangorn-api-secret")

# Test user credentials
TEST_USERNAME = os.getenv("TEST_USERNAME", "analyst")
TEST_PASSWORD = os.getenv("TEST_PASSWORD", "analyst")


async def get_access_token(
    username: str = TEST_USERNAME,
    password: str = TEST_PASSWORD,
) -> str:
    """Obtain an access token from Keycloak using password grant.

    Args:
        username: Keycloak username
        password: Keycloak password

    Returns:
        JWT access token string

    Raises:
        httpx.HTTPStatusError: If token request fails
    """
    token_url = f"{KEYCLOAK_URL}/realms/{KEYCLOAK_REALM}/protocol/openid-connect/token"

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            token_url,
            data={
                "grant_type": "password",
                "client_id": KEYCLOAK_CLIENT_ID,
                "client_secret": KEYCLOAK_CLIENT_SECRET,
                "username": username,
                "password": password,
            },
        )
        response.raise_for_status()
        return response.json()["access_token"]


def auth_headers(token: str) -> dict[str, str]:
    """Create Authorization headers with Bearer token.

    Args:
        token: JWT access token

    Returns:
        Headers dict with Authorization header
    """
    return {"Authorization": f"Bearer {token}"}
