"""Tests for the session CRUD API."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.warden.api.routes.sessions import router
from fangorn.warden.auth.jwt_validator import JWTClaims

AUTH = {"Authorization": "Bearer valid-service-token"}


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


def _session_row(id="sess-1", token="tok-abc", user_id="user-1", expires_at=None):
    return {
        "id": id,
        "token": token,
        "user_id": user_id,
        "expires_at": expires_at or datetime.now(UTC) + timedelta(days=7),
        "ip_address": "127.0.0.1",
        "user_agent": "TestClient/1.0",
        "impersonated_by": None,
        "created_at": datetime.now(UTC),
        "updated_at": datetime.now(UTC),
    }


class TestCreateSession:
    def test_create_returns_201(self, client, mock_pool):
        mock_pool.fetchrow.return_value = _session_row()
        response = client.post(
            "/api/v1/sessions",
            json={
                "id": "sess-1",
                "token": "tok-abc",
                "user_id": "user-1",
                "expires_at": "2099-01-01T00:00:00Z",
            },
            headers=AUTH,
        )
        assert response.status_code == 201
        data = response.json()
        assert data["id"] == "sess-1"
        assert data["token"] == "tok-abc"
        assert data["user_id"] == "user-1"

    def test_create_missing_required_fields_returns_422(self, client):
        response = client.post("/api/v1/sessions", json={"id": "x"}, headers=AUTH)
        assert response.status_code == 422

    def test_create_no_db_returns_503(self, mock_jwt_validator):
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        c = TestClient(app)
        response = c.post(
            "/api/v1/sessions",
            json={
                "id": "s",
                "token": "t",
                "user_id": "u",
                "expires_at": "2099-01-01T00:00:00Z",
            },
            headers=AUTH,
        )
        assert response.status_code == 503

    def test_create_without_auth_returns_401(self, client):
        response = client.post(
            "/api/v1/sessions",
            json={
                "id": "s",
                "token": "t",
                "user_id": "u",
                "expires_at": "2099-01-01T00:00:00Z",
            },
        )
        assert response.status_code in (401, 422)


class TestGetSession:
    def test_get_existing_session(self, client, mock_pool):
        mock_pool.fetchrow.return_value = _session_row(token="my-token")
        response = client.get("/api/v1/sessions/my-token", headers=AUTH)
        assert response.status_code == 200
        assert response.json()["token"] == "my-token"

    def test_get_nonexistent_returns_404(self, client, mock_pool):
        mock_pool.fetchrow.return_value = None
        response = client.get("/api/v1/sessions/unknown", headers=AUTH)
        assert response.status_code == 404

    def test_get_without_auth_returns_401(self, client):
        response = client.get("/api/v1/sessions/any-token")
        assert response.status_code in (401, 422)


class TestListSessions:
    def test_list_all(self, client, mock_pool):
        mock_pool.fetch.return_value = [
            _session_row(),
            _session_row(id="s2", token="t2"),
        ]
        response = client.get("/api/v1/sessions", headers=AUTH)
        assert response.status_code == 200
        data = response.json()
        assert data["count"] == 2

    def test_list_by_user_id(self, client, mock_pool):
        mock_pool.fetch.return_value = [_session_row(user_id="user-x")]
        response = client.get("/api/v1/sessions?user_id=user-x", headers=AUTH)
        assert response.status_code == 200
        assert response.json()["count"] == 1


class TestUpdateSession:
    def test_update_expires_at(self, client, mock_pool):
        mock_pool.fetchrow.return_value = _session_row()
        response = client.patch(
            "/api/v1/sessions/tok-abc",
            json={"expires_at": "2099-06-01T00:00:00Z"},
            headers=AUTH,
        )
        assert response.status_code == 200

    def test_update_no_fields_returns_400(self, client):
        response = client.patch("/api/v1/sessions/tok-abc", json={}, headers=AUTH)
        assert response.status_code == 400

    def test_update_nonexistent_returns_404(self, client, mock_pool):
        mock_pool.fetchrow.return_value = None
        response = client.patch(
            "/api/v1/sessions/unknown",
            json={"expires_at": "2099-06-01T00:00:00Z"},
            headers=AUTH,
        )
        assert response.status_code == 404


class TestDeleteSession:
    def test_delete_by_token(self, client, mock_pool):
        response = client.delete("/api/v1/sessions/tok-abc", headers=AUTH)
        assert response.status_code == 204
        mock_pool.execute.assert_called_once()

    def test_delete_by_user_id(self, client, mock_pool):
        response = client.delete("/api/v1/sessions?user_id=user-1", headers=AUTH)
        assert response.status_code == 204
        mock_pool.execute.assert_called_once()

    def test_delete_without_auth_returns_401(self, client):
        response = client.delete("/api/v1/sessions/tok-abc")
        assert response.status_code in (401, 422)
