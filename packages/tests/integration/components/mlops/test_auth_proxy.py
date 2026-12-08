"""Integration tests for MLOps ext_authz authentication.

Validates that Envoy Gateway SecurityPolicy correctly gates access to
third-party MLOps services (MLflow) using Warden's
ext_authz endpoint for token validation.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/mlops/test_auth_proxy.py -v
"""

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


class TestMLflowExtAuthz:
    """Tests for MLflow access through ext_authz SecurityPolicy."""

    async def test_authenticated_api_call(
        self,
        http_client: httpx.AsyncClient,
        mlflow_url: str,
        auth_token: str,
        require_mlflow: None,
    ) -> None:
        """Authenticated request to MLflow API returns experiment data."""
        response = await http_client.post(
            f"{mlflow_url}/api/2.0/mlflow/experiments/search",
            json={"max_results": 5},
            headers={"Authorization": f"Bearer {auth_token}"},
        )
        assert response.status_code == 200
        data = response.json()
        assert "experiments" in data

    @pytest.mark.requires_keycloak
    async def test_execution_token_accepted(
        self,
        http_client: httpx.AsyncClient,
        mlflow_url: str,
        execution_token: str,
        require_mlflow: None,
    ) -> None:
        """Warden execution token is accepted by ext_authz."""
        response = await http_client.post(
            f"{mlflow_url}/api/2.0/mlflow/experiments/search",
            json={"max_results": 5},
            headers={"Authorization": f"Bearer {execution_token}"},
        )
        assert response.status_code == 200


class TestMLflowExtAuthzFailureModes:
    """Failure mode tests for MLflow ext_authz."""

    @pytest.mark.failure_mode
    async def test_no_token_returns_403(
        self,
        http_client: httpx.AsyncClient,
        mlflow_url: str,
        require_mlflow: None,
    ) -> None:
        """Request without token returns 403 from Envoy ext_authz."""
        response = await http_client.get(
            f"{mlflow_url}/api/2.0/mlflow/experiments/search",
        )
        assert response.status_code == 403

    @pytest.mark.failure_mode
    async def test_invalid_token_returns_403(
        self,
        http_client: httpx.AsyncClient,
        mlflow_url: str,
        require_mlflow: None,
    ) -> None:
        """Request with invalid token returns 403 from Envoy ext_authz."""
        response = await http_client.get(
            f"{mlflow_url}/api/2.0/mlflow/experiments/search",
            headers={"Authorization": "Bearer invalid-token-12345"},
        )
        assert response.status_code == 403
