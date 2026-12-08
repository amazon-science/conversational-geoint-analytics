"""Tests for the token exchange endpoints (JWT exchange + session exchange)."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from fangorn.warden.api.routes.token_exchange import (
    MAX_SCOPES,
    SessionTokenExchangeRequest,
    TokenExchangeRequest,
    router,
)
from fangorn.warden.auth.exceptions import JWTValidationError
from fangorn.warden.auth.jwt_validator import JWTClaims
from fangorn.warden.auth.signing import TokenSigner
from fangorn.warden.models.workspace import (
    WorkspaceListResponse,
    WorkspaceMembership,
    WorkspaceSummary,
)


@pytest.fixture
def mock_jwt_validator():
    validator = MagicMock()
    validator.validate.return_value = JWTClaims(
        sub="service-account-fangorn-api",
        exp=9999999999,
        iss="http://keycloak/realms/fangorn",
    )

    async def _validate_async(token):
        return validator.validate(token)

    validator.validate_async = AsyncMock(side_effect=_validate_async)
    return validator


@pytest.fixture
def token_signer():
    return TokenSigner()


@pytest.fixture
def mock_workspace_store_default():
    """Default workspace store that allows all users as member."""
    store = MagicMock()
    store.get_user_role = AsyncMock(return_value="member")
    return store


@pytest.fixture
def app_with_mocks(mock_jwt_validator, token_signer, mock_workspace_store_default):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.jwt_validator = mock_jwt_validator
    app.state.jwks_ready = True
    app.state.token_signer = token_signer
    app.state.workspace_store = mock_workspace_store_default
    config = MagicMock()
    config.execution_token_ttl = 3600
    config.system_workspace_subject_prefixes = ["service-account-"]
    app.state.config = config
    return app


@pytest.fixture
def client(app_with_mocks):
    return TestClient(app_with_mocks)


class TestTokenExchange:
    def test_exchange_valid_jwt_returns_execution_token(self, client, token_signer):
        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service", "mlflow:read"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-identity-jwt"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["token_type"] == "Bearer"
        assert data["expires_in"] == 3600
        assert data["scope"] == "service mlflow:read"

        # Verify the returned token is valid
        claims = token_signer.verify(data["access_token"])
        assert claims["sub"] == "service-account-fangorn-api"
        assert claims["warden:workspace_id"] == "system"
        assert claims["warden:scopes"] == ["service", "mlflow:read"]

    def test_exchange_lower_case_bearer_is_accepted(self, client, mock_jwt_validator):
        """The auth scheme is case-insensitive (RFC 7235)."""
        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "bearer valid-identity-jwt"},
        )
        assert response.status_code == 200
        mock_jwt_validator.validate.assert_called_once_with("valid-identity-jwt")

    def test_exchange_bare_token_returns_401(self, client):
        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "valid-identity-jwt"},
        )
        assert response.status_code == 401

    def test_exchange_missing_auth_returns_401(self, client):
        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
        )
        assert response.status_code == 401

    def test_exchange_empty_bearer_returns_401(self, client):
        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer "},
        )
        assert response.status_code == 401

    def test_exchange_invalid_jwt_returns_403(self, client, mock_jwt_validator):
        mock_jwt_validator.validate.side_effect = JWTValidationError("Bad token")

        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer bad-token"},
        )
        assert response.status_code == 403

    def test_exchange_respects_requested_scopes(self, client, token_signer):
        response = client.post(
            "/api/v1/token/exchange",
            json={
                "scope": ["service", "read", "write"],
                "workspace_id": "ws-123",
            },
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        claims = token_signer.verify(response.json()["access_token"])
        assert claims["warden:scopes"] == [
            "service",
            "read",
            "write",
        ]

    def test_exchange_token_has_correct_ttl(self, client, token_signer):
        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        claims = token_signer.verify(response.json()["access_token"])
        assert claims["exp"] - claims["iat"] == 3600

    def test_exchange_includes_workspace_binding(self, client, token_signer):
        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "ws-custom"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        claims = token_signer.verify(response.json()["access_token"])
        assert claims["warden:workspace_id"] == "ws-custom"

    def test_exchange_no_signer_returns_503(self, mock_jwt_validator):
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        config = MagicMock()
        config.execution_token_ttl = 3600
        config.system_workspace_subject_prefixes = ["service-account-"]
        app.state.config = config
        # No token_signer
        client = TestClient(app)

        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 503

    def test_exchange_defaults(self, client, token_signer):
        """Default scope is ['service'] and default workspace is 'system'."""
        response = client.post(
            "/api/v1/token/exchange",
            json={},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        claims = token_signer.verify(response.json()["access_token"])
        assert claims["warden:scopes"] == ["service"]
        assert claims["warden:workspace_id"] == "system"


class TestTokenExchangeScopeCeiling:
    """Tests for workspace membership and scope ceiling enforcement."""

    @pytest.fixture
    def mock_workspace_store(self):
        store = MagicMock()
        store.get_user_role = AsyncMock(return_value="member")
        return store

    @pytest.fixture
    def app_with_store(self, mock_jwt_validator, token_signer, mock_workspace_store):
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.token_signer = token_signer
        app.state.workspace_store = mock_workspace_store
        config = MagicMock()
        config.execution_token_ttl = 86400
        config.system_workspace_subject_prefixes = ["service-account-"]
        app.state.config = config
        return app

    @pytest.fixture
    def client_with_store(self, app_with_store):
        return TestClient(app_with_store)

    def test_non_member_workspace_returns_403(
        self, client_with_store, mock_workspace_store
    ):
        mock_workspace_store.get_user_role.return_value = None

        response = client_with_store.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "ws-forbidden"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 403
        assert "Not a member" in response.json()["detail"]

    def test_system_workspace_skips_membership_check(
        self, client_with_store, mock_workspace_store, token_signer
    ):
        """system workspace skips membership check (principal prefix enforced separately)."""
        mock_workspace_store.get_user_role.return_value = None

        response = client_with_store.post(
            "/api/v1/token/exchange",
            json={"scope": ["service", "anything"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        mock_workspace_store.get_user_role.assert_not_called()

    def test_member_allowed_read_write_execute(
        self, client_with_store, mock_workspace_store, token_signer
    ):
        mock_workspace_store.get_user_role.return_value = "member"

        response = client_with_store.post(
            "/api/v1/token/exchange",
            json={
                "scope": ["service", "read", "write", "execute"],
                "workspace_id": "ws-team",
            },
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200

    def test_viewer_denied_write_scope(self, client_with_store, mock_workspace_store):
        mock_workspace_store.get_user_role.return_value = "viewer"

        response = client_with_store.post(
            "/api/v1/token/exchange",
            json={"scope": ["service", "write"], "workspace_id": "ws-team"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 403
        assert "write" in response.json()["detail"]

    @pytest.mark.parametrize(
        "scope", [["read", "write"], ["service", "read", "write", "execute"]]
    )
    def test_viewer_mixed_request_is_refused_not_narrowed(
        self, client_with_store, mock_workspace_store, scope
    ):
        """Only the browser's session exchange narrows; a service asking for
        more than the role allows gets no token at all."""
        mock_workspace_store.get_user_role.return_value = "viewer"

        response = client_with_store.post(
            "/api/v1/token/exchange",
            json={"scope": scope, "workspace_id": "ws-team"},
            headers={"Authorization": "Bearer valid-jwt"},
        )

        assert response.status_code == 403, response.text
        assert "write" in response.json()["detail"]

    def test_viewer_allowed_read_scope(
        self, client_with_store, mock_workspace_store, token_signer
    ):
        mock_workspace_store.get_user_role.return_value = "viewer"

        response = client_with_store.post(
            "/api/v1/token/exchange",
            json={"scope": ["service", "read"], "workspace_id": "ws-team"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200

    def test_service_scope_always_allowed(
        self, client_with_store, mock_workspace_store, token_signer
    ):
        """The 'service' scope is exempt from role-based ceiling."""
        mock_workspace_store.get_user_role.return_value = "viewer"

        response = client_with_store.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "ws-team"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200

    def test_member_denied_manage_scope(self, client_with_store, mock_workspace_store):
        mock_workspace_store.get_user_role.return_value = "member"

        response = client_with_store.post(
            "/api/v1/token/exchange",
            json={"scope": ["manage"], "workspace_id": "ws-team"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 403
        assert "manage" in response.json()["detail"]

    def test_owner_allowed_manage_scope(
        self, client_with_store, mock_workspace_store, token_signer
    ):
        mock_workspace_store.get_user_role.return_value = "owner"

        response = client_with_store.post(
            "/api/v1/token/exchange",
            json={"scope": ["service", "manage"], "workspace_id": "ws-team"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200

    def test_no_store_returns_503_for_non_system(
        self, mock_jwt_validator, token_signer
    ):
        """Without workspace_store, non-system exchange is denied (fail closed)."""
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.token_signer = token_signer
        config = MagicMock()
        config.execution_token_ttl = 3600
        config.restrict_exchange_to_services = False
        app.state.config = config
        # No workspace_store

        no_store_client = TestClient(app)
        response = no_store_client.post(
            "/api/v1/token/exchange",
            json={
                "scope": ["manage", "platform_admin"],
                "workspace_id": "ws-anything",
            },
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 503
        assert "Workspace service unavailable" in response.json()["detail"]

    def test_excess_scopes_listed_in_error(
        self, client_with_store, mock_workspace_store
    ):
        mock_workspace_store.get_user_role.return_value = "viewer"

        response = client_with_store.post(
            "/api/v1/token/exchange",
            json={
                "scope": ["write", "execute", "manage"],
                "workspace_id": "ws-team",
            },
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 403
        detail = response.json()["detail"]
        assert "execute" in detail
        assert "manage" in detail
        assert "write" in detail


class TestTokenExchangeTTLCap:
    """Tests for TTL cap enforcement in token exchange."""

    def test_ttl_is_one_hour(self, mock_jwt_validator, token_signer):
        """Config TTL above 14400 is capped to 14400."""
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.token_signer = token_signer
        config = MagicMock()
        config.execution_token_ttl = 86400
        config.system_workspace_subject_prefixes = ["service-account-"]
        app.state.config = config

        client = TestClient(app)
        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["expires_in"] == 14400
        claims = token_signer.verify(data["access_token"])
        assert claims["exp"] - claims["iat"] == 14400

    def test_ttl_below_cap_unchanged(self, mock_jwt_validator, token_signer):
        """Config TTL below 14400 is used as-is."""
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.token_signer = token_signer
        config = MagicMock()
        config.execution_token_ttl = 1800
        config.system_workspace_subject_prefixes = ["service-account-"]
        app.state.config = config

        client = TestClient(app)
        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["expires_in"] == 1800
        claims = token_signer.verify(data["access_token"])
        assert claims["exp"] - claims["iat"] == 1800


class TestSystemWorkspaceRestriction:
    """Tests for system workspace principal prefix restriction."""

    def test_non_service_account_rejected_by_caller_type_gating(
        self, mock_jwt_validator, token_signer
    ):
        """Non-service-account subject is rejected at caller-type gate."""
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user@example.com",
            exp=9999999999,
            iss="http://keycloak/realms/fangorn",
        )
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.token_signer = token_signer
        config = MagicMock()
        config.execution_token_ttl = 3600
        config.restrict_exchange_to_services = True
        config.system_workspace_subject_prefixes = ["service-account-"]
        app.state.config = config

        client = TestClient(app)
        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 403
        assert "/token/sessions" in response.json()["detail"]

    def test_non_service_account_scoped_to_read_when_gating_disabled(
        self, mock_jwt_validator, token_signer
    ):
        """With gating disabled, non-service-account gets read-only scope."""
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user@example.com",
            exp=9999999999,
            iss="http://keycloak/realms/fangorn",
        )
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.token_signer = token_signer
        config = MagicMock()
        config.execution_token_ttl = 3600
        config.restrict_exchange_to_services = False
        config.system_workspace_subject_prefixes = ["service-account-"]
        app.state.config = config

        client = TestClient(app)
        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        assert response.json()["scope"] == "read"

    def test_custom_prefix_config(self, mock_jwt_validator, token_signer):
        """Custom prefix list is respected."""
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="bot-ci-runner",
            exp=9999999999,
            iss="http://keycloak/realms/fangorn",
        )
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.token_signer = token_signer
        config = MagicMock()
        config.execution_token_ttl = 3600
        config.restrict_exchange_to_services = True
        config.system_workspace_subject_prefixes = ["service-account-", "bot-"]
        app.state.config = config

        client = TestClient(app)
        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "system"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200


class TestReadableWorkspacesRetired:
    """Token exchange no longer issues readable workspaces."""

    @pytest.fixture
    def mock_workspace_store(self):
        store = MagicMock()
        store.get_user_role = AsyncMock(return_value="member")
        store.get_user_memberships = AsyncMock(
            return_value=[
                WorkspaceMembership(
                    user_id="service-account-fangorn-api",
                    workspace_id="ws-private",
                    role="member",
                    joined_at=datetime.now(UTC),
                )
            ]
        )
        return store

    @pytest.fixture
    def app(self, mock_jwt_validator, token_signer, mock_workspace_store):
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.token_signer = token_signer
        app.state.workspace_store = mock_workspace_store
        config = MagicMock()
        config.execution_token_ttl = 3600
        config.system_workspace_subject_prefixes = ["service-account-"]
        app.state.config = config
        return app

    @pytest.fixture
    def client(self, app):
        return TestClient(app)

    def test_token_carries_no_readable_claim(
        self, client, token_signer, mock_workspace_store
    ):
        """A token reads only the workspace it is bound to."""
        response = client.post(
            "/api/v1/token/exchange",
            json={"scope": ["service"], "workspace_id": "ws-private"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        claims = token_signer.verify(response.json()["access_token"])
        assert "warden:readable_workspace_ids" not in claims
        mock_workspace_store.get_user_memberships.assert_not_called()

    def test_legacy_readable_ids_field_is_ignored(
        self, client, token_signer, mock_workspace_store
    ):
        """An older caller's readable list neither widens the token nor fails.

        Data crosses workspaces only by copy, so the field is not part
        of the request any more: a workspace the caller is not a member of is
        not refused (there is nothing to refuse) and is not signed into the
        token either.
        """
        response = client.post(
            "/api/v1/token/exchange",
            json={
                "scope": ["service"],
                "workspace_id": "ws-private",
                "readable_workspace_ids": ["ws-private", "ws-other-team"],
            },
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        claims = token_signer.verify(response.json()["access_token"])
        assert "warden:readable_workspace_ids" not in claims
        assert claims["warden:workspace_id"] == "ws-private"
        mock_workspace_store.get_user_memberships.assert_not_called()


class TestSessionExchange:
    """Tests for POST /api/v1/token/sessions."""

    @pytest.fixture
    def mock_session_validator(self):
        validator = MagicMock()
        validator.validate_cookie = AsyncMock(return_value="user-123")
        return validator

    @pytest.fixture
    def mock_workspace_store(self):
        store = MagicMock()
        store.get_user_role = AsyncMock(return_value="member")
        store.touch_workspace_access = AsyncMock()
        # Default: user already has a personal workspace, so the system path
        # does NOT auto-provision. Individual tests override the return value.
        store.list_workspaces_for_user = AsyncMock(
            return_value=WorkspaceListResponse(
                workspaces=[
                    WorkspaceSummary(
                        id="ws-existing",
                        name="Personal",
                        role="owner",
                        member_count=1,
                        created_at=datetime.now(UTC),
                    )
                ],
                total=1,
            )
        )
        store.create_workspace_with_owner = AsyncMock(return_value="ws-new-personal")
        store.ensure_personal_workspace = AsyncMock(return_value=("ws-existing", False))
        return store

    @pytest.fixture
    def session_app(self, mock_session_validator, mock_workspace_store):
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.session_validator = mock_session_validator
        app.state.workspace_store = mock_workspace_store
        app.state.token_signer = TokenSigner()
        config = MagicMock()
        config.execution_token_ttl = 3600
        app.state.config = config
        return app

    @pytest.fixture
    def session_client(self, session_app):
        return TestClient(session_app)

    def test_valid_session_returns_execution_token(self, session_client):
        response = session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-demo"},
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["token_type"] == "Bearer"
        assert data["expires_in"] == 3600
        assert data["scope"] == "user"
        assert data["access_token"]

    def test_returned_token_is_verifiable(self, session_app, session_client):
        response = session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-demo"},
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert response.status_code == 200
        token_signer = session_app.state.token_signer
        claims = token_signer.verify(response.json()["access_token"])
        assert claims["sub"] == "user-123"
        assert claims["warden:workspace_id"] == "ws-demo"
        assert claims["warden:scopes"] == ["user"]
        assert claims["iss"] == "warden"

    def test_custom_scopes(self, session_client, session_app):
        response = session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-demo", "scope": ["user", "read", "write"]},
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert response.status_code == 200
        claims = session_app.state.token_signer.verify(response.json()["access_token"])
        assert claims["warden:scopes"] == ["user", "read", "write"]

    @pytest.mark.parametrize(
        ("role", "granted"),
        [
            ("owner", ["user", "read", "write", "execute", "manage"]),
            ("member", ["user", "read", "write", "execute"]),
            ("viewer", ["user", "read"]),
        ],
    )
    def test_ui_session_scopes_are_trimmed_to_the_role(
        self, session_client, session_app, mock_workspace_store, role, granted
    ):
        """The UI asks for every workspace scope; only an owner keeps ``manage``.

        Saving a workspace skill needs ``manage``, so the browser's request
        includes it, and this trim is what keeps members and viewers without it.
        """
        mock_workspace_store.get_user_role.return_value = role
        response = session_client.post(
            "/api/v1/token/sessions",
            json={
                "workspace_id": "ws-demo",
                "scope": ["user", "read", "write", "execute", "manage"],
            },
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert response.status_code == 200
        claims = session_app.state.token_signer.verify(response.json()["access_token"])
        assert claims["warden:scopes"] == granted

    def test_no_cookie_returns_401(self, session_client):
        response = session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-demo"},
        )
        assert response.status_code == 401
        assert "No session cookie" in response.json()["detail"]

    def test_invalid_session_returns_401(self, session_client, mock_session_validator):
        mock_session_validator.validate_cookie.return_value = None
        response = session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-demo"},
            headers={"Cookie": "fangorn_session_token=expired.sig"},
        )
        assert response.status_code == 401
        assert "Invalid or expired" in response.json()["detail"]

    def test_session_store_failure_returns_503_not_401(
        self, session_client, mock_session_validator
    ):
        """A store failure is not an invalid session.

        This is the parity the MR is built on: /ext-authz answered 403 and
        /token/sessions answered 401 for the same condition. Both are now 503 —
        the user's session may well be valid, we just cannot tell.
        """
        from fangorn.warden.auth.session_validator import SessionStoreUnavailable

        mock_session_validator.validate_cookie.side_effect = SessionStoreUnavailable(
            "session store unreachable: ConnectionError"
        )

        response = session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-demo"},
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )

        assert response.status_code == 503
        assert "unavailable" in response.json()["detail"].lower()
        assert response.headers.get("Retry-After")

    def test_non_member_returns_403(self, session_client, mock_workspace_store):
        mock_workspace_store.get_user_role.return_value = None
        response = session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-forbidden"},
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert response.status_code == 403
        assert "Not a member" in response.json()["detail"]

    def test_former_public_workspace_refuses_non_member(
        self, session_client, mock_workspace_store
    ):
        """Opening another team's workspace is refused, even just to read it."""
        mock_workspace_store.get_user_role.return_value = None
        response = session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-other-team", "scope": ["user", "read"]},
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert response.status_code == 403, response.text
        assert "Not a member" in response.json()["detail"]

    def test_viewer_session_gets_the_read_part_of_what_it_asked(
        self, session_client, mock_workspace_store
    ):
        """The browser asks every workspace for user/read/write/execute, so a
        viewer gets the read part of that rather than no token."""
        mock_workspace_store.get_user_role.return_value = "viewer"
        response = session_client.post(
            "/api/v1/token/sessions",
            json={
                "workspace_id": "ws-demo",
                "scope": ["user", "read", "write", "execute"],
            },
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert response.status_code == 200
        assert response.json()["scope"].split() == ["user", "read"]

    def test_the_signed_token_carries_only_the_granted_scopes(
        self, session_client, mock_workspace_store, session_app
    ):
        mock_workspace_store.get_user_role.return_value = "viewer"
        response = session_client.post(
            "/api/v1/token/sessions",
            json={
                "workspace_id": "ws-demo",
                "scope": ["user", "read", "write", "execute"],
            },
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert response.status_code == 200, response.text
        claims = session_app.state.token_signer.verify(response.json()["access_token"])
        assert claims["warden:scopes"] == ["user", "read"]

    def test_non_member_asking_for_everything_is_refused(
        self, session_client, mock_workspace_store
    ):
        mock_workspace_store.get_user_role.return_value = None
        response = session_client.post(
            "/api/v1/token/sessions",
            json={
                "workspace_id": "ws-forbidden",
                "scope": ["user", "read", "write", "execute"],
            },
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert response.status_code == 403, response.text
        assert "Not a member" in response.json()["detail"]

    def test_viewer_session_asking_only_for_write_is_refused(
        self, session_client, mock_workspace_store
    ):
        mock_workspace_store.get_user_role.return_value = "viewer"
        response = session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-demo", "scope": ["write"]},
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert response.status_code == 403
        assert "write" in response.json()["detail"]

    def test_viewer_allowed_read_scope(
        self, session_client, mock_workspace_store, session_app
    ):
        mock_workspace_store.get_user_role.return_value = "viewer"
        response = session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-demo", "scope": ["user", "read"]},
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert response.status_code == 200

    def test_owner_allowed_manage_scope(
        self, session_client, mock_workspace_store, session_app
    ):
        mock_workspace_store.get_user_role.return_value = "owner"
        response = session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-demo", "scope": ["user", "manage"]},
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert response.status_code == 200

    def test_missing_workspace_id_returns_422(self, session_client):
        response = session_client.post(
            "/api/v1/token/sessions",
            json={},
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert response.status_code == 422

    def test_no_session_validator_returns_503(self):
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        client = TestClient(app)
        response = client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-demo"},
            headers={"Cookie": "fangorn_session_token=valid.sig"},
        )
        assert response.status_code == 503

    def test_no_token_signer_returns_503(
        self, mock_session_validator, mock_workspace_store
    ):
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.session_validator = mock_session_validator
        app.state.workspace_store = mock_workspace_store
        client = TestClient(app)
        response = client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-demo"},
            headers={"Cookie": "fangorn_session_token=valid.sig"},
        )
        assert response.status_code == 503

    def test_ttl_is_one_hour(self, mock_session_validator, mock_workspace_store):
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.session_validator = mock_session_validator
        app.state.workspace_store = mock_workspace_store
        app.state.token_signer = TokenSigner()
        config = MagicMock()
        config.execution_token_ttl = 86400
        app.state.config = config
        client = TestClient(app)
        response = client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-demo"},
            headers={"Cookie": "fangorn_session_token=valid.sig"},
        )
        assert response.status_code == 200
        assert response.json()["expires_in"] == 3600

    def test_ttl_below_cap_is_honoured(
        self, mock_session_validator, mock_workspace_store
    ):
        """A configured TTL shorter than the 1h cap must be used, not ignored.

        The cap is a ceiling, not a fixed value — the session path reads
        execution_token_ttl like _authorize_and_sign rather than hardcoding.
        """
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.session_validator = mock_session_validator
        app.state.workspace_store = mock_workspace_store
        app.state.token_signer = TokenSigner()
        config = MagicMock()
        config.execution_token_ttl = 900
        app.state.config = config
        client = TestClient(app)
        response = client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-demo"},
            headers={"Cookie": "fangorn_session_token=valid.sig"},
        )
        assert response.status_code == 200
        assert response.json()["expires_in"] == 900

    def test_missing_config_returns_503(
        self, mock_session_validator, mock_workspace_store
    ):
        """No config on app.state is an internal fault, not a client error."""
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.session_validator = mock_session_validator
        app.state.workspace_store = mock_workspace_store
        app.state.token_signer = TokenSigner()
        client = TestClient(app)
        response = client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-demo"},
            headers={"Cookie": "fangorn_session_token=valid.sig"},
        )
        assert response.status_code == 503

    def test_default_scope_is_user(self, session_client):
        response = session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-demo"},
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert response.status_code == 200
        assert response.json()["scope"] == "user"

    def test_touches_workspace_access(self, session_client, mock_workspace_store):
        session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-demo"},
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        mock_workspace_store.touch_workspace_access.assert_called_once_with(
            "ws-demo", "user-123"
        )

    def test_token_bound_to_requested_workspace(
        self, session_app, session_client, mock_workspace_store
    ):
        """Token issued for ws-A must NOT authorize access to ws-B.

        The execution token embeds warden:workspace_id from the exchange request.
        The authorize endpoint reads the workspace from the token — not the header.
        If the UI caches a token for ws-A and the user switches to ws-B, the
        cached token must be discarded and a fresh exchange made for ws-B.
        """
        mock_workspace_store.get_user_role.return_value = "owner"

        # Exchange for workspace A
        resp_a = session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-workspace-a"},
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert resp_a.status_code == 200
        token_a = resp_a.json()["access_token"]

        # Verify the token is bound to workspace A
        claims_a = session_app.state.token_signer.verify(token_a)
        assert claims_a["warden:workspace_id"] == "ws-workspace-a"

        # Exchange for workspace B
        resp_b = session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-workspace-b"},
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert resp_b.status_code == 200
        token_b = resp_b.json()["access_token"]

        # Token B is bound to workspace B — different from token A
        claims_b = session_app.state.token_signer.verify(token_b)
        assert claims_b["warden:workspace_id"] == "ws-workspace-b"
        assert token_a != token_b

    def test_system_no_personal_workspace_auto_provisions_owner_token(
        self, session_app, session_client, mock_workspace_store
    ):
        """system exchange with no personal workspace provisions one and
        returns an owner-scoped [read, write, execute] token bound to it."""
        mock_workspace_store.ensure_personal_workspace.return_value = (
            "ws-new-personal",
            True,
        )

        response = session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "system"},
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert response.status_code == 200
        mock_workspace_store.ensure_personal_workspace.assert_awaited_once_with(
            "user-123"
        )
        data = response.json()
        assert data["scope"] == "read write execute"
        claims = session_app.state.token_signer.verify(data["access_token"])
        assert claims["warden:workspace_id"] == "ws-new-personal"
        assert claims["warden:scopes"] == ["read", "write", "execute"]

    def test_system_existing_personal_workspace_returns_read_only(
        self, session_client, mock_workspace_store
    ):
        """system exchange with an existing personal workspace does NOT
        provision and returns a read-only discovery token."""
        # mock_workspace_store default already returns one personal workspace.
        response = session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "system"},
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert response.status_code == 200
        mock_workspace_store.ensure_personal_workspace.assert_awaited_once_with(
            "user-123"
        )
        assert response.json()["scope"] == "read"

    def test_session_token_carries_no_readable_claim(
        self, session_app, session_client, mock_workspace_store
    ):
        """A browser session reads only the workspace it is bound to."""
        response = session_client.post(
            "/api/v1/token/sessions",
            json={"workspace_id": "ws-private"},
            headers={"Cookie": "fangorn_session_token=valid-token.sig"},
        )
        assert response.status_code == 200
        claims = session_app.state.token_signer.verify(response.json()["access_token"])
        assert "warden:readable_workspace_ids" not in claims


def test_token_exchange_request_bounds_collections() -> None:
    """Token requests cap the scope list.

    Relocated from the deleted ``test_grant_models.py``: these bound
    ``TokenExchangeRequest``, which this MR does not touch and which is still in
    production use.
    """
    with pytest.raises(ValidationError):
        TokenExchangeRequest(scope=["read"] * (MAX_SCOPES + 1))


def test_token_request_defaults_are_not_shared() -> None:
    """Mutable scope defaults are isolated between request instances."""
    service_request = TokenExchangeRequest()
    session_request = SessionTokenExchangeRequest(workspace_id="workspace-1")
    service_request.scope.append("extra")
    session_request.scope.append("read")

    assert TokenExchangeRequest().scope == ["service"]
    assert SessionTokenExchangeRequest(workspace_id="workspace-1").scope == ["user"]
