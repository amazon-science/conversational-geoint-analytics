"""Tests for /api/v1/ext-authz endpoint (Envoy Gateway ext_authz).

Tests verify the HTTP external authorization protocol:
- No token → 403
- Invalid token → 403
- Valid JWT → 200 with identity headers
- Valid execution token → 200 with identity headers
- Empty bearer → 403
- jwt_validator not initialized → 503 + Retry-After (cannot tell, not denied)
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.warden.api.routes.ext_authz import router
from fangorn.warden.auth.exceptions import JWKSFetchError, JWTValidationError
from fangorn.warden.auth.jwt_validator import JWTClaims
from fangorn.warden.auth.signing import TokenSigner


@pytest.fixture
def mock_jwt_validator():
    """Create a mock JWT validator with async validate support."""
    mock = MagicMock()

    # validate_async is awaited in the route handler — must be AsyncMock.
    # Wire it to delegate to the sync validate mock so tests can set
    # return_value/side_effect on mock.validate as before.
    async def _validate_async(token):
        return mock.validate(token)

    mock.validate_async = AsyncMock(side_effect=_validate_async)
    return mock


@pytest.fixture
def token_signer():
    """Create a real token signer for execution token tests."""
    return TokenSigner()


@pytest.fixture
def mock_workspace_store_default():
    """Create a default workspace store that allows all users (has memberships)."""
    from unittest.mock import AsyncMock

    store = MagicMock()
    store.get_user_memberships = AsyncMock(
        return_value=[{"workspace_id": "ws-default"}]
    )
    return store


@pytest.fixture
def app_with_mocks(mock_jwt_validator, token_signer, mock_workspace_store_default):
    """Create a test app with mocked dependencies."""
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.jwt_validator = mock_jwt_validator
    app.state.jwks_ready = True
    app.state.token_signer = token_signer
    app.state.workspace_store = mock_workspace_store_default
    return app


@pytest.fixture
def client(app_with_mocks):
    """Create a test client."""
    return TestClient(app_with_mocks)


class TestExtAuthzNoToken:
    """Tests for requests without valid Bearer tokens."""

    def test_no_auth_header_returns_403(self, client):
        response = client.get("/api/v1/ext-authz")
        assert response.status_code == 403
        assert "Authorization required" in response.json()["error"]

    def test_non_bearer_auth_returns_403(self, client):
        response = client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": "Basic dXNlcjpwYXNz"},
        )
        assert response.status_code == 403

    def test_empty_bearer_returns_403(self, client):
        response = client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": "Bearer "},
        )
        assert response.status_code == 403


class TestExtAuthzJWT:
    """Tests for JWT (Keycloak/Cognito) token validation."""

    def test_valid_jwt_returns_200_with_identity_headers(
        self, client, mock_jwt_validator
    ):
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )

        response = client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": "Bearer valid-jwt"},
        )

        assert response.status_code == 200
        assert response.headers["X-Fangorn-User-Id"] == "user-123"
        assert response.headers["X-Fangorn-User-Email"] == "user-123"
        assert response.headers["X-WEBAUTH-USER"] == "user-123"

    def test_lower_case_bearer_is_accepted(self, client, mock_jwt_validator):
        """The auth scheme is case-insensitive (RFC 7235)."""
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )

        response = client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": "bearer valid-jwt"},
        )

        assert response.status_code == 200
        mock_jwt_validator.validate.assert_called_once_with("valid-jwt")

    def test_invalid_jwt_returns_403(self, client, mock_jwt_validator):
        mock_jwt_validator.validate.side_effect = JWTValidationError("Bad token")

        response = client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": "Bearer bad-jwt"},
        )

        assert response.status_code == 403
        assert "Invalid or expired token" in response.json()["error"]

    def test_expired_jwt_returns_403(self, client, mock_jwt_validator):
        mock_jwt_validator.validate.side_effect = JWTValidationError("Token expired")

        response = client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": "Bearer expired-jwt"},
        )

        assert response.status_code == 403

    def test_jwks_fetch_error_returns_retryable_503_not_403(
        self, client, mock_jwt_validator
    ):
        """A transient JWKS outage must fail OPEN to a retryable 503, not deny.

        This is the fail-closed-vs-retryable distinction: if the identity
        provider's JWKS endpoint is briefly unreachable we must NOT return 403
        (which clients treat as "your token is bad" and stop retrying) — we
        return 503 with Retry-After so Envoy/clients retry. Regressing this to
        403 would lock every user out on any JWKS blip.
        """
        mock_jwt_validator.validate.side_effect = JWKSFetchError(
            "JWKS endpoint unreachable"
        )

        response = client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": "Bearer valid-but-jwks-down"},
        )

        # 503 (not 403): a JWKS blip must be retryable, never a hard deny.
        assert response.status_code == 503
        assert "temporarily unavailable" in response.json()["error"]
        assert response.headers["Retry-After"] == str(TIMEOUTS.retry_after_dependency)

    def test_jwks_not_ready_returns_retryable_503(self, mock_jwt_validator):
        """Before JWKS has loaded at startup, valid tokens get 503 (not 403).

        ``jwks_ready`` is False until the validator finishes its first JWKS
        fetch. During that window a real token cannot be verified yet — denying
        with 403 would be wrong (the token is fine), so we return a retryable
        503 with Retry-After.
        """
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = False  # startup not complete
        app.state.token_signer = None
        app.state.workspace_store = MagicMock()
        not_ready_client = TestClient(app)

        response = not_ready_client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": "Bearer valid-jwt-too-early"},
        )

        assert response.status_code == 503
        assert "not ready" in response.json()["error"]
        assert response.headers["Retry-After"] == str(TIMEOUTS.retry_after_transient)


class TestExtAuthzExecutionToken:
    """Tests for Warden execution token validation."""

    def test_valid_execution_token_returns_200(self, client, token_signer):
        exec_token = token_signer.sign(
            subject="service:roots-mlops-training",
            workspace_id="system",
            scopes=["service"],
        )

        response = client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 200
        assert response.headers["X-Fangorn-User-Id"] == "service:roots-mlops-training"
        assert response.headers["X-WEBAUTH-USER"] == "service:roots-mlops-training"

    def test_expired_execution_token_falls_through_to_jwt(
        self, client, token_signer, mock_jwt_validator
    ):
        expired_token = token_signer.sign(
            subject="svc",
            workspace_id="system",
            scopes=["service"],
            ttl_seconds=-1,
        )
        mock_jwt_validator.validate.side_effect = JWTValidationError("Bad token")

        response = client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": f"Bearer {expired_token}"},
        )

        # Falls through to JWT path, which also fails
        assert response.status_code == 403


class TestExtAuthzMissingDependencies:
    """Tests when app state dependencies are not initialized."""

    def test_no_jwt_validator_returns_retryable_503_not_403(self):
        """A missing dependency is "we cannot tell", never a denial.

        A 403 here makes Envoy log the browser out and counts as a deny.
        """
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        # No jwt_validator or token_signer set
        client = TestClient(app)

        with patch(
            "fangorn.warden.api.routes.ext_authz.record_ext_authz_decision"
        ) as record:
            response = client.get(
                "/api/v1/ext-authz",
                headers={"Authorization": "Bearer some-token"},
            )

        assert response.status_code == 503
        assert response.headers["Retry-After"] == str(TIMEOUTS.retry_after_dependency)
        assert [call.args for call in record.call_args_list] == [("error", "jwt")]

    def test_no_token_signer_falls_through_to_jwt(self, mock_jwt_validator):
        from unittest.mock import AsyncMock

        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        store = MagicMock()
        store.get_user_memberships = AsyncMock(return_value=[{"workspace_id": "ws-1"}])
        app.state.workspace_store = store
        # No token_signer set

        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-456",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )

        client = TestClient(app)
        response = client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": "Bearer valid-jwt"},
        )

        assert response.status_code == 200
        assert response.headers["X-Fangorn-User-Id"] == "user-456"


class TestExtAuthzSubPath:
    """Envoy appends the original request path after the ext_authz prefix."""

    def test_subpath_still_validates(self, client, mock_jwt_validator):
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )

        response = client.get(
            "/api/v1/ext-authz/mlflow/api/2.0/mlflow/experiments/search",
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        assert response.headers["X-Fangorn-User-Id"] == "user-123"

    def test_subpath_no_token_returns_403(self, client):
        response = client.get("/api/v1/ext-authz/grafana/api/health")
        assert response.status_code == 403


class TestExtAuthzHTTPMethods:
    """Tests that all HTTP methods are accepted."""

    def test_post_accepted(self, client, mock_jwt_validator):
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )

        response = client.post(
            "/api/v1/ext-authz",
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200

    def test_put_accepted(self, client, mock_jwt_validator):
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )

        response = client.put(
            "/api/v1/ext-authz",
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200


class TestExtAuthzMembershipCheck:
    """Tests for workspace membership gating in ext_authz."""

    @pytest.fixture
    def mock_workspace_store(self):
        """Create a mock workspace store with async get_user_memberships."""
        from unittest.mock import AsyncMock

        store = MagicMock()
        store.get_user_memberships = AsyncMock(return_value=[{"workspace_id": "ws-1"}])
        return store

    @pytest.fixture
    def app_with_membership(
        self, mock_jwt_validator, token_signer, mock_workspace_store
    ):
        """Create a test app with workspace_store on app.state."""
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.token_signer = token_signer
        app.state.workspace_store = mock_workspace_store
        return app

    @pytest.fixture
    def membership_client(self, app_with_membership):
        """Create a test client for membership tests."""
        return TestClient(app_with_membership)

    def test_user_with_membership_returns_200(
        self, membership_client, mock_jwt_validator, mock_workspace_store
    ):
        """JWT user with at least one workspace membership gets 200."""
        from unittest.mock import AsyncMock

        mock_workspace_store.get_user_memberships = AsyncMock(
            return_value=[{"workspace_id": "ws-1"}]
        )
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-with-ws",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )

        response = membership_client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": "Bearer valid-jwt"},
        )

        assert response.status_code == 200
        assert response.headers["X-Fangorn-User-Id"] == "user-with-ws"

    def test_user_without_membership_returns_403(
        self, membership_client, mock_jwt_validator, mock_workspace_store
    ):
        """JWT user with no workspace memberships gets 403."""
        from unittest.mock import AsyncMock

        mock_workspace_store.get_user_memberships = AsyncMock(return_value=[])
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-no-ws",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )

        response = membership_client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": "Bearer valid-jwt"},
        )

        assert response.status_code == 403
        assert "No platform access" in response.json()["error"]

    def test_workspace_store_error_fails_closed_with_503(
        self, membership_client, mock_jwt_validator, mock_workspace_store
    ):
        """A DB error fails closed, but as 503 — not 403.

        Still no access, but "we cannot tell" is not "you have no access". Returning
        403 made Envoy show the browser a logout during a Postgres blip, and made
        the deny metric count outages as refusals.
        """
        from unittest.mock import AsyncMock

        mock_workspace_store.get_user_memberships = AsyncMock(
            side_effect=Exception("Database connection failed")
        )
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-db-err",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )

        response = membership_client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": "Bearer valid-jwt"},
        )

        assert response.status_code == 503
        assert "unavailable" in response.json()["error"].lower()

    def test_workspace_store_missing_returns_503(
        self, mock_jwt_validator, token_signer
    ):
        """No workspace_store on app.state should deny (fail closed)."""
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.token_signer = token_signer
        # No workspace_store set

        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-no-store",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )

        no_store_client = TestClient(app)
        response = no_store_client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": "Bearer valid-jwt"},
        )

        # A missing store is a dependency failure, not a refusal — 503.
        assert response.status_code == 503
        assert "unavailable" in response.json()["error"].lower()

    @pytest.fixture
    def cookie_app(self, mock_workspace_store):
        """An app whose only auth path is the session cookie."""
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwks_ready = True
        app.state.workspace_store = mock_workspace_store
        app.state.session_validator = MagicMock()
        app.state.session_validator.validate_cookie = AsyncMock(
            return_value="user-cookie"
        )
        return app

    def test_session_cookie_allow_returns_200_and_audits(self, cookie_app):
        """The session-cookie happy path, including its new audit write."""
        audit_store = MagicMock()
        cookie_app.state.audit_store = audit_store

        response = TestClient(cookie_app).get(
            "/api/v1/ext-authz",
            headers={"Cookie": "fangorn_session_token=valid.sig"},
        )

        assert response.status_code == 200
        assert response.headers["X-Fangorn-User-Id"] == "user-cookie"
        audit_store.record_decision_background.assert_called_once()
        kwargs = audit_store.record_decision_background.call_args.kwargs
        assert kwargs["decision"] == "allowed"
        assert kwargs["metadata"]["method"] == "session_cookie"

    def test_session_store_failure_returns_503_not_403(self, cookie_app):
        """A session-store failure must not read as "you are logged out".

        Returning 403 here made Envoy show the browser a logout during a Postgres
        blip, for a session that may well be valid. The bearer/workspace-store
        equivalent already had a test; this branch did not.
        """
        from fangorn.warden.auth.session_validator import SessionStoreUnavailable

        cookie_app.state.session_validator.validate_cookie = AsyncMock(
            side_effect=SessionStoreUnavailable("session store unreachable")
        )

        response = TestClient(cookie_app).get(
            "/api/v1/ext-authz",
            headers={"Cookie": "fangorn_session_token=valid.sig"},
        )

        assert response.status_code == 503
        assert "unavailable" in response.json()["error"].lower()
        assert response.headers.get("Retry-After")

    def test_allow_writes_an_audit_record(
        self, membership_client, mock_jwt_validator, mock_workspace_store
    ):
        """/ext-authz was the one authorization path that audited nothing.

        It guards MLflow and Grafana. There is no workspace or action to record —
        those tools are not workspace-scoped — but who was let through to what is
        still the difference between an audited and an unaudited door.
        """

        audit_store = MagicMock()
        membership_client.app.state.audit_store = audit_store

        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-audited",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )

        response = membership_client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": "Bearer valid-jwt"},
        )

        assert response.status_code == 200
        audit_store.record_decision_background.assert_called_once()
        kwargs = audit_store.record_decision_background.call_args.kwargs
        assert kwargs["principal_id"] == "user-audited"
        assert kwargs["decision"] == "allowed"

    def test_deny_writes_an_audit_record(
        self, membership_client, mock_jwt_validator, mock_workspace_store
    ):
        """A refusal must be auditable too, not just a success."""
        from unittest.mock import AsyncMock

        audit_store = MagicMock()
        membership_client.app.state.audit_store = audit_store
        mock_workspace_store.get_user_memberships = AsyncMock(return_value=[])

        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-no-access",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )

        response = membership_client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": "Bearer valid-jwt"},
        )

        assert response.status_code == 403
        audit_store.record_decision_background.assert_called_once()
        kwargs = audit_store.record_decision_background.call_args.kwargs
        assert kwargs["decision"] == "denied"

    def test_execution_token_with_membership_returns_200(
        self, membership_client, token_signer, mock_workspace_store
    ):
        """Execution token user with membership gets 200."""
        from unittest.mock import AsyncMock

        mock_workspace_store.get_user_memberships = AsyncMock(
            return_value=[{"workspace_id": "ws-1"}]
        )
        exec_token = token_signer.sign(
            subject="service:roots-mlops-training",
            workspace_id="system",
            scopes=["service"],
        )

        response = membership_client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 200

    def test_system_workspace_token_skips_membership_check(
        self, membership_client, token_signer, mock_workspace_store
    ):
        """System workspace execution tokens skip membership check."""
        from unittest.mock import AsyncMock

        mock_workspace_store.get_user_memberships = AsyncMock(return_value=[])
        exec_token = token_signer.sign(
            subject="service:no-ws",
            workspace_id="system",
            scopes=["service"],
        )

        response = membership_client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 200

    def test_non_system_token_without_membership_returns_403(
        self, membership_client, token_signer, mock_workspace_store
    ):
        """Non-system workspace execution token without membership gets 403."""
        from unittest.mock import AsyncMock

        mock_workspace_store.get_user_memberships = AsyncMock(return_value=[])
        exec_token = token_signer.sign(
            subject="user:no-ws",
            workspace_id="ws-test-123",
            scopes=["read"],
        )

        response = membership_client.get(
            "/api/v1/ext-authz",
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 403
        assert "No platform access" in response.json()["error"]


class TestExtAuthzPlatformAdminPath:
    """The /platform-admin suffix requires the platform-admin role.

    The Grafana SecurityPolicy points at /api/v1/ext-authz/platform-admin;
    Envoy appends the original request path, so requests arrive as
    /api/v1/ext-authz/platform-admin/grafana/... . The plain path stays
    authenticate-only. On this suffix the workspace-membership check is
    skipped: platform authority is platform-wide, so an admin with zero
    memberships still passes.
    """

    ADMIN_PATH = "/api/v1/ext-authz/platform-admin/grafana/"

    @pytest.fixture
    def store(self):
        """Workspace store with both membership and platform-role reads."""
        store = MagicMock()
        store.get_user_memberships = AsyncMock(return_value=[])
        store.get_platform_role = AsyncMock(return_value="admin")
        return store

    @pytest.fixture
    def app(self, mock_jwt_validator, token_signer, store):
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.token_signer = token_signer
        app.state.workspace_store = store
        app.state.session_validator = MagicMock()
        app.state.session_validator.validate_cookie = AsyncMock(
            return_value="user-cookie"
        )
        return app

    @pytest.fixture
    def client(self, app):
        return TestClient(app)

    def test_admin_session_cookie_returns_200_with_identity_headers(
        self, client, store
    ):
        store.get_platform_role = AsyncMock(return_value="admin")

        response = client.get(
            self.ADMIN_PATH,
            headers={"Cookie": "fangorn_session_token=valid.sig"},
        )

        assert response.status_code == 200
        assert response.headers["X-Fangorn-User-Id"] == "user-cookie"

    @pytest.mark.parametrize("stored_role", ["user", None])
    def test_non_admin_session_cookie_returns_403_and_audits(
        self, app, client, store, stored_role
    ):
        audit_store = MagicMock()
        app.state.audit_store = audit_store
        store.get_platform_role = AsyncMock(return_value=stored_role)

        response = client.get(
            self.ADMIN_PATH,
            headers={"Cookie": "fangorn_session_token=valid.sig"},
        )

        assert response.status_code == 403
        assert "Platform administrator role required" in response.json()["error"]
        audit_store.record_decision_background.assert_called_once()
        kwargs = audit_store.record_decision_background.call_args.kwargs
        assert kwargs["decision"] == "denied"
        assert kwargs["reason"] == (
            "Platform admin required: principal is not a platform admin"
        )

    def test_delegated_token_audits_a_reason_distinct_from_not_an_admin(
        self, app, client, store, token_signer
    ):
        """The two refusals must be tellable apart in the audit trail."""
        audit_store = MagicMock()
        app.state.audit_store = audit_store
        store.get_platform_role = AsyncMock(return_value="admin")
        exec_token = token_signer.sign(
            subject="user-admin",
            workspace_id="ws-1",
            scopes=["read"],
            interactive=True,
            delegate_id="agent-1",
        )

        response = client.get(
            self.ADMIN_PATH,
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 403
        kwargs = audit_store.record_decision_background.call_args.kwargs
        assert kwargs["reason"] == (
            "Platform admin required: token is not an interactive session"
        )

    def test_interactive_execution_token_with_stored_admin_returns_200(
        self, client, token_signer, store
    ):
        store.get_platform_role = AsyncMock(return_value="admin")
        exec_token = token_signer.sign(
            subject="user-admin",
            workspace_id="ws-1",
            scopes=["read"],
            interactive=True,
        )

        response = client.get(
            self.ADMIN_PATH,
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 200
        assert response.headers["X-Fangorn-User-Id"] == "user-admin"

    def test_delegated_execution_token_returns_403_despite_stored_admin(
        self, client, token_signer, store
    ):
        """Eligibility, not role: a delegate never carries platform authority."""
        store.get_platform_role = AsyncMock(return_value="admin")
        exec_token = token_signer.sign(
            subject="user-admin",
            workspace_id="ws-1",
            scopes=["read"],
            interactive=True,
            delegate_id="agent-1",
        )

        response = client.get(
            self.ADMIN_PATH,
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 403
        assert "Platform administrator role required" in response.json()["error"]

    def test_system_service_token_returns_403(self, client, token_signer, store):
        """The system-token membership skip does not bypass the admin gate."""
        store.get_platform_role = AsyncMock(return_value="admin")
        exec_token = token_signer.sign(
            subject="service:roots-mlops-training",
            workspace_id="system",
            scopes=["service"],
        )

        response = client.get(
            self.ADMIN_PATH,
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 403
        assert "Platform administrator role required" in response.json()["error"]

    def test_raw_jwt_resolving_admin_returns_200(self, client, mock_jwt_validator):
        from fangorn.heartwood.utils.context import PlatformRole

        mock_jwt_validator.resolve_platform_role.return_value = PlatformRole.ADMIN
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="jwt-admin",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )

        response = client.get(
            self.ADMIN_PATH,
            headers={"Authorization": "Bearer valid-jwt"},
        )

        assert response.status_code == 200
        assert response.headers["X-Fangorn-User-Id"] == "jwt-admin"

    def test_raw_jwt_resolving_none_returns_403(self, client, mock_jwt_validator):
        from fangorn.heartwood.utils.context import PlatformRole

        mock_jwt_validator.resolve_platform_role.return_value = PlatformRole.NONE
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="jwt-user",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )

        response = client.get(
            self.ADMIN_PATH,
            headers={"Authorization": "Bearer valid-jwt"},
        )

        assert response.status_code == 403
        assert "Platform administrator role required" in response.json()["error"]

    def test_role_store_failure_returns_503_not_403(self, client, store):
        """An unreadable role is "we cannot tell", never "you are not admin"."""
        store.get_platform_role = AsyncMock(
            side_effect=Exception("Database connection failed")
        )

        response = client.get(
            self.ADMIN_PATH,
            headers={"Cookie": "fangorn_session_token=valid.sig"},
        )

        assert response.status_code == 503
        assert "unavailable" in response.json()["error"].lower()
        assert response.headers.get("Retry-After")

    def test_role_store_failure_on_execution_token_returns_503(
        self, client, store, token_signer
    ):
        """Both stored-role methods read through the one shared resolver.

        The session-cookie and interactive-execution-token branches now call
        ``resolve_interactive_platform_role``, the same helper /authorize
        uses, so an unreadable ``users.role`` cannot
        mean 503 on one door and 403 on another.
        """
        store.get_platform_role = AsyncMock(
            side_effect=Exception("Database connection failed")
        )
        exec_token = token_signer.sign(
            subject="user-admin",
            workspace_id="ws-1",
            scopes=["read"],
            interactive=True,
        )

        response = client.get(
            self.ADMIN_PATH,
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 503
        assert "unavailable" in response.json()["error"].lower()
        assert response.headers.get("Retry-After")

    def test_missing_workspace_store_returns_503(self, token_signer):
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwks_ready = True
        app.state.token_signer = token_signer
        # No workspace_store set
        exec_token = token_signer.sign(
            subject="user-admin",
            workspace_id="ws-1",
            scopes=["read"],
            interactive=True,
        )

        response = TestClient(app).get(
            self.ADMIN_PATH,
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 503
        assert "unavailable" in response.json()["error"].lower()

    def test_plain_path_still_authenticate_only_for_non_admin(self, client, store):
        """The plain path is unchanged: a non-admin with a membership passes,
        even though the store would answer "user" for the role."""
        store.get_user_memberships = AsyncMock(return_value=[{"workspace_id": "ws-1"}])
        store.get_platform_role = AsyncMock(return_value="user")

        response = client.get(
            "/api/v1/ext-authz/grafana/api/health",
            headers={"Cookie": "fangorn_session_token=valid.sig"},
        )

        assert response.status_code == 200
        assert response.headers["X-Fangorn-User-Id"] == "user-cookie"
        store.get_platform_role.assert_not_awaited()


class TestExtAuthzMembershipDecisionRecording:
    """A membership-store outage must not publish as an authorization denial.

    The 403 (no memberships) and the 503 (store could not answer) come out of
    the same helper, and every call site used to record ``deny`` plus a
    "No platform access" audit row for either — so a Postgres blip read as
    principals being refused, on the metric and in the audit trail.
    ``_check_membership`` now records its own outcome, like its admin sibling:
    ``error`` and no audit row for the outage, ``deny`` plus the audit row for
    the real refusal.
    """

    PLAIN_PATH = "/api/v1/ext-authz/grafana/api/health"

    @pytest.fixture
    def store(self):
        """Workspace store that answers "has a membership" by default."""
        store = MagicMock()
        store.get_user_memberships = AsyncMock(return_value=[{"workspace_id": "ws-1"}])
        return store

    @pytest.fixture
    def audit_store(self):
        return MagicMock()

    @pytest.fixture
    def app(self, mock_jwt_validator, token_signer, store, audit_store):
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        app.state.token_signer = token_signer
        app.state.workspace_store = store
        app.state.audit_store = audit_store
        app.state.session_validator = MagicMock()
        app.state.session_validator.validate_cookie = AsyncMock(
            return_value="user-cookie"
        )
        return app

    @pytest.fixture
    def client(self, app):
        return TestClient(app)

    @pytest.fixture
    def recorded(self):
        """Capture every (decision, method) pair published to the metric."""
        with patch(
            "fangorn.warden.api.routes.ext_authz.record_ext_authz_decision"
        ) as record:
            yield record

    @staticmethod
    def _labels(recorded: MagicMock) -> list[tuple[str, ...]]:
        return [call.args for call in recorded.call_args_list]

    def _valid_jwt(self, mock_jwt_validator: MagicMock, sub: str) -> None:
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub=sub,
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )

    def test_cookie_store_failure_records_error_not_deny(
        self, client, store, audit_store, recorded
    ):
        store.get_user_memberships = AsyncMock(side_effect=Exception("db down"))

        response = client.get(
            self.PLAIN_PATH,
            headers={"Cookie": "fangorn_session_token=valid.sig"},
        )

        assert response.status_code == 503
        assert self._labels(recorded) == [("error", "session_cookie")]
        audit_store.record_decision_background.assert_not_called()

    def test_cookie_missing_store_records_error_not_deny(
        self, app, client, audit_store, recorded
    ):
        app.state.workspace_store = None

        response = client.get(
            self.PLAIN_PATH,
            headers={"Cookie": "fangorn_session_token=valid.sig"},
        )

        assert response.status_code == 503
        assert self._labels(recorded) == [("error", "session_cookie")]
        audit_store.record_decision_background.assert_not_called()

    def test_cookie_no_memberships_records_deny_and_audits(
        self, client, store, audit_store, recorded
    ):
        store.get_user_memberships = AsyncMock(return_value=[])

        response = client.get(
            self.PLAIN_PATH,
            headers={"Cookie": "fangorn_session_token=valid.sig"},
        )

        assert response.status_code == 403
        assert "No platform access" in response.json()["error"]
        assert self._labels(recorded) == [("deny", "session_cookie")]
        audit_store.record_decision_background.assert_called_once()
        kwargs = audit_store.record_decision_background.call_args.kwargs
        assert kwargs["decision"] == "denied"
        assert kwargs["reason"] == "No platform access"
        assert kwargs["metadata"]["method"] == "session_cookie"

    def test_jwt_store_failure_records_error_not_deny(
        self, client, mock_jwt_validator, store, audit_store, recorded
    ):
        self._valid_jwt(mock_jwt_validator, "jwt-user")
        store.get_user_memberships = AsyncMock(side_effect=Exception("db down"))

        response = client.get(
            self.PLAIN_PATH,
            headers={"Authorization": "Bearer valid-jwt"},
        )

        assert response.status_code == 503
        assert self._labels(recorded) == [("error", "jwt")]
        audit_store.record_decision_background.assert_not_called()

    def test_jwt_no_memberships_records_deny_and_audits(
        self, client, mock_jwt_validator, store, audit_store, recorded
    ):
        self._valid_jwt(mock_jwt_validator, "jwt-user")
        store.get_user_memberships = AsyncMock(return_value=[])

        response = client.get(
            self.PLAIN_PATH,
            headers={"Authorization": "Bearer valid-jwt"},
        )

        assert response.status_code == 403
        assert self._labels(recorded) == [("deny", "jwt")]
        kwargs = audit_store.record_decision_background.call_args.kwargs
        assert kwargs["reason"] == "No platform access"
        assert kwargs["metadata"]["method"] == "jwt"

    def test_execution_token_store_failure_records_error_not_deny(
        self, client, token_signer, store, audit_store, recorded
    ):
        store.get_user_memberships = AsyncMock(side_effect=Exception("db down"))
        exec_token = token_signer.sign(
            subject="user:needs-ws",
            workspace_id="ws-test-123",
            scopes=["read"],
        )

        response = client.get(
            self.PLAIN_PATH,
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 503
        assert self._labels(recorded) == [("error", "execution_token")]
        audit_store.record_decision_background.assert_not_called()

    def test_execution_token_no_memberships_records_deny_and_audits(
        self, client, token_signer, store, audit_store, recorded
    ):
        store.get_user_memberships = AsyncMock(return_value=[])
        exec_token = token_signer.sign(
            subject="user:needs-ws",
            workspace_id="ws-test-123",
            scopes=["read"],
        )

        response = client.get(
            self.PLAIN_PATH,
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 403
        assert self._labels(recorded) == [("deny", "execution_token")]
        kwargs = audit_store.record_decision_background.call_args.kwargs
        assert kwargs["reason"] == "No platform access"
        assert kwargs["metadata"]["method"] == "execution_token"

    def test_system_execution_token_skips_the_membership_check_entirely(
        self, client, token_signer, store, recorded
    ):
        """The skip is expressed as a flag now; it must still reach no store."""
        store.get_user_memberships = AsyncMock(return_value=[])
        exec_token = token_signer.sign(
            subject="service:roots-mlops-training",
            workspace_id="system",
            scopes=["service"],
        )

        response = client.get(
            self.PLAIN_PATH,
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 200
        assert self._labels(recorded) == [("allow", "execution_token")]
        store.get_user_memberships.assert_not_awaited()
