"""Tests for /api/v1/authorize endpoint with JWT validation and workspace resolution.

These tests verify the authorize endpoint behavior:
- Valid JWT returns RequestContext with workspace_id
- Missing JWT returns authorized=false
- Expired JWT returns authorized=false with reason
- User without workspace gets auto-provisioned
- Workspace validation against user's memberships
- Warden execution tokens are verified locally
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood import PlatformRole, RequestContext
from fangorn.heartwood.models.delegation import (
    SCHEDULED_EXECUTION_SCOPES,
    SCHEDULER_DELEGATE_ID,
)
from fangorn.warden.api.routes.authorize import router
from fangorn.warden.auth.exceptions import JWTValidationError
from fangorn.warden.auth.jwt_validator import JWTClaims
from fangorn.warden.auth.permissions import resolve_platform_role
from fangorn.warden.auth.signing import TokenSigner
from fangorn.warden.models.workspace import WorkspaceMembership

_LEGACY_GRANT_CLAIM = "warden:grant_id"
"""The claim an earlier Warden signed into delegated tokens; nothing issues it now."""


@pytest.fixture
def mock_jwt_validator():
    """Create a mock JWT validator with async validate support."""
    validator = MagicMock()

    async def _validate_async(token):
        return validator.validate(token)

    validator.validate_async = AsyncMock(side_effect=_validate_async)
    validator.resolve_platform_role = MagicMock(
        side_effect=lambda claims: resolve_platform_role(
            claims.platform_role_candidates, ["admin"]
        )
    )
    return validator


@pytest.fixture
def mock_workspace_store():
    """Create a mock workspace store."""
    store = MagicMock()
    store.get_user_memberships = AsyncMock(return_value=[])
    store.create_workspace_with_owner = AsyncMock(return_value="ws-auto-created")
    store.get_user_role = AsyncMock(return_value="member")
    return store


@pytest.fixture
def token_signer():
    """Create a real token signer for execution token tests."""
    return TokenSigner()


@pytest.fixture
def mock_permission_store():
    """Create a mock permission store that permits all resource checks."""
    store = MagicMock()
    store.check_permission = AsyncMock(return_value="perm-default")
    return store


@pytest.fixture
def app_with_mocks(
    mock_jwt_validator, mock_workspace_store, token_signer, mock_permission_store
):
    """Create a test app with mocked dependencies."""
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")

    # Set up app state with mocks
    app.state.config = MagicMock()
    app.state.jwt_validator = mock_jwt_validator
    app.state.jwks_ready = True
    app.state.workspace_store = mock_workspace_store
    app.state.token_signer = token_signer
    app.state.permission_store = mock_permission_store

    return app


@pytest.fixture
def client(app_with_mocks):
    """Create a test client."""
    return TestClient(app_with_mocks)


class TestAuthorizeEndpointWithJWT:
    """Tests for /api/v1/authorize endpoint with JWT validation."""

    @pytest.mark.parametrize("scheme", ["bearer", "BEARER"])
    def test_bearer_scheme_is_case_insensitive(
        self, client, mock_jwt_validator, mock_workspace_store, scheme
    ):
        """``bearer <tok>`` must verify ``<tok>``, not the whole header."""
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )
        mock_workspace_store.get_user_memberships.return_value = [
            WorkspaceMembership(
                user_id="user-123",
                workspace_id="ws-demo-fangorn",
                role="member",
                joined_at=datetime.now(UTC),
            )
        ]

        response = client.post(
            "/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
            headers={
                "Authorization": f"{scheme} valid-token",
                "X-Fangorn-Workspace": "ws-demo-fangorn",
            },
        )

        assert response.json()["authorized"] is True
        mock_jwt_validator.validate.assert_called_once_with("valid-token")

    def test_bare_token_is_auth_required(self, client, mock_jwt_validator):
        """A header without the Bearer scheme carries no token."""
        response = client.post(
            "/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
            headers={"Authorization": "valid-token"},
        )

        assert response.json()["authorized"] is False
        assert response.json()["error_code"] == "AUTH_REQUIRED"
        mock_jwt_validator.validate.assert_not_called()

    def test_valid_jwt_returns_principal_context_with_workspace_id(
        self, client, mock_jwt_validator, mock_workspace_store
    ):
        """Test valid JWT returns RequestContext with workspace_id."""
        # Arrange
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )
        # User has member role in ws-demo-fangorn (can write)
        mock_workspace_store.get_user_memberships.return_value = [
            WorkspaceMembership(
                user_id="user-123",
                workspace_id="ws-demo-fangorn",
                role="member",
                joined_at=datetime.now(UTC),
            )
        ]

        # Act
        response = client.post(
            "/api/v1/authorize",
            json={
                "subject": "user-123",
                "action": "execute",
                "resource": "tool:esri/Query",
            },
            headers={
                "Authorization": "Bearer valid-token",
                "X-Fangorn-Workspace": "ws-demo-fangorn",
            },
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is True
        assert data["version"] == "1"
        assert data["principal"] is not None
        assert data["principal"]["principal_id"] == "user-123"
        assert data["principal"]["workspace_id"] == "ws-demo-fangorn"
        assert data["principal"]["principal_type"] == "user"

    def test_missing_jwt_returns_authorized_false(self, client):
        """Test missing JWT returns authorized=false."""
        # Act
        response = client.post(
            "/api/v1/authorize",
            json={
                "subject": "user-123",
                "action": "execute",
                "resource": "tool:esri/Query",
            },
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False
        assert data["reason"] == "Authentication required"
        assert data["principal"] is None

    def test_empty_authorization_header_returns_authorized_false(self, client):
        """Test empty Authorization header returns authorized=false."""
        # Act
        response = client.post(
            "/api/v1/authorize",
            json={
                "subject": "user-123",
                "action": "execute",
                "resource": "tool:esri/Query",
            },
            headers={"Authorization": "Bearer "},
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False
        assert data["reason"] == "Authentication required"

    def test_expired_jwt_reports_auth_expired_not_auth_invalid(
        self, client, mock_jwt_validator
    ):
        """An expired token must be distinguishable from a bogus one.

        The whole point of JWTExpiredError: the UI can offer a refresh instead of
        treating the session as invalid. The sibling test below raises the
        superclass, so it lands on the AUTH_INVALID arm and never reaches this one.
        """
        from fangorn.heartwood.exceptions.codes import ErrorCode
        from fangorn.warden.auth.exceptions import JWTExpiredError

        mock_jwt_validator.validate.side_effect = JWTExpiredError("Token expired")

        response = client.post(
            "/api/v1/authorize",
            json={
                "subject": "user-123",
                "action": "execute",
                "resource": "tool:esri/Query",
            },
            headers={"Authorization": "Bearer expired-token"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False
        assert data["reason"] == "Token expired"
        assert data["error_code"] == ErrorCode.AUTH_EXPIRED.value

    def test_expired_jwt_returns_authorized_false_with_reason(
        self, client, mock_jwt_validator
    ):
        """Test expired JWT returns authorized=false with reason."""
        # Arrange
        mock_jwt_validator.validate.side_effect = JWTValidationError("Token expired")

        # Act
        response = client.post(
            "/api/v1/authorize",
            json={
                "subject": "user-123",
                "action": "execute",
                "resource": "tool:esri/Query",
            },
            headers={"Authorization": "Bearer expired-token"},
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False
        # Generic error message to prevent information leakage
        assert data["reason"] == "Access denied"
        assert data["principal"] is None

    def test_invalid_jwt_returns_authorized_false_with_reason(
        self, client, mock_jwt_validator
    ):
        """Test invalid JWT returns authorized=false with reason."""
        # Arrange
        mock_jwt_validator.validate.side_effect = JWTValidationError(
            "Invalid token: Signature verification failed"
        )

        # Act
        response = client.post(
            "/api/v1/authorize",
            json={
                "subject": "user-123",
                "action": "execute",
                "resource": "tool:esri/Query",
            },
            headers={"Authorization": "Bearer invalid-token"},
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False
        # Generic error message to prevent information leakage
        assert data["reason"] == "Access denied"
        assert data["principal"] is None

    @pytest.mark.parametrize(
        "memberships",
        [
            [],
            [
                WorkspaceMembership(
                    user_id="user-123",
                    workspace_id="ws-oldest",
                    role="owner",
                    joined_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            ],
        ],
        ids=["no-memberships", "has-memberships"],
    )
    def test_identity_token_without_workspace_is_refused(
        self, client, mock_jwt_validator, mock_workspace_store, memberships
    ):
        """The caller names the workspace; Warden never picks or provisions one."""
        from fangorn.heartwood.exceptions.codes import ErrorCode

        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )
        mock_workspace_store.get_user_memberships.return_value = memberships
        mock_workspace_store.create_workspace_with_owner = AsyncMock()
        mock_workspace_store.ensure_personal_workspace = AsyncMock()

        response = client.post(
            "/api/v1/authorize",
            json={"subject": "", "action": "", "resource": "workspace"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False
        assert data["error_code"] == ErrorCode.WORKSPACE_REQUIRED.value
        assert data["principal"] is None
        mock_workspace_store.create_workspace_with_owner.assert_not_awaited()
        mock_workspace_store.ensure_personal_workspace.assert_not_awaited()

    def test_workspace_store_error_returns_authorized_false(
        self, client, mock_jwt_validator, mock_workspace_store
    ):
        """Test workspace store error returns authorized=false."""
        # Arrange
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )
        mock_workspace_store.get_user_memberships.side_effect = Exception(
            "Database connection failed"
        )

        # Act
        response = client.post(
            "/api/v1/authorize",
            json={
                "subject": "user-123",
                "action": "execute",
                "resource": "tool:esri/Query",
            },
            headers={"Authorization": "Bearer valid-token"},
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False
        assert "unavailable" in data["reason"].lower()
        assert data["principal"] is None

    def test_response_includes_request_id(
        self, client, mock_jwt_validator, mock_workspace_store
    ):
        """Test response includes request_id for audit trail."""
        # Arrange
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )
        mock_workspace_store.get_user_memberships.return_value = [
            WorkspaceMembership(
                user_id="user-123",
                workspace_id="ws-demo-fangorn",
                role="member",
                joined_at=datetime.now(UTC),
            )
        ]

        # Act
        response = client.post(
            "/api/v1/authorize",
            json={
                "subject": "user-123",
                "action": "execute",
                "resource": "tool:esri/Query",
            },
            headers={"Authorization": "Bearer valid-token"},
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert "request_id" in data
        assert len(data["request_id"]) > 0

    def test_response_includes_evaluated_at_timestamp(
        self, client, mock_jwt_validator, mock_workspace_store
    ):
        """Test response includes evaluated_at timestamp."""
        # Arrange
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )
        mock_workspace_store.get_user_memberships.return_value = [
            WorkspaceMembership(
                user_id="user-123",
                workspace_id="ws-demo-fangorn",
                role="member",
                joined_at=datetime.now(UTC),
            )
        ]

        # Act
        response = client.post(
            "/api/v1/authorize",
            json={
                "subject": "user-123",
                "action": "execute",
                "resource": "tool:esri/Query",
            },
            headers={"Authorization": "Bearer valid-token"},
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert "evaluated_at" in data


class TestAuthorizeEndpointMissingDependencies:
    """Tests for /api/v1/authorize endpoint when dependencies are not initialized."""

    def test_missing_jwt_validator_returns_unavailable(self, mock_workspace_store):
        """Test missing JWT validator returns identity provider unavailable."""
        # Create app without JWT validator
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.config = MagicMock()
        app.state.workspace_store = mock_workspace_store
        # Note: jwt_validator is NOT set

        client = TestClient(app)

        # Act
        response = client.post(
            "/api/v1/authorize",
            json={
                "subject": "user-123",
                "action": "execute",
                "resource": "tool:esri/Query",
            },
            headers={"Authorization": "Bearer some-token"},
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False
        assert "unavailable" in data["reason"].lower()

    def test_missing_workspace_store_returns_unavailable(self, mock_jwt_validator):
        """Test missing workspace store returns workspace service unavailable."""
        # Create app without workspace store
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.config = MagicMock()
        app.state.jwt_validator = mock_jwt_validator
        app.state.jwks_ready = True
        # Note: workspace_store is NOT set

        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )

        client = TestClient(app)

        # Act
        response = client.post(
            "/api/v1/authorize",
            json={
                "subject": "user-123",
                "action": "execute",
                "resource": "tool:esri/Query",
            },
            headers={"Authorization": "Bearer valid-token"},
        )

        # Assert
        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False
        assert "unavailable" in data["reason"].lower()


class TestDecisionClassification:
    """A dependency failure is not a policy decision."""

    def test_service_unavailable_is_labelled_error_not_denied(self):
        """The audit log and the deny metric must not count outages as refusals.

        A Postgres blip used to write decision="denied" and bump
        authz_decisions_total{decision="deny"}, so someone asking "why was I
        denied?" read a row saying they were — when nothing was evaluated.
        `error_code` already carried the truth; neither sink read it.
        """
        from fangorn.heartwood.exceptions.codes import ErrorCode
        from fangorn.warden.api.routes.authorize import _decision_label, _deny
        from fangorn.warden.models.authorization import AuthzResponse

        unavailable = _deny(
            "req-1", "Service unavailable", ErrorCode.SERVICE_UNAVAILABLE
        )
        assert (
            _decision_label(unavailable, allowed="allowed", denied="denied") == "error"
        )
        assert _decision_label(unavailable, allowed="allow", denied="deny") == "error"

        refused = _deny("req-2", "Access denied")
        assert _decision_label(refused, allowed="allowed", denied="denied") == "denied"

        allowed = AuthzResponse(
            authorized=True,
            reason="ok",
            request_id="req-3",
            evaluated_at=datetime.now(UTC),
        )
        assert _decision_label(allowed, allowed="allow", denied="deny") == "allow"


class TestAuthorizeExecutionToken:
    """Tests for /api/v1/authorize with Warden execution tokens."""

    def test_execution_token_authorized(self, client, token_signer):
        """Valid execution token returns authorized with correct principal."""
        exec_token = token_signer.sign(
            subject="service:roots-mlops-training",
            workspace_id="system",
            scopes=["service", "execute"],
        )

        response = client.post(
            "/api/v1/authorize",
            json={
                "subject": "service:roots-mlops-training",
                "action": "execute",
                "resource": "mlflow",
            },
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is True
        assert data["principal"]["principal_id"] == "service:roots-mlops-training"
        assert data["principal"]["principal_type"] == "execution"
        assert data["principal"]["workspace_id"] == "system"
        assert data["principal"]["scopes"] == ["service", "execute"]

    def test_execution_token_action_must_be_allowed_by_role(
        self, app_with_mocks, token_signer, mock_workspace_store
    ):
        """A viewer's execution token cannot authorize a write.

        The two /authorize paths had diverged. The identity-JWT path gates on
        action_allowed; the execution-token path checked membership only, and the
        scope/action block sat inside the (since retired) delegation-grant
        branch, so a non-delegated token skipped it entirely. token_exchange lets a viewer
        request `read`, so a viewer could mint a token and have action="write"
        authorized here while the same request was denied on the other path.
        """
        mock_workspace_store.get_user_role = AsyncMock(return_value="viewer")
        app_with_mocks.state.workspace_store = mock_workspace_store

        exec_token = token_signer.sign(
            subject="user-viewer",
            workspace_id="ws-123",
            scopes=["read"],
        )

        client = TestClient(app_with_mocks)
        response = client.post(
            "/api/v1/authorize",
            # No ":" in the resource, so the resource-permission check is skipped
            # too — this is the shape that reached `authorized=True`.
            json={"subject": "", "action": "write", "resource": "datasets"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False, (
            "A viewer's execution token was allowed to write — the execution-token "
            "path is missing its action gate"
        )

    def test_execution_token_allows_action_within_role(
        self, app_with_mocks, token_signer, mock_workspace_store
    ):
        """The gate must not deny an action the role does permit."""
        mock_workspace_store.get_user_role = AsyncMock(return_value="member")
        app_with_mocks.state.workspace_store = mock_workspace_store

        exec_token = token_signer.sign(
            subject="user-member",
            workspace_id="ws-123",
            scopes=["read", "write"],
        )

        client = TestClient(app_with_mocks)
        response = client.post(
            "/api/v1/authorize",
            json={"subject": "", "action": "write", "resource": "datasets"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 200
        assert response.json()["authorized"] is True

    @staticmethod
    def _legacy_grant_token(token_signer: TokenSigner, subject: str) -> str:
        """An execution token as an earlier Warden issued it, grant claim included.

        Today's signer cannot add the claim, so the token is re-signed with the
        same key from the current claim shape plus the legacy one — exactly what
        a still-live token from the previous release looks like.
        """
        claims = token_signer.verify(
            token_signer.sign(
                subject=subject, workspace_id="ws-123", scopes=["read", "write"]
            )
        )
        claims[_LEGACY_GRANT_CLAIM] = "grant-legacy"
        return jwt.encode(claims, token_signer._private_key, algorithm="ES256")

    def test_legacy_grant_claim_token_still_revalidates_membership(
        self, app_with_mocks, token_signer, mock_workspace_store
    ):
        """A token carrying the legacy grant claim must not bypass authorization.

        Membership re-validation was once skipped for grant-bearing tokens, safe
        only while a grant-validation block ran for them. That block left with the
        grant store, so the check is unconditional: a non-member is denied whether
        or not the legacy claim is present.
        """
        mock_workspace_store.get_user_role = AsyncMock(return_value=None)
        app_with_mocks.state.workspace_store = mock_workspace_store
        exec_token = self._legacy_grant_token(token_signer, "user-outsider")

        client = TestClient(app_with_mocks)
        response = client.post(
            "/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "datasets"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 200
        assert response.json()["authorized"] is False, (
            "An execution token carrying the legacy grant claim bypassed "
            "membership re-validation"
        )
        mock_workspace_store.get_user_role.assert_awaited_once_with(
            "ws-123", "user-outsider"
        )

    def test_legacy_grant_claim_is_ignored_for_a_current_member(
        self, app_with_mocks, token_signer, mock_workspace_store
    ):
        """A live member's legacy token verifies, and the claim confers nothing.

        Tokens from the previous issuer stay valid for their TTL, so rejecting
        the claim would fail in-flight runs for no security gain. The claim is
        not read: authority comes from the member's role, and the principal
        Warden returns carries no trace of a grant.
        """
        mock_workspace_store.get_user_role = AsyncMock(return_value="member")
        app_with_mocks.state.workspace_store = mock_workspace_store
        exec_token = self._legacy_grant_token(token_signer, "user-member")

        client = TestClient(app_with_mocks)
        response = client.post(
            "/api/v1/authorize",
            json={"subject": "", "action": "write", "resource": "datasets"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is True
        assert data["principal"]["principal_id"] == "user-member"
        assert not any("grant" in key for key in data["principal"]), data["principal"]
        mock_workspace_store.get_user_role.assert_awaited_once_with(
            "ws-123", "user-member"
        )

    def test_execution_token_empty_action_matches_the_identity_path(
        self, app_with_mocks, token_signer, mock_workspace_store
    ):
        """An empty action behaves the same on both paths.

        The first version of the action gate omitted the `if action:` guard the
        identity path has, so `action=""` flipped from allowed (identity) to denied
        (execution) — a fresh parity gap in a change whose whole point is parity.
        The rest of the file reads an empty action as "read"
        (`authz_request.action or "read"`), and every role has `read`.
        """
        mock_workspace_store.get_user_role = AsyncMock(return_value="viewer")
        app_with_mocks.state.workspace_store = mock_workspace_store

        exec_token = token_signer.sign(
            subject="user-viewer",
            workspace_id="ws-123",
            scopes=["read"],
        )

        client = TestClient(app_with_mocks)
        response = client.post(
            "/api/v1/authorize",
            json={"subject": "", "action": "", "resource": "datasets"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 200
        assert response.json()["authorized"] is True, (
            "An empty action was denied on the execution path but allowed on the "
            "identity path — the two gates have diverged again"
        )

    def test_a_token_bound_to_a_run_audits_under_that_run(
        self, app_with_mocks, token_signer, mock_workspace_store
    ):
        """A scheduled run's decisions all carry the run's own id.

        The scheduled-execution mint stamps the run id into the token precisely
        so the audit trail joins: without this every call on the run gets a
        fresh ``exec-*`` and nothing links the rows to the run the scheduler's
        own credential started — or to each other.
        """
        mock_workspace_store.get_user_role = AsyncMock(return_value="member")
        app_with_mocks.state.workspace_store = mock_workspace_store

        exec_token = token_signer.sign(
            subject="user-owner",
            workspace_id="ws-123",
            scopes=["read", "execute"],
            delegate_id="entmoot-scheduler",
            execution_id="sched-deadbeef",
        )

        client = TestClient(app_with_mocks)
        first = client.post(
            "/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "datasets"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )
        second = client.post(
            "/api/v1/authorize",
            json={"subject": "", "action": "execute", "resource": "datasets"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        for response in (first, second):
            principal = response.json()["principal"]
            assert principal["execution_id"] == "sched-deadbeef"
            # Attribution stays with the owner; the scheduler is the delegate.
            assert principal["principal_id"] == "user-owner"
            assert principal["delegate_id"] == "entmoot-scheduler"
            assert principal["is_delegated"] is True

    def test_a_token_with_no_run_id_still_gets_a_minted_one(
        self, app_with_mocks, token_signer, mock_workspace_store
    ):
        """Every other token type keeps the per-call id it always had."""
        mock_workspace_store.get_user_role = AsyncMock(return_value="member")
        app_with_mocks.state.workspace_store = mock_workspace_store

        exec_token = token_signer.sign(
            subject="user-member",
            workspace_id="ws-123",
            scopes=["read"],
        )

        client = TestClient(app_with_mocks)
        first = client.post(
            "/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "datasets"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )
        second = client.post(
            "/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "datasets"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        ids = [r.json()["principal"]["execution_id"] for r in (first, second)]
        assert all(execution_id.startswith("exec-") for execution_id in ids)
        assert ids[0] != ids[1]

    def test_invalid_execution_token_falls_through_to_jwt(
        self, client, mock_jwt_validator, mock_workspace_store
    ):
        """Invalid execution token falls through to Keycloak JWT validation."""
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )
        mock_workspace_store.get_user_memberships.return_value = [
            WorkspaceMembership(
                user_id="user-123",
                workspace_id="ws-demo",
                role="member",
                joined_at=datetime.now(UTC),
            )
        ]

        response = client.post(
            "/api/v1/authorize",
            json={
                "subject": "user-123",
                "action": "execute",
                "resource": "tool:esri/Query",
            },
            headers={
                "Authorization": "Bearer not-an-execution-token",
                "X-Fangorn-Workspace": "ws-demo",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is True
        assert data["principal"]["principal_type"] == "user"
        assert data["principal"]["principal_id"] == "user-123"

    def test_expired_execution_token_falls_through(
        self, client, token_signer, mock_jwt_validator
    ):
        """Expired execution token falls through to JWT validation."""
        expired_token = token_signer.sign(
            subject="svc",
            workspace_id="system",
            scopes=["service"],
            ttl_seconds=-1,
        )
        mock_jwt_validator.validate.side_effect = JWTValidationError("Bad token")

        response = client.post(
            "/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "workspace"},
            headers={"Authorization": f"Bearer {expired_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        # Falls through to JWT path, which also fails
        assert data["authorized"] is False


class TestAuthorizePlatformAdmin:
    """Warden resolves platform admin so downstream services need not.

    Xylem gates the server registry on ``RequestContext.is_platform_admin``.
    Warden is the only place that knows which role names grant it
    (``platform_admin_roles``), so if it fails to set the flag the registry is
    unreachable for everyone; if it sets it too eagerly the gate is decorative.
    """

    @pytest.fixture
    def admin_client(self, app_with_mocks, mock_workspace_store):
        """Client whose config treats the ``admin`` realm role as platform admin."""
        config = MagicMock()
        config.platform_admin_roles = ["admin"]
        app_with_mocks.state.config = config
        mock_workspace_store.get_user_memberships.return_value = [
            WorkspaceMembership(
                user_id="user-123",
                workspace_id="ws-demo-fangorn",
                role="owner",
                joined_at=datetime.now(UTC),
            )
        ]
        return TestClient(app_with_mocks)

    def _authorize(self, client):
        return client.post(
            "/api/v1/authorize",
            json={
                "subject": "user-123",
                "action": "read",
                "resource": "servers",
            },
            headers={
                "Authorization": "Bearer valid-token",
                "X-Fangorn-Workspace": "ws-demo-fangorn",
            },
        )

    def _claims(self, platform_roles: list[str]) -> JWTClaims:
        return JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
            platform_roles=platform_roles,
        )

    def test_admin_realm_role_sets_role(self, admin_client, mock_jwt_validator):
        mock_jwt_validator.validate.return_value = self._claims(["admin", "analyst"])

        data = self._authorize(admin_client).json()

        assert data["authorized"] is True
        assert data["principal"]["platform_role"] == "admin"
        # The derived boolean every downstream gate reads must agree with the
        # role on the wire — it is a property, so this pins the derivation too.
        assert (
            RequestContext.model_validate(data["principal"]).is_platform_admin is True
        )

    def test_workspace_owner_without_admin_role_gets_no_platform_role(
        self, admin_client, mock_jwt_validator
    ):
        """Owning a workspace is not operating the platform."""
        mock_jwt_validator.validate.return_value = self._claims(["analyst"])

        data = self._authorize(admin_client).json()

        assert data["authorized"] is True
        assert data["principal"]["scopes"] == [
            "execute",
            "manage",
            "read",
            "resolve",
            "write",
        ]
        # Holds workspace "manage" and is still not a platform admin — the whole
        # point of the separate axis.
        assert data["principal"]["platform_role"] == "none"
        assert (
            RequestContext.model_validate(data["principal"]).is_platform_admin is False
        )

    def test_no_platform_roles_gets_no_platform_role(
        self, admin_client, mock_jwt_validator
    ):
        mock_jwt_validator.validate.return_value = self._claims([])

        data = self._authorize(admin_client).json()

        assert data["principal"]["platform_role"] == "none"

    def test_keycloak_group_path_resolves_to_admin(
        self, admin_client, mock_jwt_validator
    ):
        """A ``/admin`` group and a case variant must reach the gate.

        The role mapper always honoured these when writing ``users.role``, so
        before the evaluators were unified this shape rendered the admin UI and
        then 403'd on every mutation behind it.
        """
        claims = self._claims([])
        claims = claims.model_copy(update={"platform_claim_values": ["/Admin"]})
        mock_jwt_validator.validate.return_value = claims

        data = self._authorize(admin_client).json()

        assert data["principal"]["platform_role"] == "admin"

    def test_provider_mapping_controls_the_authorize_decision(
        self, admin_client, mock_jwt_validator
    ):
        """An explicit provider override must win over the global fallback."""
        mock_jwt_validator.validate.return_value = self._claims(["admin"])
        mock_jwt_validator.resolve_platform_role.side_effect = lambda _claims: (
            PlatformRole.NONE
        )

        data = self._authorize(admin_client).json()

        assert data["authorized"] is True
        assert data["principal"]["platform_role"] == "none"
        mock_jwt_validator.resolve_platform_role.assert_called_once()

    def test_non_interactive_execution_token_never_inherits_platform_admin(
        self, admin_client, token_signer, mock_workspace_store
    ):
        """An unattended script must not reach platform-global routes.

        Execution tokens carry ``warden:`` claims, not realm roles, so there is
        nothing to resolve — and a token not marked interactive must not have a
        role re-resolved for it even when its subject is a platform admin.
        """
        mock_workspace_store.get_user_role = AsyncMock(return_value="owner")
        # The subject IS an admin in the users table; the token is what decides.
        mock_workspace_store.get_platform_role = AsyncMock(return_value="admin")
        exec_token = token_signer.sign(
            subject="user-123",
            workspace_id="ws-demo-fangorn",
            scopes=["read", "write", "execute", "manage"],
        )

        response = admin_client.post(
            "/api/v1/authorize",
            json={"subject": "user-123", "action": "read", "resource": "servers"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        data = response.json()
        assert data["authorized"] is True
        assert data["principal"]["principal_type"] == "execution"
        assert data["principal"]["platform_role"] == "none"
        mock_workspace_store.get_platform_role.assert_not_awaited()

    def test_interactive_session_token_re_resolves_platform_admin(
        self, admin_client, token_signer, mock_workspace_store
    ):
        """The browser path: a real admin's mutations must not 403.

        The UI holds an execution token exchanged from its session cookie, never
        an identity token, so the platform role has to be re-resolved from
        ``users.role`` here. Without this the whole admin pane rendered and every
        write behind it was refused.
        """
        mock_workspace_store.get_user_role = AsyncMock(return_value="owner")
        mock_workspace_store.get_platform_role = AsyncMock(return_value="admin")
        session_token = token_signer.sign(
            subject="user-123",
            workspace_id="ws-demo-fangorn",
            scopes=["read", "write", "execute", "manage"],
            interactive=True,
        )

        response = admin_client.post(
            "/api/v1/authorize",
            json={"subject": "user-123", "action": "read", "resource": "servers"},
            headers={"Authorization": f"Bearer {session_token}"},
        )

        data = response.json()
        assert data["authorized"] is True
        assert data["principal"]["principal_type"] == "execution"
        assert data["principal"]["platform_role"] == "admin"
        mock_workspace_store.get_platform_role.assert_awaited_once_with("user-123")

    def test_interactive_session_token_for_non_admin_gets_no_role(
        self, admin_client, token_signer, mock_workspace_store
    ):
        """Re-resolution must not hand admin to every interactive session."""
        mock_workspace_store.get_user_role = AsyncMock(return_value="owner")
        mock_workspace_store.get_platform_role = AsyncMock(return_value="user")
        session_token = token_signer.sign(
            subject="user-123",
            workspace_id="ws-demo-fangorn",
            scopes=["read", "write", "execute", "manage"],
            interactive=True,
        )

        response = admin_client.post(
            "/api/v1/authorize",
            json={"subject": "user-123", "action": "read", "resource": "servers"},
            headers={"Authorization": f"Bearer {session_token}"},
        )

        assert response.json()["principal"]["platform_role"] == "none"

    def test_platform_role_read_failure_denies_as_unavailable(
        self, admin_client, token_signer, mock_workspace_store
    ):
        """An unreadable role is "we cannot tell", not "you are not an admin".

        Allowing the session with ``platform_role=none`` was the same blip
        answered two ways: 503 at /grafana via /ext-authz, and a flat 403
        "Platform administrator role required" at every in-process admin route,
        which reads as a revoked role rather than an outage. SERVICE_UNAVAILABLE
        is the one denial ``WardenClient`` retries before raising
        ``WardenUnavailableError``, which the middleware turns into a 503.
        """
        from fangorn.heartwood.exceptions.codes import ErrorCode

        mock_workspace_store.get_user_role = AsyncMock(return_value="owner")
        mock_workspace_store.get_platform_role = AsyncMock(
            side_effect=RuntimeError("users table unavailable")
        )
        session_token = token_signer.sign(
            subject="user-123",
            workspace_id="ws-demo-fangorn",
            scopes=["read", "write", "execute", "manage"],
            interactive=True,
        )

        response = admin_client.post(
            "/api/v1/authorize",
            json={"subject": "user-123", "action": "read", "resource": "servers"},
            headers={"Authorization": f"Bearer {session_token}"},
        )

        data = response.json()
        assert data["authorized"] is False
        assert data["error_code"] == ErrorCode.SERVICE_UNAVAILABLE.value
        assert data["principal"] is None


class TestAuthorizeRoleActionGating:
    """Tests for role-action permission enforcement in authorize endpoint.

    Note: The workspace write-access check happens BEFORE the action check.
    Only owner/member roles are in write_workspaces. So to test action gating
    in isolation, we must use roles that pass the workspace check (owner/member)
    and verify that the action check provides an additional gate.
    """

    def _make_request(
        self, client, mock_jwt_validator, mock_workspace_store, role, action
    ):
        """Helper: authorize request with specific role and action.

        Only use roles that can write (owner, member) since the workspace
        check gates before the action check.
        """
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )
        mock_workspace_store.get_user_memberships.return_value = [
            WorkspaceMembership(
                user_id="user-123",
                workspace_id="ws-test",
                role=role,
                joined_at=datetime.now(UTC),
            )
        ]
        return client.post(
            "/api/v1/authorize",
            json={
                "subject": "user-123",
                "action": action,
                "resource": "tool:test",
            },
            headers={
                "Authorization": "Bearer valid-token",
                "X-Fangorn-Workspace": "ws-test",
            },
        )

    def test_member_allowed_read(
        self, client, mock_jwt_validator, mock_workspace_store
    ):
        response = self._make_request(
            client, mock_jwt_validator, mock_workspace_store, "member", "read"
        )
        assert response.json()["authorized"] is True

    def test_member_allowed_write(
        self, client, mock_jwt_validator, mock_workspace_store
    ):
        response = self._make_request(
            client, mock_jwt_validator, mock_workspace_store, "member", "write"
        )
        assert response.json()["authorized"] is True

    def test_member_allowed_execute(
        self, client, mock_jwt_validator, mock_workspace_store
    ):
        response = self._make_request(
            client, mock_jwt_validator, mock_workspace_store, "member", "execute"
        )
        assert response.json()["authorized"] is True

    def test_member_denied_manage(
        self, client, mock_jwt_validator, mock_workspace_store
    ):
        response = self._make_request(
            client, mock_jwt_validator, mock_workspace_store, "member", "manage"
        )
        assert response.json()["authorized"] is False
        assert response.json()["reason"] == "Access denied"

    def test_owner_allowed_manage(
        self, client, mock_jwt_validator, mock_workspace_store
    ):
        response = self._make_request(
            client, mock_jwt_validator, mock_workspace_store, "owner", "manage"
        )
        assert response.json()["authorized"] is True

    def test_owner_allowed_all_actions(
        self, client, mock_jwt_validator, mock_workspace_store
    ):
        for action in ("read", "write", "execute", "manage"):
            response = self._make_request(
                client, mock_jwt_validator, mock_workspace_store, "owner", action
            )
            assert response.json()["authorized"] is True, f"owner denied {action}"

    def test_no_action_passes_backward_compat(
        self, client, mock_jwt_validator, mock_workspace_store
    ):
        """Empty action field skips role-action check."""
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )
        mock_workspace_store.get_user_memberships.return_value = [
            WorkspaceMembership(
                user_id="user-123",
                workspace_id="ws-test",
                role="member",
                joined_at=datetime.now(UTC),
            )
        ]
        response = client.post(
            "/api/v1/authorize",
            json={"subject": "user-123", "action": "", "resource": ""},
            headers={
                "Authorization": "Bearer valid-token",
                "X-Fangorn-Workspace": "ws-test",
            },
        )
        assert response.json()["authorized"] is True

    def test_unknown_action_denied(
        self, client, mock_jwt_validator, mock_workspace_store
    ):
        """Unknown actions are denied (fail closed)."""
        response = self._make_request(
            client, mock_jwt_validator, mock_workspace_store, "member", "invoke"
        )
        assert response.json()["authorized"] is False

    def test_viewer_blocked_by_workspace_check(
        self, client, mock_jwt_validator, mock_workspace_store
    ):
        """Viewer is blocked by workspace write-access check before action gating.

        This verifies the layered defense: workspace check (viewer can't write)
        catches the request before the action check even runs.
        """
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-viewer",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )
        mock_workspace_store.get_user_memberships.return_value = [
            WorkspaceMembership(
                user_id="user-viewer",
                workspace_id="ws-shared",
                role="viewer",
                joined_at=datetime.now(UTC),
            )
        ]
        response = client.post(
            "/api/v1/authorize",
            json={
                "subject": "user-viewer",
                "action": "write",
                "resource": "dataset",
            },
            headers={
                "Authorization": "Bearer valid-token",
                "X-Fangorn-Workspace": "ws-shared",
            },
        )
        # Denied at workspace level — viewer not in write_workspaces
        assert response.json()["authorized"] is False


class TestAuthorizeExecutionTokenMembershipRevalidation:
    """Tests for execution token workspace membership re-validation.

    Wave 3B: execution tokens re-check workspace membership at authorization
    time to catch revocations that occurred after the token was issued.
    """

    def test_valid_member_passes_revalidation(
        self, client, token_signer, mock_workspace_store
    ):
        """Execution token for a current workspace member is authorized."""
        mock_workspace_store.get_user_role = AsyncMock(return_value="member")

        exec_token = token_signer.sign(
            subject="user-123",
            workspace_id="ws-team",
            scopes=["service", "write"],
        )

        response = client.post(
            "/api/v1/authorize",
            json={"subject": "user-123", "action": "write", "resource": "dataset"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is True
        assert data["principal"]["workspace_id"] == "ws-team"
        mock_workspace_store.get_user_role.assert_called_once_with(
            "ws-team", "user-123"
        )

    def test_non_member_denied_on_revalidation(
        self, client, token_signer, mock_workspace_store
    ):
        """Execution token for a revoked member is denied."""
        mock_workspace_store.get_user_role = AsyncMock(return_value=None)

        exec_token = token_signer.sign(
            subject="user-revoked",
            workspace_id="ws-team",
            scopes=["service"],
        )

        response = client.post(
            "/api/v1/authorize",
            json={"subject": "user-revoked", "action": "read", "resource": "dataset"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False
        assert data["reason"] == "Access denied"

    @pytest.mark.parametrize(
        "token_kwargs",
        [
            pytest.param({"interactive": True}, id="session"),
            pytest.param({}, id="non-interactive"),
            pytest.param(
                {"delegate_id": "service:scheduler", "execution_id": "run-1"},
                id="scheduled",
            ),
            pytest.param(
                {"delegate_id": "agent:entmoot", "interactive": True},
                id="delegated",
            ),
        ],
    )
    def test_non_member_token_denied_whatever_its_kind(
        self, client, token_signer, mock_workspace_store, token_kwargs
    ):
        """No token kind reads a workspace its subject is not a member of.

        A live browser session gets no implicit viewer role either, and a
        removed owner's scheduled run stops reading the moment they are removed.
        """
        mock_workspace_store.get_user_role = AsyncMock(return_value=None)
        exec_token = token_signer.sign(
            subject="user-outsider",
            workspace_id="ws-other-team",
            scopes=["read"],
            **token_kwargs,
        )

        response = client.post(
            "/api/v1/authorize",
            json={"subject": "user-outsider", "action": "read", "resource": "dataset"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False
        assert data["error_code"] == "WORKSPACE_ACCESS_DENIED"

    def test_system_workspace_exempt_from_revalidation(
        self, client, token_signer, mock_workspace_store
    ):
        """Execution tokens bound to 'system' workspace skip membership check."""
        exec_token = token_signer.sign(
            subject="service:roots-mlops-training",
            workspace_id="system",
            scopes=["service", "execute"],
        )

        response = client.post(
            "/api/v1/authorize",
            json={
                "subject": "service:roots-mlops-training",
                "action": "execute",
                "resource": "mlflow",
            },
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is True
        mock_workspace_store.get_user_role.assert_not_called()

    def test_missing_workspace_store_denies_revalidation(self, token_signer):
        """Without workspace_store, non-system execution tokens are denied (fail closed)."""
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.config = MagicMock()
        app.state.token_signer = token_signer
        # No workspace_store set

        exec_token = token_signer.sign(
            subject="user-123",
            workspace_id="ws-team",
            scopes=["service"],
        )

        test_client = TestClient(app)
        response = test_client.post(
            "/api/v1/authorize",
            json={"subject": "user-123", "action": "read", "resource": "dataset"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False
        assert "unavailable" in data["reason"].lower()


def _membership(user_id: str, workspace_id: str, role: str = "member"):
    """Build a live membership for the mocked store."""
    return WorkspaceMembership(
        user_id=user_id,
        workspace_id=workspace_id,
        role=role,
        joined_at=datetime.now(UTC),
    )


def _legacy_token_with_readable_claim(
    signer: TokenSigner, readable_workspace_ids: list[str]
) -> str:
    """Sign a token as Warden did before readable workspaces were retired.

    ``TokenSigner.sign`` no longer emits the claim, so a still-live pre-deploy
    token is reproduced by re-signing its decoded claims with the extra key.
    """
    claims = signer.verify(
        signer.sign(
            subject="user-agent",
            workspace_id="ws-private",
            scopes=["user", "read", "write"],
        )
    )
    claims["warden:readable_workspace_ids"] = readable_workspace_ids
    return jwt.encode(claims, signer._private_key, algorithm="ES256")


class TestLegacyReadableWorkspaceClaim:
    """An old token's ``warden:readable_workspace_ids`` claim grants nothing.

    Tokens minted before readable workspaces were retired may still be live for
    the rest of their TTL. Their claim is ignored: the token reads only its own
    workspace, and data crosses workspaces only by copy.
    """

    def test_claim_is_not_honoured(self, client, token_signer, mock_workspace_store):
        """Even a workspace the subject is a member of is not added."""
        mock_workspace_store.get_user_memberships = AsyncMock(
            return_value=[
                _membership("user-agent", "ws-private"),
                _membership("user-agent", "ws-other-team"),
            ]
        )
        exec_token = _legacy_token_with_readable_claim(
            token_signer, ["ws-other-team", "ws-not-a-member"]
        )

        response = client.post(
            "/api/v1/authorize",
            json={"subject": "user-agent", "action": "read", "resource": "dataset"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is True
        principal = data["principal"]
        assert principal["workspace_id"] == "ws-private"
        assert "readable_workspace_ids" not in principal
        mock_workspace_store.get_user_memberships.assert_not_called()


class TestAuthorizeIgnoresReadableWorkspacesHeader:
    """A client-sent X-Fangorn-Readable-Workspaces header has no effect."""

    def _setup_user(self, mock_jwt_validator, mock_workspace_store, user_id="user-1"):
        """Configure mocks for a user who is in ws-private and ws-team."""
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub=user_id,
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )
        mock_workspace_store.get_user_memberships.return_value = [
            _membership(user_id, "ws-private"),
            _membership(user_id, "ws-team", role="viewer"),
        ]

    @pytest.mark.parametrize(
        "readable_header",
        [
            pytest.param("ws-team", id="member"),
            pytest.param("ws-other-team", id="non-member"),
            pytest.param("ws-private,ws-team,ws-other-team", id="mixed"),
        ],
    )
    def test_header_adds_no_workspace(
        self, client, mock_jwt_validator, mock_workspace_store, readable_header
    ):
        """The context names only the write workspace, whatever the header says."""
        self._setup_user(mock_jwt_validator, mock_workspace_store)

        response = client.post(
            "/api/v1/authorize",
            json={"subject": "user-1", "action": "read", "resource": "workspace"},
            headers={
                "Authorization": "Bearer valid-token",
                "X-Fangorn-Workspace": "ws-private",
                "X-Fangorn-Readable-Workspaces": readable_header,
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is True
        assert data["principal"]["workspace_id"] == "ws-private"
        assert "readable_workspace_ids" not in data["principal"]

    def test_non_member_write_workspace_denied(
        self, client, mock_jwt_validator, mock_workspace_store
    ):
        """Naming another team's workspace is refused: no implicit viewer role."""
        self._setup_user(mock_jwt_validator, mock_workspace_store)

        response = client.post(
            "/api/v1/authorize",
            json={"subject": "user-1", "action": "read", "resource": "workspace"},
            headers={
                "Authorization": "Bearer valid-token",
                "X-Fangorn-Workspace": "ws-other-team",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["authorized"] is False
        assert data["error_code"] == "WORKSPACE_ACCESS_DENIED"


class TestAuthorizeDenialAuditAttribution:
    """A refusal is written to the audit log against the workspace it concerns.

    The workspace audit log filters on ``workspace_id``, so a denial written
    without one would be invisible to the workspace's owner.
    """

    @pytest.fixture
    def audit_store(self, app_with_mocks):
        store = MagicMock()
        app_with_mocks.state.audit_store = store
        return store

    def _identity_claims(self, mock_jwt_validator):
        mock_jwt_validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )

    def _audited(self, audit_store) -> dict:
        audit_store.record_decision_background.assert_called_once()
        return audit_store.record_decision_background.call_args.kwargs

    def test_role_denial_is_recorded_against_the_workspace(
        self, client, audit_store, mock_jwt_validator, mock_workspace_store
    ):
        self._identity_claims(mock_jwt_validator)
        mock_workspace_store.get_user_memberships.return_value = [
            WorkspaceMembership(
                user_id="user-123",
                workspace_id="ws-test",
                role="viewer",
                joined_at=datetime.now(UTC),
            )
        ]

        response = client.post(
            "/api/v1/authorize",
            json={"subject": "someone-else", "action": "manage", "resource": "ws"},
            headers={
                "Authorization": "Bearer valid-token",
                "X-Fangorn-Workspace": "ws-test",
            },
        )

        assert response.json()["authorized"] is False
        row = self._audited(audit_store)
        assert row["decision"] == "denied"
        assert row["workspace_id"] == "ws-test"
        # The verified token subject, not the caller-supplied body field.
        assert row["principal_id"] == "user-123"
        assert row["action"] == "manage"

    def test_non_member_denial_is_recorded_against_the_workspace(
        self, client, audit_store, mock_jwt_validator
    ):
        self._identity_claims(mock_jwt_validator)

        response = client.post(
            "/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "ws"},
            headers={
                "Authorization": "Bearer valid-token",
                "X-Fangorn-Workspace": "ws-test",
            },
        )

        assert response.json()["error_code"] == "WORKSPACE_ACCESS_DENIED"
        row = self._audited(audit_store)
        assert row["workspace_id"] == "ws-test"
        assert row["principal_id"] == "user-123"

    def test_unverified_caller_is_not_recorded_against_a_workspace(
        self, client, audit_store, mock_jwt_validator
    ):
        """An invalid token cannot write rows into a workspace's audit log."""
        mock_jwt_validator.validate.side_effect = JWTValidationError("bad")

        response = client.post(
            "/api/v1/authorize",
            json={"subject": "victim", "action": "read", "resource": "ws"},
            headers={
                "Authorization": "Bearer forged",
                "X-Fangorn-Workspace": "ws-test",
            },
        )

        assert response.json()["authorized"] is False
        assert self._audited(audit_store)["workspace_id"] is None

    def test_execution_token_denial_uses_the_token_workspace(
        self, client, audit_store, token_signer, mock_workspace_store
    ):
        mock_workspace_store.get_user_role = AsyncMock(return_value=None)
        exec_token = token_signer.sign(
            subject="user-removed", workspace_id="ws-123", scopes=["read"]
        )

        response = client.post(
            "/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "datasets"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.json()["error_code"] == "WORKSPACE_ACCESS_DENIED"
        row = self._audited(audit_store)
        assert row["workspace_id"] == "ws-123"
        assert row["principal_id"] == "user-removed"

    def test_system_execution_token_denial_records_no_workspace(
        self, client, audit_store, token_signer, mock_permission_store
    ):
        """``"system"`` is not a workspace, so it is never filed as one."""
        mock_permission_store.check_permission = AsyncMock(return_value=None)
        exec_token = token_signer.sign(
            subject="svc-worker", workspace_id="system", scopes=["read"]
        )

        response = client.post(
            "/api/v1/authorize",
            json={"subject": "", "action": "read", "resource": "tool:query"},
            headers={"Authorization": f"Bearer {exec_token}"},
        )

        assert response.json()["authorized"] is False
        row = self._audited(audit_store)
        assert row["workspace_id"] is None
        assert row["principal_id"] == "svc-worker"


class TestAnUnattendedTokenIsHeldToItsScopes:
    """The owner's role answers for a run; the run's scopes cap what it may do.

    A scheduled run's token holds ``read`` and ``execute``, so ``/authorize``
    refuses it ``write`` even though its owner may write.
    """

    @pytest.fixture
    def run_token(self, token_signer) -> str:
        return token_signer.sign(
            subject="user-owner",
            workspace_id="ws-123",
            scopes=sorted(SCHEDULED_EXECUTION_SCOPES),
            delegate_id=SCHEDULER_DELEGATE_ID,
        )

    def _authorize(self, client, token: str, **body) -> dict:
        response = client.post(
            "/api/v1/authorize",
            json={"subject": "", "resource": "dataset:ds-1", **body},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200, response.text
        return response.json()

    def test_write_is_refused(self, client, run_token, mock_permission_store):
        data = self._authorize(client, run_token, action="write")

        assert data["authorized"] is False
        assert data["error_code"] == "SCOPE_NOT_GRANTED"
        assert data["reason"] == "Missing required scope: write"
        mock_permission_store.check_permission.assert_not_awaited()

    @pytest.mark.parametrize("action", ["read", "execute"])
    def test_what_it_was_minted_for_is_granted(self, client, run_token, action):
        assert self._authorize(client, run_token, action=action)["authorized"]

    def test_workspace_resolution_names_no_action_to_check(self, client, run_token):
        assert self._authorize(client, run_token, action="", resource="workspace")[
            "authorized"
        ]

    def test_a_run_writes_its_output_into_an_object_it_may_write(
        self, client, run_token, mock_permission_store
    ):
        data = self._authorize(client, run_token, action="write_output")

        assert data["authorized"] is True
        assert mock_permission_store.check_permission.await_args.kwargs["action"] == (
            "write"
        )

    def test_writing_output_still_needs_the_objects_write_grant(
        self, client, run_token, mock_permission_store
    ):
        mock_permission_store.check_permission = AsyncMock(return_value=None)

        assert not self._authorize(client, run_token, action="write_output")[
            "authorized"
        ]

    def test_writing_output_still_needs_a_role_that_writes(
        self, client, run_token, mock_workspace_store
    ):
        mock_workspace_store.get_user_role = AsyncMock(return_value="viewer")

        data = self._authorize(client, run_token, action="write_output")

        assert data["authorized"] is False
        assert data["reason"] == "Access denied"

    def test_an_action_that_names_no_scope_it_holds_is_refused(
        self, client, token_signer
    ):
        service = token_signer.sign(
            subject="service:entmoot-worker",
            workspace_id="system",
            scopes=["worker:execute"],
        )

        data = self._authorize(client, service, action="delete", resource="data")

        assert data["authorized"] is False
        assert data["error_code"] == "SCOPE_NOT_GRANTED"

    @pytest.mark.parametrize("action", ["read", "write"])
    def test_a_browser_session_is_decided_by_role_as_before(
        self, client, token_signer, mock_workspace_store, action
    ):
        mock_workspace_store.get_platform_role = AsyncMock(return_value="user")
        browser = token_signer.sign(
            subject="user-member",
            workspace_id="ws-123",
            scopes=["user"],
            interactive=True,
        )

        assert self._authorize(client, browser, action=action)["authorized"]
