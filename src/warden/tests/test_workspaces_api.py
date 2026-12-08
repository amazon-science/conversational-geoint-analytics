"""Tests for workspace API routes.

These tests verify the workspace CRUD endpoints:
- GET /api/v1/workspaces - list user's workspaces
- POST /api/v1/workspaces - create workspace
- GET /api/v1/workspaces/{id} - get workspace details
- PATCH /api/v1/workspaces/{id} - update workspace
- DELETE /api/v1/workspaces/{id} - soft delete workspace
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models.delegation import (
    SCHEDULED_EXECUTION_SCOPES,
    SCHEDULER_DELEGATE_ID,
)
from fangorn.warden.api.routes.workspaces import router
from fangorn.warden.auth.jwt_validator import JWTClaims
from fangorn.warden.auth.signing import TokenSigner
from fangorn.warden.models.workspace import (
    Workspace,
    WorkspaceListResponse,
    WorkspaceSummary,
)


@pytest.fixture
def mock_jwt_validator():
    """Create a mock JWT validator."""
    validator = MagicMock()
    validator.validate.return_value = JWTClaims(
        sub="user-123",
        exp=int(datetime.now(UTC).timestamp()) + 3600,
        iss="http://keycloak/realms/fangorn",
    )

    async def _validate_async(token):
        return validator.validate(token)

    validator.validate_async = AsyncMock(side_effect=_validate_async)
    return validator


@pytest.fixture
def mock_workspace_store():
    """Create a mock workspace store."""
    store = MagicMock()
    store.list_workspaces_for_user = AsyncMock(
        return_value=WorkspaceListResponse(workspaces=[], total=0)
    )
    store.create_workspace_with_owner = AsyncMock(return_value="ws-new-123")
    store.get_workspace = AsyncMock(return_value=None)
    store.update_workspace = AsyncMock(return_value=None)
    store.delete_workspace = AsyncMock(return_value=True)
    store.get_user_role = AsyncMock(return_value=None)
    return store


@pytest.fixture
def app(mock_jwt_validator, mock_workspace_store):
    """Create test app with mocked dependencies."""
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.jwt_validator = mock_jwt_validator
    app.state.jwks_ready = True
    app.state.workspace_store = mock_workspace_store
    return app


@pytest.fixture
def client(app):
    """Create test client."""
    return TestClient(app)


class TestListWorkspaces:
    """Tests for GET /api/v1/workspaces."""

    def test_returns_user_workspaces(self, client, mock_workspace_store):
        """Test list workspaces returns user's workspaces."""
        now = datetime.now(UTC)
        workspaces = [
            WorkspaceSummary(
                id="ws-abc",
                name="Workspace A",
                role="owner",
                member_count=3,
                created_at=now,
            ),
        ]
        mock_workspace_store.list_workspaces_for_user.return_value = (
            WorkspaceListResponse(workspaces=workspaces, total=1)
        )

        response = client.get(
            "/api/v1/workspaces",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 1
        assert data["items"][0]["id"] == "ws-abc"
        assert data["items"][0]["role"] == "owner"
        assert data["has_more"] is False
        assert data["next_cursor"] is None

    def test_lower_case_bearer_is_accepted(self, client, mock_jwt_validator):
        """Route guards match the scheme case-insensitively."""
        response = client.get(
            "/api/v1/workspaces",
            headers={"Authorization": "bearer valid-token"},
        )

        assert response.status_code == 200
        mock_jwt_validator.validate.assert_called_once_with("valid-token")

    @pytest.mark.parametrize("header", ["valid-token", "Basic dXNlcjpwYXNz"])
    def test_non_bearer_header_returns_401(self, client, mock_jwt_validator, header):
        """A bare token or another scheme carries no Bearer token."""
        response = client.get("/api/v1/workspaces", headers={"Authorization": header})

        assert response.status_code == 401
        mock_jwt_validator.validate.assert_not_called()

    def test_public_type_filter_returns_400(self, client, mock_workspace_store):
        """``workspace_type=public`` is no longer a valid filter."""
        response = client.get(
            "/api/v1/workspaces",
            params={"workspace_type": "public"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 400
        mock_workspace_store.list_workspaces_for_user.assert_not_called()

    def test_requires_authentication(self, client):
        """Test list workspaces requires auth."""
        response = client.get("/api/v1/workspaces")
        assert response.status_code == 422  # Missing header


class TestCreateWorkspace:
    """Tests for POST /api/v1/workspaces."""

    def test_creates_workspace_with_owner(self, client, mock_workspace_store):
        """Test create workspace makes caller owner."""
        now = datetime.now(UTC)
        mock_workspace_store.get_workspace.return_value = Workspace(
            id="ws-new-123",
            name="New Workspace",
            workspace_type="team",
            owner_id="user-123",
            created_at=now,
        )

        response = client.post(
            "/api/v1/workspaces",
            json={"name": "New Workspace"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 201
        data = response.json()
        assert data["workspace"]["id"] == "ws-new-123"
        assert data["workspace"]["owner_id"] == "user-123"
        mock_workspace_store.create_workspace_with_owner.assert_called_once()


class TestGetWorkspace:
    """Tests for GET /api/v1/workspaces/{id}."""

    def test_returns_workspace_for_member(self, client, mock_workspace_store):
        """Test get workspace returns details for member."""
        now = datetime.now(UTC)
        mock_workspace_store.get_workspace.return_value = Workspace(
            id="ws-abc",
            name="Test Workspace",
            workspace_type="team",
            owner_id="user-123",
            created_at=now,
        )
        mock_workspace_store.get_user_role.return_value = "member"

        response = client.get(
            "/api/v1/workspaces/ws-abc",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == "ws-abc"

    def test_returns_403_for_non_member(self, client, mock_workspace_store):
        """Test get workspace returns 403 for non-member."""
        now = datetime.now(UTC)
        mock_workspace_store.get_workspace.return_value = Workspace(
            id="ws-abc",
            name="Test Workspace",
            workspace_type="team",
            owner_id="other-user",
            created_at=now,
        )
        mock_workspace_store.get_user_role.return_value = None

        response = client.get(
            "/api/v1/workspaces/ws-abc",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 403

    def test_returns_404_for_missing(self, client, mock_workspace_store):
        """Test get workspace returns 404 for non-existent."""
        mock_workspace_store.get_workspace.return_value = None

        response = client.get(
            "/api/v1/workspaces/ws-nonexistent",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 404


class TestUpdateWorkspace:
    """Tests for PATCH /api/v1/workspaces/{id}."""

    def test_updates_workspace_for_owner(self, client, mock_workspace_store):
        """Test update workspace succeeds for owner."""
        now = datetime.now(UTC)
        mock_workspace_store.get_workspace.return_value = Workspace(
            id="ws-abc",
            name="Test Workspace",
            workspace_type="team",
            owner_id="user-123",
            created_at=now,
        )
        mock_workspace_store.get_user_role.return_value = "owner"
        mock_workspace_store.update_workspace.return_value = Workspace(
            id="ws-abc",
            name="Updated Name",
            workspace_type="team",
            owner_id="user-123",
            created_at=now,
        )

        response = client.patch(
            "/api/v1/workspaces/ws-abc",
            json={"name": "Updated Name"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["name"] == "Updated Name"

    def test_returns_403_for_member(self, client, mock_workspace_store):
        """Test update workspace returns 403 for member (no manage permission)."""
        now = datetime.now(UTC)
        mock_workspace_store.get_workspace.return_value = Workspace(
            id="ws-abc",
            name="Test Workspace",
            workspace_type="team",
            owner_id="other-user",
            created_at=now,
        )
        mock_workspace_store.get_user_role.return_value = "member"

        response = client.patch(
            "/api/v1/workspaces/ws-abc",
            json={"name": "Updated Name"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 403
        assert "Manage access required" in response.json()["detail"]

    def test_returns_403_for_viewer(self, client, mock_workspace_store):
        """Test update workspace returns 403 for viewer (no manage permission)."""
        now = datetime.now(UTC)
        mock_workspace_store.get_workspace.return_value = Workspace(
            id="ws-abc",
            name="Test Workspace",
            workspace_type="team",
            owner_id="other-user",
            created_at=now,
        )
        mock_workspace_store.get_user_role.return_value = "viewer"

        response = client.patch(
            "/api/v1/workspaces/ws-abc",
            json={"name": "Updated Name"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 403
        assert "Manage access required" in response.json()["detail"]


class TestDeleteWorkspace:
    """Tests for DELETE /api/v1/workspaces/{id}."""

    def test_deletes_workspace_for_owner(self, client, mock_workspace_store):
        """Test delete workspace succeeds for owner."""
        now = datetime.now(UTC)
        mock_workspace_store.get_workspace.return_value = Workspace(
            id="ws-abc",
            name="Test Workspace",
            workspace_type="team",
            owner_id="user-123",
            created_at=now,
        )
        mock_workspace_store.get_user_role.return_value = "owner"

        response = client.delete(
            "/api/v1/workspaces/ws-abc",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 204
        mock_workspace_store.delete_workspace.assert_called_once_with("ws-abc")

    def test_returns_403_for_member(self, client, mock_workspace_store):
        """Test delete workspace returns 403 for member (no manage permission)."""
        now = datetime.now(UTC)
        mock_workspace_store.get_workspace.return_value = Workspace(
            id="ws-abc",
            name="Test Workspace",
            workspace_type="team",
            owner_id="other-user",
            created_at=now,
        )
        mock_workspace_store.get_user_role.return_value = "member"

        response = client.delete(
            "/api/v1/workspaces/ws-abc",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 403
        assert "Manage access required" in response.json()["detail"]

    def test_returns_403_for_viewer(self, client, mock_workspace_store):
        """Test delete workspace returns 403 for viewer (no manage permission)."""
        now = datetime.now(UTC)
        mock_workspace_store.get_workspace.return_value = Workspace(
            id="ws-abc",
            name="Test Workspace",
            workspace_type="team",
            owner_id="other-user",
            created_at=now,
        )
        mock_workspace_store.get_user_role.return_value = "viewer"

        response = client.delete(
            "/api/v1/workspaces/ws-abc",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 403
        assert "Manage access required" in response.json()["detail"]


class TestCreateWorkspaceType:
    """Which workspace types POST /workspaces accepts."""

    @pytest.fixture
    def mock_workspace_store(self):
        """Create a mock workspace store."""
        store = MagicMock()
        store.list_workspaces_for_user = AsyncMock(
            return_value=WorkspaceListResponse(workspaces=[], total=0)
        )
        store.create_workspace_with_owner = AsyncMock(return_value="ws-pub-123")
        store.get_workspace = AsyncMock(return_value=None)
        store.update_workspace = AsyncMock(return_value=None)
        store.delete_workspace = AsyncMock(return_value=True)
        store.get_user_role = AsyncMock(return_value=None)
        return store

    def _make_app(self, mock_jwt_validator, mock_workspace_store):
        """Create a test app with the active provider-aware validator."""
        test_app = FastAPI()
        test_app.include_router(router, prefix="/api/v1")
        test_app.state.jwt_validator = mock_jwt_validator
        test_app.state.jwks_ready = True
        test_app.state.workspace_store = mock_workspace_store
        return test_app

    def test_public_workspace_type_rejected_even_for_admin(self, mock_workspace_store):
        """There are no public workspaces; the type no longer validates."""
        now = datetime.now(UTC)
        validator = MagicMock()
        validator.validate.return_value = JWTClaims(
            sub="admin-user",
            exp=int(now.timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
            platform_roles=["admin"],
        )
        validator.validate_async = AsyncMock(
            side_effect=lambda t: validator.validate(t)
        )

        client = TestClient(self._make_app(validator, mock_workspace_store))
        response = client.post(
            "/api/v1/workspaces",
            json={"name": "Public Dataset Hub", "workspace_type": "public"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 422
        mock_workspace_store.create_workspace_with_owner.assert_not_called()

    def test_create_team_workspace_no_admin_required(self, mock_workspace_store):
        """Test non-admin user can create team workspace without admin role (201)."""
        now = datetime.now(UTC)
        non_admin_validator = MagicMock()
        non_admin_validator.validate.return_value = JWTClaims(
            sub="regular-user",
            exp=int(now.timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
            platform_roles=[],
        )
        non_admin_validator.validate_async = AsyncMock(
            side_effect=lambda t: non_admin_validator.validate(t)
        )

        mock_workspace_store.get_workspace.return_value = Workspace(
            id="ws-new-123",
            name="Team Workspace",
            workspace_type="team",
            owner_id="regular-user",
            created_at=now,
        )
        mock_workspace_store.create_workspace_with_owner.return_value = "ws-new-123"

        app = self._make_app(non_admin_validator, mock_workspace_store)
        client = TestClient(app)

        response = client.post(
            "/api/v1/workspaces",
            json={"name": "Team Workspace", "workspace_type": "team"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 201
        data = response.json()
        assert data["workspace"]["workspace_type"] == "team"
        mock_workspace_store.create_workspace_with_owner.assert_called_once()

    def test_create_personal_workspace_rejected(self, mock_workspace_store):
        """Personal workspaces cannot be created via API — only auto-provisioned."""
        now = datetime.now(UTC)
        validator = MagicMock()
        validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(now.timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
            platform_roles=["admin"],
        )
        validator.validate_async = AsyncMock(
            side_effect=lambda t: validator.validate(t)
        )

        app = self._make_app(validator, mock_workspace_store)
        client = TestClient(app)

        response = client.post(
            "/api/v1/workspaces",
            json={"name": "My Personal", "workspace_type": "personal"},
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 403
        assert "POST /workspaces/personal" in response.json()["detail"]
        mock_workspace_store.create_workspace_with_owner.assert_not_called()


class TestEnsurePersonalWorkspaceRoute:
    """POST /workspaces/personal returns the caller's personal workspace."""

    @pytest.fixture
    def mock_workspace_store(self):
        store = MagicMock()
        store.ensure_personal_workspace = AsyncMock(return_value=("ws-me", False))
        store.get_workspace = AsyncMock(
            return_value=Workspace(
                id="ws-me",
                name="Personal",
                workspace_type="personal",
                owner_id="user-123",
                created_at=datetime.now(UTC),
            )
        )
        return store

    @pytest.fixture
    def client(self, mock_workspace_store):
        validator = MagicMock()
        validator.validate.return_value = JWTClaims(
            sub="user-123",
            exp=int(datetime.now(UTC).timestamp()) + 3600,
            iss="http://keycloak/realms/fangorn",
        )
        validator.validate_async = AsyncMock(
            side_effect=lambda t: validator.validate(t)
        )
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.jwt_validator = validator
        app.state.jwks_ready = True
        app.state.workspace_store = mock_workspace_store
        return TestClient(app)

    @pytest.mark.parametrize(
        ("created", "expected_status"), [(True, 201), (False, 200)]
    )
    def test_reports_whether_this_call_provisioned_it(
        self, client, mock_workspace_store, created, expected_status
    ):
        mock_workspace_store.ensure_personal_workspace.return_value = (
            "ws-me",
            created,
        )

        response = client.post(
            "/api/v1/workspaces/personal",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == expected_status
        assert response.json()["workspace"]["id"] == "ws-me"
        assert response.json()["workspace"]["workspace_type"] == "personal"
        mock_workspace_store.ensure_personal_workspace.assert_awaited_once_with(
            "user-123"
        )

    @pytest.mark.parametrize(
        ("subject", "interactive"),
        [("service:roots-mlops-training", False), ("user-123", True)],
    )
    def test_refuses_a_warden_execution_token(
        self, client, mock_workspace_store, subject, interactive
    ):
        signer = TokenSigner()
        client.app.state.token_signer = signer
        token = signer.sign(
            subject=subject,
            workspace_id="ws-bound",
            scopes=["service"],
            interactive=interactive,
        )

        response = client.post(
            "/api/v1/workspaces/personal",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 403
        mock_workspace_store.ensure_personal_workspace.assert_not_awaited()
        mock_workspace_store.get_workspace.assert_not_awaited()

    def test_identity_token_still_provisions_when_a_signer_is_wired(
        self, client, mock_workspace_store
    ):
        client.app.state.token_signer = TokenSigner()

        response = client.post(
            "/api/v1/workspaces/personal",
            headers={"Authorization": "Bearer identity-token"},
        )

        assert response.status_code == 200
        mock_workspace_store.ensure_personal_workspace.assert_awaited_once_with(
            "user-123"
        )

    def test_missing_workspace_after_provisioning_is_a_server_error(
        self, client, mock_workspace_store
    ):
        mock_workspace_store.get_workspace.return_value = None

        response = client.post(
            "/api/v1/workspaces/personal",
            headers={"Authorization": "Bearer valid-token"},
        )

        assert response.status_code == 500

    def test_rejects_an_invalid_identity(self, client, mock_workspace_store):
        from fangorn.warden.auth.exceptions import JWTValidationError

        validator = client.app.state.jwt_validator
        validator.validate.side_effect = JWTValidationError("bad signature")

        response = client.post(
            "/api/v1/workspaces/personal",
            headers={"Authorization": "Bearer forged"},
        )

        assert response.status_code == 401
        mock_workspace_store.ensure_personal_workspace.assert_not_awaited()


class TestAScheduledRunCannotManageAWorkspace:
    """A person's change needs ``write``, which a scheduled run's token lacks.

    The run acts as its owner, so the owner's role alone would let it through.
    """

    @pytest.fixture
    def owned(self, client, mock_workspace_store):
        workspace = Workspace(
            id="ws-abc",
            name="Test Workspace",
            workspace_type="team",
            owner_id="user-123",
            created_at=datetime.now(UTC),
        )
        mock_workspace_store.get_workspace.return_value = workspace
        mock_workspace_store.update_workspace.return_value = workspace
        mock_workspace_store.get_user_role.return_value = "owner"
        client.app.state.token_signer = TokenSigner()
        return client

    @pytest.mark.parametrize(
        ("method", "path", "body"),
        [
            ("POST", "/api/v1/workspaces", {"name": "Spawned"}),
            ("PATCH", "/api/v1/workspaces/ws-abc", {"name": "Renamed"}),
            ("DELETE", "/api/v1/workspaces/ws-abc", None),
        ],
        ids=["create", "update", "delete"],
    )
    def test_the_run_is_refused(self, owned, mock_workspace_store, method, path, body):
        token = owned.app.state.token_signer.sign(
            subject="user-123",
            workspace_id="ws-abc",
            scopes=sorted(SCHEDULED_EXECUTION_SCOPES),
            delegate_id=SCHEDULER_DELEGATE_ID,
        )

        response = owned.request(
            method, path, json=body, headers={"Authorization": f"Bearer {token}"}
        )

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "Missing required scope: write"
        mock_workspace_store.create_workspace_with_owner.assert_not_awaited()
        mock_workspace_store.update_workspace.assert_not_awaited()
        mock_workspace_store.delete_workspace.assert_not_awaited()

    def test_the_refusal_is_logged_with_who_and_where(self, owned):
        """A refused Warden route leaves a trace, as every other scope refusal does."""
        token = owned.app.state.token_signer.sign(
            subject="user-123",
            workspace_id="ws-abc",
            scopes=sorted(SCHEDULED_EXECUTION_SCOPES),
            delegate_id=SCHEDULER_DELEGATE_ID,
        )
        records: list[dict] = []
        sink_id = logger.add(lambda m: records.append(m.record), level="WARNING")
        try:
            owned.delete(
                "/api/v1/workspaces/ws-abc",
                headers={"Authorization": f"Bearer {token}"},
            )
        finally:
            logger.remove(sink_id)

        (refused,) = [r for r in records if "scope missing" in r["message"]]
        assert refused["extra"]["principal_id"] == "user-123"
        assert refused["extra"]["path"] == "/api/v1/workspaces/ws-abc"

    @pytest.mark.parametrize("scopes", [["read", "write"], ["*"]])
    def test_a_token_carrying_write_is_let_through(
        self, owned, mock_workspace_store, scopes
    ):
        token = owned.app.state.token_signer.sign(
            subject="user-123", workspace_id="ws-abc", scopes=scopes
        )

        response = owned.patch(
            "/api/v1/workspaces/ws-abc",
            json={"name": "Renamed"},
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 200, response.text
        mock_workspace_store.update_workspace.assert_awaited_once()

    def test_the_owners_browser_session_manages_it_from_another_workspace(
        self, owned, mock_workspace_store
    ):
        """A browser token's scopes are its bound workspace's; the role here rules."""
        token = owned.app.state.token_signer.sign(
            subject="user-123",
            workspace_id="ws-where-they-view",
            scopes=["user", "read"],
            interactive=True,
        )

        response = owned.patch(
            "/api/v1/workspaces/ws-abc",
            json={"name": "Renamed"},
            headers={"Authorization": f"Bearer {token}"},
        )

        assert response.status_code == 200, response.text
        mock_workspace_store.update_workspace.assert_awaited_once()
