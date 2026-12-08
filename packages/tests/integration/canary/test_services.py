"""Canary tests for Fangorn core services.

These tests validate that core services are healthy and responding.
They run first and must pass before other integration tests.

Canary tests:
- Are fast (< 5s each)
- Have single, specific assertions
- Gate all other integration tests

Third-party UIs (MLflow, Grafana) are protected by Envoy Gateway
ext_authz SecurityPolicy. Unauthenticated requests get 403 from Envoy.
MLflow's policy authenticates only; Grafana's additionally requires the
platform role, so only an admin reaches it.

Run with:
    uv run pytest packages/tests/integration/canary/ -v
"""

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.canary]


class TestXylemHealth:
    """Canary tests for Xylem data gateway."""

    async def test_xylem_health_returns_200(
        self,
        http_client: httpx.AsyncClient,
        xylem_url: str,
    ) -> None:
        """Xylem health endpoint returns 200 OK."""
        # xylem_url includes /api/v1, health is at base
        base_url = xylem_url.replace("/api/v1", "")
        response = await http_client.get(f"{base_url}/health", timeout=5.0)
        assert response.status_code == 200

    async def test_xylem_mcp_endpoint_reachable(
        self,
        http_client: httpx.AsyncClient,
        xylem_mcp_url: str,
    ) -> None:
        """Xylem MCP endpoint is reachable (returns 4xx for GET)."""
        # Use trailing slash to avoid redirect, or follow redirects
        response = await http_client.get(
            f"{xylem_mcp_url}/", timeout=5.0, follow_redirects=True
        )
        # MCP endpoint returns 4xx for GET (expects POST with proper headers)
        # 401 = Unauthorized (auth required - zero-trust)
        # 405 = Method Not Allowed, 406 = Not Acceptable (missing Accept header)
        assert response.status_code in [401, 405, 406]


class TestWardenHealth:
    """Canary tests for Warden authorization service."""

    async def test_warden_health_returns_200(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Warden health endpoint returns 200 OK."""
        response = await http_client.get(f"{warden_url}/health", timeout=5.0)
        assert response.status_code == 200


class TestEntmootHealth:
    """Canary tests for Entmoot agent orchestration."""

    async def test_entmoot_health_returns_200(
        self,
        http_client: httpx.AsyncClient,
        entmoot_url: str,
    ) -> None:
        """Entmoot health endpoint returns 200 OK."""
        # entmoot_url includes /api/v1, health is at base
        base_url = entmoot_url.replace("/api/v1", "")
        response = await http_client.get(f"{base_url}/health", timeout=5.0)
        assert response.status_code == 200


class TestAuthWarmUp:
    """Warm up the auth path after pod restarts.

    After helm deploy, all pods have cold JWKS caches and HTTP connection
    pools. This test makes authenticated requests through Warden to warm
    the JWT validation cache and connection pools before component/capability
    tests hit the services concurrently.
    """

    async def test_warden_authorize_with_token(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Authenticated Warden /authorize call succeeds (warms JWKS cache)."""
        response = await authenticated_client.post(
            f"{warden_url}/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
            timeout=15.0,
        )
        assert response.status_code == 200, (
            f"Warden authorize failed: {response.status_code} {response.text}"
        )

    async def test_xylem_authenticated_request(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """Authenticated Xylem request succeeds (warms xylem→warden path)."""
        response = await authenticated_client.get(
            f"{xylem_url}/datasets",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=15.0,
        )
        assert response.status_code == 200


class TestMLflowHealth:
    """Canary tests for MLflow tracking server (via ext_authz)."""

    async def test_mlflow_rejects_unauthenticated(
        self,
        http_client: httpx.AsyncClient,
        mlflow_url: str,
        require_mlflow: None,
    ) -> None:
        """Envoy ext_authz rejects unauthenticated MLflow requests."""
        response = await http_client.get(
            f"{mlflow_url}/api/2.0/mlflow/experiments/search", timeout=5.0
        )
        assert response.status_code == 403

    async def test_mlflow_upstream_healthy(
        self,
        authenticated_client: httpx.AsyncClient,
        mlflow_url: str,
        require_mlflow: None,
    ) -> None:
        """MLflow upstream is healthy (authenticated request reaches MLflow)."""
        response = await authenticated_client.get(f"{mlflow_url}/version", timeout=15.0)
        assert response.status_code == 200


class TestGrafanaHealth:
    """Canary tests for Grafana (via ext_authz).

    Grafana's gateway route keeps the /grafana prefix (sub-path serving).
    Its SecurityPolicy points ext_authz at the /platform-admin variant, so
    authentication alone is not enough — reaching the upstream takes the
    platform role, and every other caller gets 403 from Envoy.
    """

    async def test_grafana_rejects_unauthenticated(
        self,
        http_client: httpx.AsyncClient,
        grafana_url: str,
        require_grafana: None,
    ) -> None:
        """Envoy ext_authz rejects unauthenticated Grafana requests."""
        response = await http_client.get(f"{grafana_url}/api/health", timeout=5.0)
        assert response.status_code == 403

    async def test_grafana_upstream_healthy(
        self,
        admin_client: httpx.AsyncClient,
        grafana_url: str,
        require_grafana: None,
    ) -> None:
        """Grafana upstream is healthy (a platform admin reaches Grafana).

        The admin is the only caller who can prove the upstream is up: the
        gate answers 403 for everyone else, which says nothing about Grafana.
        """
        response = await admin_client.get(f"{grafana_url}/api/health", timeout=15.0)
        assert response.status_code == 200
        data = response.json()
        assert data.get("database") == "ok"
