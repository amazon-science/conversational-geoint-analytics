"""Unit tests for Warden user CRUD API."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.warden.api.routes.users import router
from fangorn.warden.auth.jwt_validator import JWTClaims

AUTH_HEADER = {"Authorization": "Bearer valid-service-token"}


def _user_row(
    id="user-1",
    email="test@example.com",
    name="Test User",
    role="user",
):
    return {
        "id": id,
        "email": email,
        "name": name,
        "image": None,
        "email_verified": True,
        "role": role,
        "banned": False,
        "ban_reason": None,
        "ban_expires": None,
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


class TestCreateUser:
    def test_create_returns_201(self, client, mock_pool):
        mock_pool.fetchrow.return_value = _user_row()
        response = client.post(
            "/api/v1/user",
            json={"id": "user-1", "email": "test@example.com", "name": "Test User"},
            headers=AUTH_HEADER,
        )
        assert response.status_code == 201
        assert response.json()["id"] == "user-1"
        assert response.json()["email"] == "test@example.com"

    def test_create_upserts_on_email_conflict(self, client, mock_pool):
        mock_pool.fetchrow.return_value = _user_row(id="existing-id")
        response = client.post(
            "/api/v1/user",
            json={"id": "new-id", "email": "test@example.com"},
            headers=AUTH_HEADER,
        )
        assert response.status_code == 201
        assert response.json()["id"] == "existing-id"

    def test_create_never_writes_role(self, client, mock_pool):
        mock_pool.fetchrow.return_value = _user_row()
        client.post(
            "/api/v1/user",
            json={"id": "user-1", "email": "test@example.com", "role": "admin"},
            headers=AUTH_HEADER,
        )
        query, *params = mock_pool.fetchrow.call_args.args
        assert "role" not in query
        assert "admin" not in params

    def test_create_without_auth_returns_error(self, client):
        response = client.post(
            "/api/v1/user",
            json={"id": "user-1", "email": "test@example.com"},
        )
        assert response.status_code in (401, 422)


class TestCreateUserPersonalWorkspaceProvisioning:
    """The create-user path provisions a personal workspace through the
    advisory-locked ``ensure_personal_workspace()``, never an unlocked
    list-then-create."""

    @pytest.fixture
    def mock_workspace_store(self):
        store = MagicMock()
        store.ensure_personal_workspace = AsyncMock(return_value=("ws-personal", True))
        store.list_workspaces_for_user = AsyncMock()
        store.create_workspace_with_owner = AsyncMock()
        return store

    @pytest.fixture
    def app_with_store(self, mock_pool, mock_jwt_validator, mock_workspace_store):
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.db_pool = mock_pool
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.config = _config()
        app.state.workspace_store = mock_workspace_store
        return app

    @pytest.fixture
    def client_with_store(self, app_with_store):
        return TestClient(app_with_store)

    def test_provisions_via_ensure_personal_workspace(
        self, client_with_store, mock_pool, mock_workspace_store
    ):
        mock_pool.fetchrow.return_value = _user_row(id="user-1")
        response = client_with_store.post(
            "/api/v1/user",
            json={"id": "user-1", "email": "test@example.com"},
            headers=AUTH_HEADER,
        )
        assert response.status_code == 201
        mock_workspace_store.ensure_personal_workspace.assert_awaited_once_with(
            "user-1"
        )
        mock_workspace_store.create_workspace_with_owner.assert_not_awaited()
        mock_workspace_store.list_workspaces_for_user.assert_not_awaited()

    def test_existing_personal_workspace_is_reused(
        self, client_with_store, mock_pool, mock_workspace_store
    ):
        mock_pool.fetchrow.return_value = _user_row(id="user-1")
        mock_workspace_store.ensure_personal_workspace.return_value = (
            "ws-existing",
            False,
        )
        response = client_with_store.post(
            "/api/v1/user",
            json={"id": "user-1", "email": "test@example.com"},
            headers=AUTH_HEADER,
        )
        assert response.status_code == 201
        mock_workspace_store.ensure_personal_workspace.assert_awaited_once_with(
            "user-1"
        )
        mock_workspace_store.create_workspace_with_owner.assert_not_awaited()

    def test_upserted_id_is_the_owner(
        self, client_with_store, mock_pool, mock_workspace_store
    ):
        """On email conflict the upsert returns the existing row's id, which is
        the owner passed to ensure_personal_workspace()."""
        mock_pool.fetchrow.return_value = _user_row(id="user-existing")
        client_with_store.post(
            "/api/v1/user",
            json={"id": "user-new", "email": "test@example.com"},
            headers=AUTH_HEADER,
        )
        mock_workspace_store.ensure_personal_workspace.assert_awaited_once_with(
            "user-existing"
        )


class TestGetUser:
    def test_get_returns_user(self, client, mock_pool):
        mock_pool.fetchrow.return_value = _user_row()
        response = client.get("/api/v1/user/user-1", headers=AUTH_HEADER)
        assert response.status_code == 200
        assert response.json()["id"] == "user-1"

    def test_get_not_found_returns_404(self, client, mock_pool):
        mock_pool.fetchrow.return_value = None
        response = client.get("/api/v1/user/nonexistent", headers=AUTH_HEADER)
        assert response.status_code == 404


class TestListUsers:
    def test_list_by_email(self, client, mock_pool):
        mock_pool.fetchrow.return_value = _user_row()
        response = client.get(
            "/api/v1/user?email=test@example.com", headers=AUTH_HEADER
        )
        assert response.status_code == 200
        assert response.json()["count"] == 1

    def test_list_empty(self, client, mock_pool):
        mock_pool.fetchrow.return_value = None
        response = client.get(
            "/api/v1/user?email=nobody@example.com", headers=AUTH_HEADER
        )
        assert response.status_code == 200
        assert response.json()["count"] == 0


class TestSearchUsers:
    def test_search_by_q_uses_ilike(self, client, mock_pool):
        mock_pool.fetch.return_value = [_user_row(email="alice@fangorn.dev")]
        response = client.get("/api/v1/users/search?q=alice", headers=AUTH_HEADER)
        assert response.status_code == 200
        assert response.json()["count"] == 1
        assert response.json()["users"][0]["email"] == "alice@fangorn.dev"
        assert "role" not in response.json()["users"][0]
        call_args = mock_pool.fetch.call_args
        assert "%alice%" in call_args[0][1]

    def test_search_by_q_respects_limit(self, client, mock_pool):
        mock_pool.fetch.return_value = [_user_row()]
        response = client.get(
            "/api/v1/users/search?q=test&limit=5", headers=AUTH_HEADER
        )
        assert response.status_code == 200
        call_args = mock_pool.fetch.call_args
        assert call_args[0][2] == 5

    def test_search_by_q_empty_returns_422(self, client):
        response = client.get("/api/v1/users/search?q=", headers=AUTH_HEADER)
        assert response.status_code == 422

    def test_search_no_results(self, client, mock_pool):
        mock_pool.fetch.return_value = []
        response = client.get("/api/v1/users/search?q=zzz", headers=AUTH_HEADER)
        assert response.status_code == 200
        assert response.json()["count"] == 0
        assert response.json()["users"] == []

    def test_search_escapes_ilike_wildcards(self, client, mock_pool):
        mock_pool.fetch.return_value = []
        response = client.get("/api/v1/users/search?q=50%25_off", headers=AUTH_HEADER)
        assert response.status_code == 200
        call_args = mock_pool.fetch.call_args
        pattern = call_args[0][1]
        assert "\\%" in pattern
        assert "\\_" in pattern

    def test_list_without_filter_uses_limit(self, client, mock_pool):
        mock_pool.fetch.return_value = []
        response = client.get("/api/v1/user?limit=10", headers=AUTH_HEADER)
        assert response.status_code == 200
        call_args = mock_pool.fetch.call_args
        assert call_args[0][1] == 10


class TestUpdateUser:
    def test_update_returns_updated(self, client, mock_pool):
        mock_pool.fetchrow.return_value = _user_row(name="New Name")
        response = client.patch(
            "/api/v1/user/user-1",
            json={"name": "New Name"},
            headers=AUTH_HEADER,
        )
        assert response.status_code == 200
        assert response.json()["name"] == "New Name"

    def test_update_with_only_role_writes_nothing(self, client, mock_pool):
        response = client.patch(
            "/api/v1/user/user-1",
            json={"role": "admin"},
            headers=AUTH_HEADER,
        )
        assert response.status_code == 400
        mock_pool.fetchrow.assert_not_called()

    def test_update_ignores_role_beside_other_fields(self, client, mock_pool):
        mock_pool.fetchrow.return_value = _user_row()
        client.patch(
            "/api/v1/user/user-1",
            json={"name": "New Name", "role": "admin"},
            headers=AUTH_HEADER,
        )
        query, *params = mock_pool.fetchrow.call_args.args
        assert "role" not in query
        assert "admin" not in params

    def test_update_no_fields_returns_400(self, client, mock_pool):
        response = client.patch(
            "/api/v1/user/user-1",
            json={},
            headers=AUTH_HEADER,
        )
        assert response.status_code == 400

    def test_update_not_found_returns_404(self, client, mock_pool):
        mock_pool.fetchrow.return_value = None
        response = client.patch(
            "/api/v1/user/nonexistent",
            json={"name": "New Name"},
            headers=AUTH_HEADER,
        )
        assert response.status_code == 404


class TestGetLogoutInfo:
    def test_returns_decrypted_id_token(self, mock_pool, mock_jwt_validator):
        from fangorn.warden.api.routes.users import router as user_router

        encryption = MagicMock()
        encryption.decrypt = MagicMock(return_value="decrypted.jwt.token")

        app = FastAPI()
        app.include_router(user_router, prefix="/api/v1")
        app.state.db_pool = mock_pool
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.config = _config()
        app.state.token_encryption = encryption

        mock_pool.fetchrow.return_value = {"id_token": "encrypted-blob"}

        client = TestClient(app)
        response = client.get("/api/v1/user/user-1/logout", headers=AUTH_HEADER)
        assert response.status_code == 200
        assert response.json()["id_token"] == "decrypted.jwt.token"
        encryption.decrypt.assert_called_with("encrypted-blob")

    def test_returns_404_when_no_token(self, mock_pool, mock_jwt_validator):
        from fangorn.warden.api.routes.users import router as user_router

        app = FastAPI()
        app.include_router(user_router, prefix="/api/v1")
        app.state.db_pool = mock_pool
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.config = _config()
        app.state.token_encryption = None

        mock_pool.fetchrow.return_value = None

        client = TestClient(app)
        response = client.get("/api/v1/user/user-1/logout", headers=AUTH_HEADER)
        assert response.status_code == 404


class TestDeleteUser:
    def test_delete_returns_204(self, client, mock_pool):
        response = client.delete("/api/v1/user/user-1", headers=AUTH_HEADER)
        assert response.status_code == 204
        mock_pool.execute.assert_called_once()
