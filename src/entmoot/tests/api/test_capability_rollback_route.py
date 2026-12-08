"""Tests for POST /capabilities/{name}/rollback.

The route only authorizes and queues: a caller who is not an owner of the
workspace the request names, acting directly, is refused with nothing queued,
and an owner's rollback becomes an execution whose job carries the request.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.entmoot.api.routes.capabilities import router
from fangorn.entmoot.application.job_handoff import JOB_STREAM, REDACTED_TOKEN
from fangorn.entmoot.domain.models.capability_rollback import (
    CapabilityRollbackJobPayload,
)
from fangorn.heartwood import RequestContext
from fangorn.warden.client import install_warden_auth

WS = "ws-1"
TOKEN = "owner-bearer-token"
OWNER_SCOPES = ["execute", "manage", "read", "resolve", "write"]
MEMBER_SCOPES = ["execute", "read", "resolve", "write"]
BODY = {"to_version": 1, "reason": "v2 misclassifies storms"}
HEADERS = {"Authorization": f"Bearer {TOKEN}", "X-Fangorn-Workspace": WS}


class _KV:
    """The slice of Valkey that queuing an execution touches."""

    def __init__(self) -> None:
        self.strings: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.streams: dict[str, list[dict[str, str]]] = {}

    async def put(self, key: str, value: str, ttl: int | None = None) -> None:
        self.strings[key] = value

    async def hset(self, key: str, mapping: dict[str, str]) -> None:
        self.hashes.setdefault(key, {}).update(mapping)

    async def expire(self, key: str, seconds: int, prefixed: bool = True) -> None:
        return None

    async def xadd(self, stream: str, fields: dict[str, str]) -> str:
        self.streams.setdefault(stream, []).append(fields)
        return "1-0"

    def queued(self) -> list[dict[str, str]]:
        return self.streams.get(JOB_STREAM, [])


def _context(
    scopes: list[str] | None = None,
    workspace_id: str = WS,
    *,
    is_delegated: bool = False,
) -> RequestContext:
    return RequestContext(
        principal_id="user-1",
        workspace_id=workspace_id,
        scopes=OWNER_SCOPES if scopes is None else scopes,
        auth_token=TOKEN,
        is_delegated=is_delegated,
    )


def _client(context: RequestContext, kv: _KV) -> tuple[TestClient, MagicMock]:
    """The router behind Warden's real auth middleware, which resolves ``context``."""
    app = FastAPI()
    warden = MagicMock()
    warden.get_workspace_for_token = AsyncMock(return_value=context)
    app.state.warden_client = warden
    app.state.xylem_client = MagicMock()
    app.state.valkey_client = kv
    install_warden_auth(app)
    app.include_router(router, prefix="/api/v1")
    return TestClient(app), warden


class TestAuthentication:
    def test_a_request_without_a_token_is_refused_before_the_route(self):
        kv = _KV()
        client, warden = _client(_context(), kv)

        response = client.post(
            "/api/v1/capabilities/weather/rollback",
            json=BODY,
            headers={"X-Fangorn-Workspace": WS},
        )

        assert response.status_code == 401
        warden.get_workspace_for_token.assert_not_awaited()
        assert kv.queued() == []

    def test_warden_resolves_the_named_workspace_for_the_token(self):
        kv = _KV()
        client, warden = _client(_context(), kv)

        client.post("/api/v1/capabilities/weather/rollback", json=BODY, headers=HEADERS)

        warden.get_workspace_for_token.assert_awaited_once_with(TOKEN, workspace_id=WS)


