"""Tests for caller-type gating on POST /token/exchange.

Validates that the token exchange endpoint restricts access to service
principals when restrict_exchange_to_services=True.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.warden.api.routes.token_exchange import router
from fangorn.warden.auth.jwt_validator import JWTClaims
from fangorn.warden.auth.signing import TokenSigner


@pytest.fixture
def token_signer():
    return TokenSigner()


@pytest.fixture
def mock_jwt_validator():
    validator = MagicMock()

    async def _validate_async(token):
        return validator.validate(token)

    validator.validate_async = AsyncMock(side_effect=_validate_async)
    return validator


def _make_app(mock_jwt_validator, token_signer, *, restrict=True, prefixes=None):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.jwt_validator = mock_jwt_validator
    app.state.jwks_ready = True
    app.state.token_signer = token_signer
    store = MagicMock()
    store.get_user_role = AsyncMock(return_value="member")
    app.state.workspace_store = store
    config = MagicMock()
    config.execution_token_ttl = 3600
    config.restrict_exchange_to_services = restrict
    config.system_workspace_subject_prefixes = prefixes or ["service-account-"]
    app.state.config = config
    return app


class TestCallerTypeGating:
    """When restrict_exchange_to_services=True, non-service principals are rejected."""

    def test_service_account_subject_allowed(self, mock_jwt_validator, token_signer):
        """Service account with matching prefix succeeds."""
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="service-account-fangorn-api",
            exp=9999999999,
            iss="http://keycloak/realms/fangorn",
        )
        app = _make_app(mock_jwt_validator, token_signer, restrict=True)
        client = TestClient(app)

        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200

    def test_interactive_user_rejected(self, mock_jwt_validator, token_signer):
        """Interactive user (no service prefix) gets 403."""
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user@example.com",
            exp=9999999999,
            iss="http://keycloak/realms/fangorn",
        )
        app = _make_app(mock_jwt_validator, token_signer, restrict=True)
        client = TestClient(app)

        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 403
        assert "/token/sessions" in response.json()["detail"]

    def test_cognito_machine_client_allowed(self, mock_jwt_validator, token_signer):
        """Cognito client_credentials token (the client is the subject) is allowed."""
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="machine-client-id",
            exp=9999999999,
            iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc",
            client_id="machine-client-id",
        )
        app = _make_app(mock_jwt_validator, token_signer, restrict=True)
        client = TestClient(app)

        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200

    def test_cognito_user_access_token_rejected(self, mock_jwt_validator, token_signer):
        """A Cognito user's access token has a client_id and no email, but its
        subject is the user, not the client: it is not a service principal."""
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="a1b2c3d4-uuid-cognito",
            exp=9999999999,
            iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc",
            client_id="user-pool-client-id",
            token_use="access",
        )
        app = _make_app(mock_jwt_validator, token_signer, restrict=True)
        client = TestClient(app)

        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 403

    def test_cognito_user_with_email_rejected(self, mock_jwt_validator, token_signer):
        """Cognito user token (has email) is rejected."""
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="a1b2c3d4-uuid-cognito",
            exp=9999999999,
            iss="https://cognito-idp.us-east-1.amazonaws.com/us-east-1_abc",
            client_id="user-pool-client-id",
            email="user@example.com",
        )
        app = _make_app(mock_jwt_validator, token_signer, restrict=True)
        client = TestClient(app)

        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 403

    def test_keycloak_preferred_username_matches_prefix(
        self, mock_jwt_validator, token_signer
    ):
        """Keycloak service account with preferred_username matching prefix succeeds."""
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="some-uuid",
            exp=9999999999,
            iss="http://keycloak/realms/fangorn",
            preferred_username="service-account-my-service",
        )
        app = _make_app(mock_jwt_validator, token_signer, restrict=True)
        client = TestClient(app)

        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200

    def test_azp_matches_prefix(self, mock_jwt_validator, token_signer):
        """azp claim matching prefix is accepted."""
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="some-uuid",
            exp=9999999999,
            iss="http://keycloak/realms/fangorn",
            azp="service-account-another-svc",
        )
        app = _make_app(mock_jwt_validator, token_signer, restrict=True)
        client = TestClient(app)

        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200

    def test_custom_prefix_list(self, mock_jwt_validator, token_signer):
        """Custom prefix list allows non-default service accounts."""
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="bot-ci-runner",
            exp=9999999999,
            iss="http://keycloak/realms/fangorn",
        )
        app = _make_app(
            mock_jwt_validator,
            token_signer,
            restrict=True,
            prefixes=["service-account-", "bot-"],
        )
        client = TestClient(app)

        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200


class TestCallerTypeGatingDisabled:
    """When restrict_exchange_to_services=False, all principals are allowed."""

    def test_interactive_user_allowed_when_disabled(
        self, mock_jwt_validator, token_signer
    ):
        """Interactive user passes when gating is disabled."""
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user@example.com",
            exp=9999999999,
            iss="http://keycloak/realms/fangorn",
        )
        app = _make_app(mock_jwt_validator, token_signer, restrict=False)
        client = TestClient(app)

        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
