"""Tests for audit log API routes.

Verifies read-only audit query endpoint with owner role requirement.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.warden.api.routes.audit import router as audit_router
from fangorn.warden.auth.jwt_validator import JWTClaims
from fangorn.warden.models.audit import AuditEvent


def _make_event(**overrides) -> AuditEvent:
    """Helper to create an AuditEvent with defaults."""
    now = datetime.now(UTC)
    defaults = {
        "id": "audit-abc123",
        "event_time": now,
        "principal_id": "user-1",
        "principal_type": "user",
        "workspace_id": "ws-test",
        "action": "execute",
        "resource": "tool:esri.Query",
        "decision": "allowed",
        "reason": "Access granted",
        "request_id": "req-123",
    }
    defaults.update(overrides)
    return AuditEvent(**defaults)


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
        return_value=MagicMock(id="ws-test", archived_at=None)
    )
    store.get_user_role = AsyncMock(return_value="owner")
    return store


@pytest.fixture
def mock_audit_store():
    store = MagicMock()
    store.query_events = AsyncMock(return_value=([], 0))
    return store


@pytest.fixture
def app(mock_jwt_validator, mock_workspace_store, mock_audit_store):
    app = FastAPI()
    app.include_router(audit_router, prefix="/api/v1")
    app.state.jwt_validator = mock_jwt_validator
    app.state.jwks_ready = True
    app.state.workspace_store = mock_workspace_store
    app.state.audit_store = mock_audit_store
    return app


@pytest.fixture
def client(app):
    return TestClient(app)


class TestQueryAuditEvents:
    """Tests for GET /workspaces/{ws_id}/audit."""

    def test_returns_events(self, client, mock_audit_store):
        events = [_make_event(id="audit-1"), _make_event(id="audit-2")]
        mock_audit_store.query_events = AsyncMock(return_value=(events, 2))

        response = client.get(
            "/api/v1/workspaces/ws-test/audit",
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["total"] == 2
        assert len(data["events"]) == 2

    def test_filters_by_decision(self, client, mock_audit_store):
        mock_audit_store.query_events = AsyncMock(return_value=([], 0))

        response = client.get(
            "/api/v1/workspaces/ws-test/audit?decision=denied",
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 200
        mock_audit_store.query_events.assert_called_once_with(
            workspace_id="ws-test",
            principal_id=None,
            decision="denied",
            limit=50,
            offset=0,
        )

    def test_non_owner_denied(self, client, mock_workspace_store):
        """Non-owner cannot query audit events."""
        mock_workspace_store.get_user_role = AsyncMock(return_value="viewer")

        response = client.get(
            "/api/v1/workspaces/ws-test/audit",
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 403

    def test_store_unavailable(self, client, app):
        """Returns 503 when audit store is not available."""
        app.state.audit_store = None

        response = client.get(
            "/api/v1/workspaces/ws-test/audit",
            headers={"Authorization": "Bearer valid-jwt"},
        )
        assert response.status_code == 503
