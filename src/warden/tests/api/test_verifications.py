"""Unit tests for Warden verification CRUD API."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.warden.api.routes.verifications import router
from fangorn.warden.auth.jwt_validator import JWTClaims

AUTH_HEADER = {"Authorization": "Bearer valid-service-token"}


def _verification_row(
    id="ver-1",
    identifier="test@example.com",
    value="abc123",
):
    return {
        "id": id,
        "identifier": identifier,
        "value": value,
        "expires_at": datetime.now(UTC) + timedelta(hours=1),
        "created_at": datetime.now(UTC),
        "updated_at": datetime.now(UTC),
    }


def _config() -> MagicMock:
    config = MagicMock()
    config.system_workspace_subject_prefixes = ["service-account-"]
    config.identity_store_principals = ["service-account-fangorn-ui"]
    return config


@pytest.fixture
def mock_pool():
    pool = MagicMock()
    pool.fetchrow = AsyncMock()
    pool.fetch = AsyncMock(return_value=[])
    pool.execute = AsyncMock()
    return pool


@pytest.fixture
def mock_jwt_validator():
    validator = MagicMock()
    validator.validate_async = AsyncMock(
        return_value=JWTClaims(
            sub="service-account-fangorn-ui",
            exp=9999999999,
            iss="http://keycloak/realms/fangorn",
        )
    )
    return validator


@pytest.fixture
def app(mock_pool, mock_jwt_validator):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.db_pool = mock_pool
    app.state.jwt_validator = mock_jwt_validator
    app.state.jwks_ready = True
    app.state.config = _config()
    return app


@pytest.fixture
def client(app):
    return TestClient(app)


class TestCreateVerification:
    def test_create_returns_201(self, client, mock_pool):
        mock_pool.fetchrow.return_value = _verification_row()
        response = client.post(
            "/api/v1/verification",
            json={
                "id": "ver-1",
                "identifier": "test@example.com",
                "value": "abc123",
                "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            },
            headers=AUTH_HEADER,
        )
        assert response.status_code == 201
        assert response.json()["identifier"] == "test@example.com"

    def test_create_without_auth_returns_error(self, client):
        response = client.post(
            "/api/v1/verification",
            json={
                "id": "v",
                "identifier": "x",
                "value": "y",
                "expires_at": datetime.now(UTC).isoformat(),
            },
        )
        assert response.status_code in (401, 422)


class TestGetVerification:
    def test_get_returns_verification(self, client, mock_pool):
        mock_pool.fetchrow.return_value = _verification_row()
        response = client.get("/api/v1/verification/ver-1", headers=AUTH_HEADER)
        assert response.status_code == 200
        assert response.json()["value"] == "abc123"

    def test_get_not_found_returns_404(self, client, mock_pool):
        mock_pool.fetchrow.return_value = None
        response = client.get("/api/v1/verification/nonexistent", headers=AUTH_HEADER)
        assert response.status_code == 404


class TestListVerifications:
    def test_list_by_identifier(self, client, mock_pool):
        mock_pool.fetch.return_value = [_verification_row()]
        response = client.get(
            "/api/v1/verification?identifier=test@example.com", headers=AUTH_HEADER
        )
        assert response.status_code == 200
        assert response.json()["count"] == 1

    def test_list_empty(self, client, mock_pool):
        response = client.get(
            "/api/v1/verification?identifier=nobody@example.com", headers=AUTH_HEADER
        )
        assert response.status_code == 200
        assert response.json()["count"] == 0


class TestDeleteVerification:
    def test_delete_by_id_returns_204(self, client, mock_pool):
        response = client.delete("/api/v1/verification/ver-1", headers=AUTH_HEADER)
        assert response.status_code == 204

    def test_delete_by_identifier_returns_204(self, client, mock_pool):
        response = client.delete(
            "/api/v1/verification?identifier=test@example.com", headers=AUTH_HEADER
        )
        assert response.status_code == 204