class TestAuthorization:
    @pytest.mark.parametrize(
        ("context", "headers", "detail"),
        [
            (
                _context(),
                {"Authorization": f"Bearer {TOKEN}"},
                "must name the workspace",
            ),
            (
                _context(workspace_id="ws-personal"),
                HEADERS,
                "must name the workspace",
            ),
            (_context(MEMBER_SCOPES), HEADERS, "Missing required scope: manage"),
            (_context(["read", "resolve"]), HEADERS, "Missing required scope: manage"),
            (_context(is_delegated=True), HEADERS, "delegated execution"),
        ],
        ids=["no-workspace", "other-workspace", "member", "viewer", "delegated"],
    )
    def test_a_caller_who_is_not_a_direct_owner_queues_nothing(
        self, context: RequestContext, headers: dict[str, str], detail: str
    ):
        kv = _KV()
        client, _ = _client(context, kv)

        response = client.post(
            "/api/v1/capabilities/weather/rollback", json=BODY, headers=headers
        )

        assert response.status_code == 403
        assert detail in response.json()["detail"]
        assert kv.queued() == []
        assert kv.hashes == {}
        assert kv.strings == {}

    def test_a_refused_caller_is_refused_before_the_body_is_read(self):
        kv = _KV()
        client, _ = _client(_context(MEMBER_SCOPES), kv)

        response = client.post(
            "/api/v1/capabilities/weather/rollback",
            json={"to_version": 0},
            headers=HEADERS,
        )

        assert response.status_code == 403

    def test_the_wildcard_scope_is_admitted_as_warden_models_it(self):
        kv = _KV()
        client, _ = _client(_context(["*"]), kv)

        response = client.post(
            "/api/v1/capabilities/weather/rollback", json=BODY, headers=HEADERS
        )

        assert response.status_code == 202
        assert len(kv.queued()) == 1


class TestQueuing:
    def test_an_owners_rollback_is_queued_as_an_execution(self):
        kv = _KV()
        client, _ = _client(_context(), kv)

        response = client.post(
            "/api/v1/capabilities/weather/rollback",
            json={**BODY, "reason": "  v2 misclassifies storms  "},
            headers=HEADERS,
        )

        assert response.status_code == 202
        body = response.json()
        execution_id = body["execution_id"]
        assert body == {
            "execution_id": execution_id,
            "capability_name": "weather",
            "to_version": 1,
            "status_url": f"/api/v1/executions/{execution_id}/status",
        }
        [entry] = kv.queued()
        assert entry["job_type"] == "capability_rollback"
        assert entry["execution_id"] == execution_id
        payload = CapabilityRollbackJobPayload.model_validate_json(entry["payload"])
        assert (payload.capability_name, payload.to_version, payload.reason) == (
            "weather",
            1,
            "v2 misclassifies storms",
        )
        assert (payload.workspace_id, payload.user_id) == (WS, "user-1")
        # The stream carries a reference to the token, never the token.
        assert payload.get_request_context().auth_token == REDACTED_TOKEN
        assert TOKEN not in json.dumps(entry)
        assert kv.strings[entry["auth_token_ref"]] == TOKEN
        state = kv.hashes[f"exec:{execution_id}"]
        assert (state["execution_type"], state["status"], state["workspace_id"]) == (
            "capability_rollback",
            "queued",
            WS,
        )

    @pytest.mark.parametrize(
        ("path", "body"),
        [
            ("/api/v1/capabilities/weather/rollback", {"to_version": 0, "reason": "x"}),
            ("/api/v1/capabilities/weather/rollback", {"to_version": 1, "reason": " "}),
            ("/api/v1/capabilities/weather/rollback", {"to_version": 1}),
            (
                "/api/v1/capabilities/weather/rollback",
                {**BODY, "reason": "x" * 1001},
            ),
            ("/api/v1/capabilities/weather/rollback", {**BODY, "extra": True}),
            ("/api/v1/capabilities/wea.ther/rollback", BODY),
        ],
        ids=["version-0", "blank-reason", "no-reason", "long-reason", "extra", "name"],
    )
    def test_an_invalid_request_queues_nothing(self, path: str, body: dict[str, Any]):
        kv = _KV()
        client, _ = _client(_context(), kv)

        response = client.post(path, json=body, headers=HEADERS)

        assert response.status_code == 422
        assert kv.queued() == []

    def test_no_job_store_is_a_503(self):
        client, _ = _client(_context(), _KV())
        client.app.state.valkey_client = None

        response = client.post(
            "/api/v1/capabilities/weather/rollback", json=BODY, headers=HEADERS
        )

        assert response.status_code == 503
