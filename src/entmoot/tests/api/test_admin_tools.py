"""Tests for the platform tool-control admin endpoints.

Pins what the surface must get right without a database: every route is
platform-admin gated (the gate reads ``request.state.auth_context``, so the
context is injected by middleware as Warden's AuthMiddleware does), a stale
revision is a 409, and bad input is a 422 that stores nothing.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.entmoot.api.routes.admin_tools import router
from fangorn.entmoot.domain.models.tool_controls import (
    ToolControlHistoryEntry,
    ToolControlSettings,
    ToolControlUpdateRequest,
    ToolRateLimit,
)
from fangorn.entmoot.domain.revisions import RevisionConflictError
from fangorn.heartwood import PlatformRole, RequestContext
from fangorn.warden.client import get_request_context


class FakeStore:
    def __init__(self, conflict: RevisionConflictError | None = None) -> None:
        self.settings = ToolControlSettings()
        self.history_rows: list[ToolControlHistoryEntry] = []
        self.conflict = conflict
        self.update_calls: list[tuple[ToolControlUpdateRequest, str]] = []

    async def get(self) -> ToolControlSettings:
        return self.settings

    async def update(
        self, request: ToolControlUpdateRequest, *, changed_by: str
    ) -> ToolControlSettings:
        self.update_calls.append((request, changed_by))
        if self.conflict is not None:
            raise self.conflict
        self.settings = ToolControlSettings(
            rate_limit=ToolRateLimit(calls_per_minute=request.calls_per_minute),
            server_rate_limits=(
                self.settings.server_rate_limits
                if request.server_rate_limits is None
                else request.server_rate_limits
            ),
            tool_rate_limits=(
                self.settings.tool_rate_limits
                if request.tool_rate_limits is None
                else request.tool_rate_limits
            ),
            revision=request.expected_revision + 1,
            updated_at=datetime(2026, 1, 1, tzinfo=UTC),
            updated_by=changed_by,
        )
        return self.settings

    async def history(
        self, *, limit: int, offset: int
    ) -> list[ToolControlHistoryEntry]:
        return self.history_rows[offset : offset + limit]


def _context(role: PlatformRole, principal: str) -> RequestContext:
    return RequestContext(
        principal_id=principal,
        principal_type="user",
        workspace_id="ws-1",
        auth_token="tok",
        platform_role=role,
    )


def _client(role: PlatformRole = PlatformRole.ADMIN, store=None) -> TestClient:
    context = _context(role, "admin-1")
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.tool_settings_store = store or FakeStore()

    @app.middleware("http")
    async def inject_context(request, call_next):
        request.state.auth_context = context
        return await call_next(request)

    app.dependency_overrides[get_request_context] = lambda: context
    return TestClient(app)


def _entry(entry_id: int) -> ToolControlHistoryEntry:
    return ToolControlHistoryEntry(
        id=entry_id,
        revision=entry_id,
        rate_limit=ToolRateLimit(calls_per_minute=50),
        action="update",
        changed_at=datetime(2026, 1, 1, tzinfo=UTC),
        changed_by="admin-1",
    )


class TestUnavailable:
    @pytest.mark.parametrize("missing", ["tool_settings_store"])
    def test_missing_store_is_a_503_not_a_crash(self, missing: str):
        client = _client()
        delattr(client.app.state, missing)
        response = client.get("/api/v1/admin/tools/settings")
        assert response.status_code == 503


class TestAuthorization:
    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("get", "/api/v1/admin/tools/settings"),
            ("put", "/api/v1/admin/tools/settings"),
            ("get", "/api/v1/admin/tools/settings/history"),
        ],
    )
    def test_non_admin_is_denied_on_every_route(self, method: str, path: str):
        client = _client(PlatformRole.NONE)
        body = {"expected_revision": 0} if method == "put" else None
        response = client.request(method, path, json=body)
        assert response.status_code == 403
        assert "Platform administrator" in response.json()["detail"]


class TestSettings:
    def test_fresh_install_reports_everything_enabled(self):
        response = _client().get("/api/v1/admin/tools/settings")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["rate_limit"]["calls_per_minute"] == 100_000
        assert body["revision"] == 0
        assert body["rate_limit_defaults"] == {"tool": 400, "server": 100000}

    def test_update_stores_and_credits_the_admin(self):
        store = FakeStore()
        response = _client(store=store).put(
            "/api/v1/admin/tools/settings",
            json={
                "expected_revision": 0,
                "calls_per_minute": 120,
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["rate_limit"]["calls_per_minute"] == 120
        assert body["revision"] == 1
        assert store.update_calls[0][1] == "admin-1"

    def test_scoped_limits_round_trip_and_omitting_keeps_them(self):
        client = _client()
        first = client.put(
            "/api/v1/admin/tools/settings",
            json={
                "expected_revision": 0,
                "calls_per_minute": 100,
                "server_rate_limits": {"roots-geospatial-esri": 20},
                "tool_rate_limits": {"roots-geospatial-esri_Query": 5},
            },
        )
        assert first.status_code == 200, first.text
        assert first.json()["server_rate_limits"] == {"roots-geospatial-esri": 20}
        assert first.json()["tool_rate_limits"] == {"roots-geospatial-esri_Query": 5}
        second = client.put(
            "/api/v1/admin/tools/settings",
            json={"expected_revision": 1, "calls_per_minute": 100},
        )
        assert second.json()["server_rate_limits"] == {"roots-geospatial-esri": 20}
        assert second.json()["tool_rate_limits"] == {"roots-geospatial-esri_Query": 5}

    def test_stale_revision_is_a_409_naming_the_current_revision(self):
        store = FakeStore(conflict=RevisionConflictError(expected=0, actual=3))
        response = _client(store=store).put(
            "/api/v1/admin/tools/settings",
            json={"expected_revision": 0, "calls_per_minute": 10},
        )
        assert response.status_code == 409
        assert response.json()["detail"]["current_revision"] == 3

    @pytest.mark.parametrize(
        "body",
        [
            {"expected_revision": 0, "calls_per_minute": 0},
            {"expected_revision": 0, "calls_per_minute": 10_000_001},
            {"expected_revision": 0},
            {
                "expected_revision": 0,
                "calls_per_minute": 5,
                "disabled_servers": [
                    "roots-geospatial-esri"
                ],  # no longer part of the contract
            },
            {
                "expected_revision": 0,
                "calls_per_minute": 5,
                "server_rate_limits": {"dotted.id": 1},
            },
            {
                "expected_revision": 0,
                "calls_per_minute": 5,
                "tool_rate_limits": {"nounderscore": 1},
            },
            {
                "expected_revision": 0,
                "calls_per_minute": 5,
                "server_rate_limits": {"roots-geospatial-esri": 0},
            },
        ],
    )
    def test_invalid_body_is_a_422_and_stores_nothing(self, body: dict):
        store = FakeStore()
        response = _client(store=store).put("/api/v1/admin/tools/settings", json=body)
        assert response.status_code == 422
        assert store.update_calls == []


class TestHistory:
    def test_pages_newest_first_with_a_cursor(self):
        store = FakeStore()
        store.history_rows = [_entry(3), _entry(2), _entry(1)]
        client = _client(store=store)
        first = client.get("/api/v1/admin/tools/settings/history?limit=2").json()
        assert [item["id"] for item in first["items"]] == [3, 2]
        assert first["has_more"] is True
        second = client.get(
            f"/api/v1/admin/tools/settings/history?limit=2&cursor={first['next_cursor']}"
        ).json()
        assert [item["id"] for item in second["items"]] == [1]
        assert second["has_more"] is False
