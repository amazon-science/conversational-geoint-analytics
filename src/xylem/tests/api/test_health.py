"""Tests for health check endpoints."""

from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.xylem.api.rest.routes.health import router


@pytest.fixture
def app_with_state():
    """Create a FastAPI app with mocked state for testing."""
    app = FastAPI()
    app.include_router(router)

    # Mock app state
    app.state.datastore = MagicMock()
    app.state.duckdb_pool = MagicMock()
    app.state.gateway_service = MagicMock()

    return app


@pytest.fixture
def client(app_with_state):
    """Create a test client."""
    return TestClient(app_with_state)


class TestHealthEndpoint:
    """Tests for /health endpoint."""

    def test_health_returns_healthy(self, client):
        """Test that health endpoint returns healthy status."""
        response = client.get("/health")

        assert response.status_code == 200
        assert response.json() == {"status": "healthy", "service": "xylem"}

    def test_health_no_dependencies_required(self):
        """Test that health endpoint works without app state."""
        app = FastAPI()
        app.include_router(router)
        client = TestClient(app)

        response = client.get("/health")
        assert response.status_code == 200


class TestReadinessEndpoint:
    """Tests for /ready endpoint."""

    def test_ready_returns_200_when_services_initialized(self, client):
        """Test readiness returns 200 when all services are ready."""
        response = client.get("/ready")

        assert response.status_code == 200
        assert response.text == "Ready"

    def test_ready_returns_503_when_datastore_missing(self):
        """Test readiness returns 503 when datastore is not initialized."""
        app = FastAPI()
        app.include_router(router)
        app.state.datastore = None
        app.state.duckdb_pool = MagicMock()
        app.state.gateway_service = MagicMock()

        client = TestClient(app)
        response = client.get("/ready")

        assert response.status_code == 503
        assert response.json() == {"detail": "Datastore not initialized"}

    def test_ready_returns_503_when_duckdb_pool_missing(self):
        """Test readiness returns 503 when DuckDB pool is not initialized."""
        app = FastAPI()
        app.include_router(router)
        app.state.datastore = MagicMock()
        app.state.duckdb_pool = None
        app.state.gateway_service = MagicMock()

        client = TestClient(app)
        response = client.get("/ready")

        assert response.status_code == 503
        assert response.json() == {"detail": "DuckDB pool not initialized"}

    def test_ready_returns_503_when_gateway_service_missing(self):
        """Test readiness returns 503 when gateway service is not initialized."""
        app = FastAPI()
        app.include_router(router)
        app.state.datastore = MagicMock()
        app.state.duckdb_pool = MagicMock()

        client = TestClient(app)
        response = client.get("/ready")

        assert response.status_code == 503
        assert response.json() == {"detail": "Gateway service not initialized"}
