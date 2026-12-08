"""Tests for resource permissions API routes.

Verifies CRUD endpoints, privilege escalation prevention,
fail-closed check endpoint, and permission scoping.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood.models.delegation import (
    SCHEDULED_EXECUTION_SCOPES,
    SCHEDULER_DELEGATE_ID,
)
from fangorn.warden.api.routes.permissions import router as permissions_router
from fangorn.warden.auth.jwt_validator import JWTClaims
from fangorn.warden.auth.signing import TokenSigner
from fangorn.warden.models.permissions import ResourcePermission


def _make_permission(**overrides) -> ResourcePermission:
    """Helper to create a ResourcePermission with defaults."""
    defaults = {
        "id": "perm-abc123",
        "workspace_id": "ws-test",
        "subject_id": "user-1",
        "subject_type": "user",
        "action": "execute",
        "resource_type": "tool",
        "resource_id": "esri.Query",
        "granted_by": "owner-1",
        "expires_at": None,
        "created_at": datetime.now(UTC),
        "revoked_at": None,
        "conditions": {},
    }
    defaults.update(overrides)
    return ResourcePermission(**defaults)


@pytest.fixture
def mock_jwt_validator():
    validator = MagicMock()
    validator.validate.return_value = JWTClaims(
        sub="owner-1",
        exp=9999999999,
        iss="http://keycloak/realms/fangorn",
    )

    async def _validate_async(token):
        return validator.validate(token)

    validator.validate_async = AsyncMock(side_effect=_validate_async)
    return validator


@pytest.fixture
def mock_workspace_store():
    store = MagicMock()
    store.get_workspace = AsyncMock(
        return_value=MagicMock(
            id="ws-test",
            archived_at=None,
        )
    )
    # Default: owner role (has manage permission)
    store.get_user_role = AsyncMock(return_value="owner")
    return store


@pytest.fixture
def mock_permission_store():
    store = MagicMock()
    store.create_permission = AsyncMock(return_value=_make_permission())
    store.get_permission = AsyncMock(return_value=_make_permission())
    store.list_permissions = AsyncMock(return_value=([], 0))
    store.revoke_permission = AsyncMock(return_value=True)
    store.check_permission = AsyncMock(return_value=None)
    store.has_any_permissions = AsyncMock(return_value=False)
    return store


@pytest.fixture
def app(mock_jwt_validator, mock_workspace_store, mock_permission_store):
    app = FastAPI()
    app.include_router(permissions_router, prefix="/api/v1")
    app.state.jwt_validator = mock_jwt_validator
    app.state.jwks_ready = True
    app.state.workspace_store = mock_workspace_store
    app.state.permission_store = mock_permission_store
    return app


@pytest.fixture
def client(app):
    return TestClient(app)


class TestCreatePermission:
    """Tests for POST /workspaces/{ws_id}/permissions."""

    def test_create_succeeds_for_manager(self, client):
        response = client.post(
            "/api/v1/workspaces/ws-test/permissions",
            json={
                "subject_id": "user-1",
                "subject_type": "user",
                "action": "execute",
                "resource_type": "tool",
                "resource_id": "esri.Query",
            },
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 201
        data = response.json()
        assert data["permission"]["id"] == "perm-abc123"
        assert data["permission"]["action"] == "execute"

    def test_privilege_escalation_denied(self, client, mock_workspace_store):
        """Viewer role cannot grant 'manage' permission."""
        mock_workspace_store.get_user_role = AsyncMock(return_value="viewer")

        response = client.post(
            "/api/v1/workspaces/ws-test/permissions",
            json={
                "subject_id": "user-2",
                "action": "manage",
                "resource_type": "tool",
                "resource_id": "*",
            },
            headers={"Authorization": "Bearer valid-jwt"},
        )
        # viewer doesn't have manage permission → 403 from require_workspace_manager
        assert response.status_code == 403

    def test_member_cannot_grant_manage(self, client, mock_workspace_store):
        """Member role can't grant manage because they don't have it."""
        mock_workspace_store.get_user_role = AsyncMock(return_value="member")

        response = client.post(
            "/api/v1/workspaces/ws-test/permissions",
            json={
                "subject_id": "user-2",
                "action": "manage",
                "resource_type": "tool",
                "resource_id": "*",
            },
            headers={"Authorization": "Bearer valid-jwt"},
        )
        # member doesn't have manage permission → 403 from require_workspace_manager
        assert response.status_code == 403

    def test_no_auth_returns_422(self, client):
        """Missing Authorization header returns validation error."""
        response = client.post(
            "/api/v1/workspaces/ws-test/permissions",
            json={
                "subject_id": "user-1",
                "action": "read",
                "resource_type": "dataset",
                "resource_id": "*",
            },
        )
        assert response.status_code == 422

    def test_503_when_permission_store_unavailable(
        self, app, mock_jwt_validator, mock_workspace_store
    ):
        """Returns 503 when permission store is not initialized."""
        # Remove permission store from app state
        del app.state.permission_store
        client = TestClient(app)

        response = client.post(
            "/api/v1/workspaces/ws-test/permissions",
            json={
                "subject_id": "user-1",
                "action": "read",
                "resource_type": "tool",
                "resource_id": "*",
            },
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 503


class TestListPermissions:
    """Tests for GET /workspaces/{ws_id}/permissions."""

    def test_list_empty(self, client):
        response = client.get(
            "/api/v1/workspaces/ws-test/permissions",
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["items"] == []
        assert data["has_more"] is False

    def test_list_with_filters(self, client, mock_permission_store):
        perm = _make_permission()
        mock_permission_store.list_permissions = AsyncMock(return_value=([perm], 1))

        response = client.get(
            "/api/v1/workspaces/ws-test/permissions",
            params={"resource_type": "tool"},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 1

    def test_non_member_denied(self, client, mock_workspace_store):
        mock_workspace_store.get_user_role = AsyncMock(return_value=None)

        response = client.get(
            "/api/v1/workspaces/ws-test/permissions",
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 403

    def test_member_role_denied(self, client, mock_workspace_store):
        """Members cannot list permissions — requires manage access."""
        mock_workspace_store.get_user_role = AsyncMock(return_value="member")

        response = client.get(
            "/api/v1/workspaces/ws-test/permissions",
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 403

    def test_viewer_role_denied(self, client, mock_workspace_store):
        """Viewers cannot list permissions — requires manage access."""
        mock_workspace_store.get_user_role = AsyncMock(return_value="viewer")

        response = client.get(
            "/api/v1/workspaces/ws-test/permissions",
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 403


class TestRevokePermission:
    """Tests for DELETE /workspaces/{ws_id}/permissions/{perm_id}."""

    def test_revoke_succeeds(self, client, mock_permission_store):
        response = client.delete(
            "/api/v1/workspaces/ws-test/permissions/perm-abc123",
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 204

    def test_revoke_wrong_workspace(self, client, mock_permission_store):
        """Permission from different workspace cannot be revoked."""
        perm = _make_permission(workspace_id="ws-other")
        mock_permission_store.get_permission = AsyncMock(return_value=perm)

        response = client.delete(
            "/api/v1/workspaces/ws-test/permissions/perm-abc123",
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 404

    def test_revoke_already_revoked(self, client, mock_permission_store):
        perm = _make_permission(revoked_at=datetime.now(UTC))
        mock_permission_store.get_permission = AsyncMock(return_value=perm)

        response = client.delete(
            "/api/v1/workspaces/ws-test/permissions/perm-abc123",
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 400

    def test_revoke_not_found(self, client, mock_permission_store):
        mock_permission_store.get_permission = AsyncMock(return_value=None)

        response = client.delete(
            "/api/v1/workspaces/ws-test/permissions/perm-nonexistent",
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 404


class TestCheckPermission:
    """Tests for POST /workspaces/{ws_id}/permissions/check."""

    def test_check_allowed(self, client, mock_permission_store):
        mock_permission_store.check_permission = AsyncMock(return_value="perm-match")

        response = client.post(
            "/api/v1/workspaces/ws-test/permissions/check",
            json={
                "subject_id": "user-1",
                "action": "execute",
                "resource_type": "tool",
                "resource_id": "esri.Query",
            },
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["allowed"] is True
        assert data["matched_permission_id"] == "perm-match"

    def test_check_denied(self, client, mock_permission_store):
        """No matching grant → denied (fail-closed)."""
        mock_permission_store.check_permission = AsyncMock(return_value=None)

        response = client.post(
            "/api/v1/workspaces/ws-test/permissions/check",
            json={
                "subject_id": "user-1",
                "action": "execute",
                "resource_type": "tool",
                "resource_id": "esri.Query",
            },
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["allowed"] is False
        assert "No matching permission" in data["reason"]

    def test_check_denied_even_with_no_permissions_defined(
        self, client, mock_permission_store
    ):
        """No permissions defined for resource type still denies (zero trust)."""
        mock_permission_store.check_permission = AsyncMock(return_value=None)

        response = client.post(
            "/api/v1/workspaces/ws-test/permissions/check",
            json={
                "subject_id": "user-1",
                "action": "execute",
                "resource_type": "unpermissioned_type",
                "resource_id": "anything",
            },
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["allowed"] is False


class TestBatchCheckPermission:
    """Tests for POST /workspaces/{ws_id}/permissions/check/batch."""

    def test_batch_check_mixed_results(self, client, mock_permission_store):
        mock_permission_store.check_permissions_batch = AsyncMock(
            return_value=["perm-1", None, "perm-3"]
        )

        response = client.post(
            "/api/v1/workspaces/ws-test/permissions/check/batch",
            json={
                "checks": [
                    {
                        "subject_id": "user-1",
                        "action": "read",
                        "resource_type": "dataset",
                        "resource_id": "ds-1",
                    },
                    {
                        "subject_id": "user-1",
                        "action": "write",
                        "resource_type": "dataset",
                        "resource_id": "ds-2",
                    },
                    {
                        "subject_id": "user-1",
                        "action": "read",
                        "resource_type": "dataset",
                        "resource_id": "ds-3",
                    },
                ],
            },
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        data = response.json()
        results = data["results"]
        assert len(results) == 3
        assert results[0]["allowed"] is True
        assert results[0]["matched_permission_id"] == "perm-1"
        assert results[1]["allowed"] is False
        assert results[1]["matched_permission_id"] is None
        assert results[2]["allowed"] is True

    def test_batch_check_with_roles(self, client, mock_permission_store):
        mock_permission_store.check_permissions_batch = AsyncMock(
            return_value=["perm-role"]
        )

        response = client.post(
            "/api/v1/workspaces/ws-test/permissions/check/batch",
            json={
                "checks": [
                    {
                        "subject_id": "user-1",
                        "action": "read",
                        "resource_type": "dataset",
                        "resource_id": "ds-1",
                    },
                ],
                "subject_roles": ["viewer"],
            },
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        results = response.json()["results"]
        assert len(results) == 1
        assert results[0]["allowed"] is True

    def test_batch_check_empty_checks_rejected(self, client):
        response = client.post(
            "/api/v1/workspaces/ws-test/permissions/check/batch",
            json={"checks": []},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 422

    def test_batch_check_over_limit_rejected(self, client):
        checks = [
            {
                "subject_id": "user-1",
                "action": "read",
                "resource_type": "dataset",
                "resource_id": f"ds-{i}",
            }
            for i in range(101)
        ]
        response = client.post(
            "/api/v1/workspaces/ws-test/permissions/check/batch",
            json={"checks": checks},
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 422


class TestAScheduledRunCannotChangePermissions:
    """Granting or revoking is a person's change; a run's token lacks ``write``.

    The run acts as its owner, so the owner's role alone would let it through.
    """

    @pytest.fixture
    def run_headers(self, client) -> dict[str, str]:
        signer = TokenSigner()
        client.app.state.token_signer = signer
        token = signer.sign(
            subject="owner-1",
            workspace_id="ws-test",
            scopes=sorted(SCHEDULED_EXECUTION_SCOPES),
            delegate_id=SCHEDULER_DELEGATE_ID,
        )
        return {"Authorization": f"Bearer {token}"}

    @pytest.mark.parametrize(
        ("method", "path", "body"),
        [
            (
                "POST",
                "/api/v1/workspaces/ws-test/permissions",
                {
                    "subject_id": "user-1",
                    "subject_type": "user",
                    "action": "execute",
                    "resource_type": "tool",
                    "resource_id": "esri.Query",
                },
            ),
            ("DELETE", "/api/v1/workspaces/ws-test/permissions/perm-abc123", None),
        ],
        ids=["create", "revoke"],
    )
    def test_the_run_is_refused(
        self, client, mock_permission_store, run_headers, method, path, body
    ):
        response = client.request(method, path, json=body, headers=run_headers)

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "Missing required scope: write"
        mock_permission_store.create_permission.assert_not_awaited()
        mock_permission_store.revoke_permission.assert_not_awaited()
