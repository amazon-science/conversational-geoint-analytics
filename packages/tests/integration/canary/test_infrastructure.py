"""Canary tests for infrastructure services.

These tests validate that core infrastructure (PostgreSQL, Keycloak)
is healthy and responding. They are designed to run frequently in production
for monitoring and alerting.

Requirements:
    - PostgreSQL at localhost:5432
    - Keycloak at localhost:8080

Run with:
    uv run pytest packages/tests/integration/canary/test_infrastructure.py -v -m canary
"""

import os
import socket

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.canary]

# Skip in AWS environments (Cognito replaces Keycloak, RDS is not on localhost)
_fangorn_env = os.getenv("FANGORN_ENV", "")
if _fangorn_env and _fangorn_env != "local":
    pytest.skip(
        f"Infrastructure canaries are local-dev only (FANGORN_ENV={_fangorn_env})",
        allow_module_level=True,
    )

# Infrastructure URLs
KEYCLOAK_URL = os.getenv("KEYCLOAK_URL", "http://localhost:8080")
POSTGRES_HOST = os.getenv("POSTGRES_HOST", "localhost")
POSTGRES_PORT = int(os.getenv("POSTGRES_PORT", "5432"))


class TestKeycloakHealth:
    """Canary tests for Keycloak identity provider."""

    async def test_keycloak_ready(self, http_client: httpx.AsyncClient) -> None:
        """Keycloak health endpoint responds with ready status."""
        # Try multiple health endpoints as Keycloak versions differ
        for endpoint in ["/health/ready", "/health", "/realms/fangorn"]:
            response = await http_client.get(
                f"{KEYCLOAK_URL}{endpoint}",
                timeout=5.0,
            )
            if response.status_code == 200:
                return
        # If realm exists, Keycloak is running
        assert response.status_code == 200, f"Keycloak not ready at {KEYCLOAK_URL}"

    async def test_keycloak_realm_exists(
        self,
        http_client: httpx.AsyncClient,
    ) -> None:
        """Fangorn realm is configured in Keycloak."""
        response = await http_client.get(
            f"{KEYCLOAK_URL}/realms/fangorn/.well-known/openid-configuration",
            timeout=5.0,
        )
        assert response.status_code == 200, "Fangorn realm not found"
        config = response.json()
        assert "issuer" in config
        assert "fangorn" in config["issuer"]


class TestPostgresHealth:
    """Canary tests for PostgreSQL database."""

    async def test_postgres_connection(self) -> None:
        """PostgreSQL accepts connections."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(3)
        try:
            result = sock.connect_ex((POSTGRES_HOST, POSTGRES_PORT))
            assert result == 0, (
                f"Cannot connect to PostgreSQL at {POSTGRES_HOST}:{POSTGRES_PORT}"
            )
        finally:
            sock.close()
