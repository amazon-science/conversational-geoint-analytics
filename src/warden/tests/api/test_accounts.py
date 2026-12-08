"""Unit tests for Warden account CRUD API."""

import time
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from jwt import encode as jwt_encode

from fangorn.warden.api.routes.accounts import router
from fangorn.warden.auth.jwt_validator import JWTClaims, JWTValidator
from fangorn.warden.auth.role_mapper import RoleMapper

AUTH_HEADER = {"Authorization": "Bearer valid-service-token"}


def _account_row(
    id="acct-1",
    account_id="cognito-sub-123",
    provider_id="cognito",
    user_id="user-1",
):
    return {
        "id": id,
        "account_id": account_id,
        "provider_id": provider_id,
        "user_id": user_id,
        "access_token": "encrypted-access-token",
        "refresh_token": "encrypted-refresh-token",
        "id_token": None,
        "expires_at": datetime.now(UTC),
        "access_token_expires_at": datetime.now(UTC),
        "refresh_token_expires_at": None,
        "scope": "openid profile email",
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
    app.state.token_encryption = None
    return app


@pytest.fixture
def client(app):
    return TestClient(app)


class TestCreateAccount:
    def test_create_returns_201(self, client, mock_pool):
        mock_pool.fetchrow.return_value = _account_row()
        response = client.post(
            "/api/v1/account",
            json={
                "id": "acct-1",
                "account_id": "cognito-sub-123",
                "provider_id": "cognito",
                "user_id": "user-1",
                "access_token": "plaintext-token",
                "scope": "openid",
            },
            headers=AUTH_HEADER,
        )
        assert response.status_code == 201
        assert response.json()["provider_id"] == "cognito"

    def test_create_without_auth_returns_error(self, client):
        response = client.post(
            "/api/v1/account",
            json={"id": "a", "account_id": "b", "provider_id": "c", "user_id": "d"},
        )
        assert response.status_code in (401, 422)


class TestGetAccount:
    def test_get_returns_account(self, client, mock_pool):
        mock_pool.fetchrow.return_value = _account_row()
        response = client.get("/api/v1/account/acct-1", headers=AUTH_HEADER)
        assert response.status_code == 200
        assert response.json()["id"] == "acct-1"

    def test_get_not_found_returns_404(self, client, mock_pool):
        mock_pool.fetchrow.return_value = None
        response = client.get("/api/v1/account/nonexistent", headers=AUTH_HEADER)
        assert response.status_code == 404


class TestListAccounts:
    def test_list_by_user(self, client, mock_pool):
        mock_pool.fetch.return_value = [_account_row()]
        response = client.get("/api/v1/account?user_id=user-1", headers=AUTH_HEADER)
        assert response.status_code == 200
        assert response.json()["count"] == 1

    def test_list_by_provider(self, client, mock_pool):
        mock_pool.fetch.return_value = [_account_row()]
        response = client.get(
            "/api/v1/account?provider_id=cognito&account_id=cognito-sub-123",
            headers=AUTH_HEADER,
        )
        assert response.status_code == 200
        assert response.json()["count"] == 1


class TestUpdateAccount:
    def test_update_token_refresh(self, client, mock_pool):
        mock_pool.fetchrow.return_value = _account_row()
        response = client.patch(
            "/api/v1/account/acct-1",
            json={"access_token": "new-token"},
            headers=AUTH_HEADER,
        )
        assert response.status_code == 200

    def test_update_not_found_returns_404(self, client, mock_pool):
        mock_pool.fetchrow.return_value = None
        response = client.patch(
            "/api/v1/account/nonexistent",
            json={"access_token": "x"},
            headers=AUTH_HEADER,
        )
        assert response.status_code == 404


class TestDeleteAccount:
    def test_delete_returns_204(self, client, mock_pool):
        response = client.delete("/api/v1/account/acct-1", headers=AUTH_HEADER)
        assert response.status_code == 204

    def test_delete_by_user(self, client, mock_pool):
        response = client.delete("/api/v1/account?user_id=user-1", headers=AUTH_HEADER)
        assert response.status_code == 204


class TestRoleResolution:
    """POST /account resolves a platform role only from a JWKS-verified id_token
    written by a service principal (the UI's Better-Auth backend). Covers the
    legitimate positive path that the integration suite cannot (it can't mint a
    real signed token) and both #857 defenses in isolation.
    """

    @pytest.fixture
    def rsa_key(self):
        return rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def _sign(self, key, claims: dict) -> str:
        payload = {
            "exp": int(time.time()) + 3600,
            "iss": "https://keycloak/realms/fangorn",
            **claims,
        }
        pem = key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        return jwt_encode(payload, pem, algorithm="RS256")

    def _make_app(self, rsa_key, mock_pool, *, caller_claims):
        # A real JWTValidator whose JWKS returns our test public key, so the
        # written id_token is verified for real. The caller's own identity
        # (service principal vs interactive user) is injected via validate_async;
        # verify_raw_async stays the real method, exercising signature checks.
        signing_key = MagicMock()
        signing_key.key = rsa_key.public_key()
        jwks = MagicMock()
        jwks.get_signing_key_from_jwt.return_value = signing_key
        with patch("fangorn.warden.auth.jwt_validator.PyJWKClient", return_value=jwks):
            validator = JWTValidator(
                jwks_url="https://keycloak/jwks",
                issuer="https://keycloak/realms/fangorn",
            )
        validator.validate_async = AsyncMock(return_value=caller_claims)

        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.db_pool = mock_pool
        app.state.jwt_validator = validator
        app.state.jwks_ready = True
        app.state.token_encryption = None
        app.state.role_mapper = RoleMapper()
        config = MagicMock()
        config.system_workspace_subject_prefixes = ["service-account-"]
        config.identity_store_principals = ["service-account-fangorn-ui"]
        app.state.config = config
        return app

    def _role_updates(self, mock_pool):
        return [
            c
            for c in mock_pool.execute.call_args_list
            if "UPDATE users SET role" in c.args[0]
        ]

    def _post_account(self, app, id_token: str):
        return TestClient(app).post(
            "/api/v1/account",
            json={
                "id": "acct-1",
                "account_id": "kc-sub",
                "provider_id": "keycloak",
                "user_id": "user-1",
                "id_token": id_token,
            },
            headers=AUTH_HEADER,
        )

    def test_service_principal_signed_admin_token_promotes(self, rsa_key, mock_pool):
        """Service principal + real signed admin id_token → user promoted."""
        caller = JWTClaims(
            sub="service-account-fangorn-ui",
            exp=9999999999,
            iss="https://keycloak/realms/fangorn",
        )
        app = self._make_app(rsa_key, mock_pool, caller_claims=caller)
        mock_pool.fetchrow.return_value = _account_row(user_id="user-1")

        id_token = self._sign(
            rsa_key,
            {"sub": "user-1", "email": "u@x.com", "realm_access": {"roles": ["admin"]}},
        )
        resp = self._post_account(app, id_token)

        assert resp.status_code == 201
        updates = self._role_updates(mock_pool)
        assert updates, "expected a role UPDATE for a verified admin id_token"
        assert updates[0].args[1] == "admin"
        assert updates[0].args[2] == "user-1"

    def test_interactive_caller_is_refused(self, rsa_key, mock_pool):
        """Even with a validly-signed admin token, an interactive CALLER (has
        email) rather than the service principal is refused outright."""
        caller = JWTClaims(
            sub="alice",
            exp=9999999999,
            iss="https://keycloak/realms/fangorn",
            email="alice@example.com",
        )
        app = self._make_app(rsa_key, mock_pool, caller_claims=caller)
        mock_pool.fetchrow.return_value = _account_row(user_id="user-1")

        id_token = self._sign(
            rsa_key,
            {"sub": "user-1", "email": "u@x.com", "realm_access": {"roles": ["admin"]}},
        )
        resp = self._post_account(app, id_token)

        assert resp.status_code == 403
        mock_pool.fetchrow.assert_not_called()
        assert not self._role_updates(mock_pool), (
            "a non-service caller must not reach the role write"
        )

    def test_service_principal_forged_token_does_not_promote(self, rsa_key, mock_pool):
        """Service principal + forged token (signed with a non-JWKS key) →
        signature verification fails, role write is skipped."""
        caller = JWTClaims(
            sub="service-account-fangorn-ui",
            exp=9999999999,
            iss="https://keycloak/realms/fangorn",
        )
        app = self._make_app(rsa_key, mock_pool, caller_claims=caller)
        mock_pool.fetchrow.return_value = _account_row(user_id="user-1")

        forged_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        id_token = self._sign(
            forged_key,
            {"sub": "user-1", "email": "u@x.com", "realm_access": {"roles": ["admin"]}},
        )
        resp = self._post_account(app, id_token)

        assert resp.status_code == 201
        assert not self._role_updates(mock_pool), (
            "a forged id_token must fail verification and skip the role write"
        )


class TestEncryption:
    def test_create_encrypts_tokens_before_storage(self, mock_pool, mock_jwt_validator):
        encryption = MagicMock()
        encryption.encrypt = MagicMock(side_effect=lambda x: f"ENC({x})")

        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.db_pool = mock_pool
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.config = _config()
        app.state.token_encryption = encryption

        mock_pool.fetchrow.return_value = _account_row()

        client = TestClient(app)
        response = client.post(
            "/api/v1/account",
            json={
                "id": "acct-1",
                "account_id": "sub",
                "provider_id": "cognito",
                "user_id": "user-1",
                "access_token": "my-token",
            },
            headers=AUTH_HEADER,
        )
        assert response.status_code == 201
        encryption.encrypt.assert_called_with("my-token")
        # Tokens are NOT returned in the response (write-only)
        assert "access_token" not in response.json()
