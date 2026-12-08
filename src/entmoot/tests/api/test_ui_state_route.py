"""HTTP contract of ``PUT /executions/{id}/ui-state`` and submit seeding."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from fangorn.entmoot.api.dependencies import get_dependencies
from fangorn.entmoot.api.routes import execute as execute_route
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.agent import ExecutionStatus
from fangorn.entmoot.domain.models.map_state import UIStateSnapshot
from fangorn.heartwood import RequestContext
from fangorn.warden.client import get_request_context

_REPORT = {
    "applied_ui_actions": 2,
    "state": {
        "maps": [
            {
                "viewport_id": "vp-1",
                "layers": [{"dataset_id": "ds_routes", "feature_count": 10}],
            }
        ]
    },
}


class _MemoryKV:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def put(self, key: str, value: str, ttl: int | None = None) -> None:
        self.values[key] = value


def _lifecycle(*, user_id: str = "user-1", terminal: bool = False) -> MagicMock:
    lifecycle = MagicMock()
    lifecycle.raw_state = {"user_id": user_id}
    lifecycle.is_terminal = terminal
    lifecycle.status = (
        ExecutionStatus.COMPLETED if terminal else ExecutionStatus.RUNNING
    )
    return lifecycle


@pytest.fixture
def kv() -> _MemoryKV:
    return _MemoryKV()


@pytest.fixture
def app(kv: _MemoryKV) -> FastAPI:
    app = FastAPI()
    app.include_router(execute_route.router)
    deps = MagicMock()
    deps.valkey_client = kv
    deps.config = EntmootConfig()
    deps.session_store.claim_chat = AsyncMock(return_value=True)
    app.dependency_overrides[get_dependencies] = lambda: deps

    @app.middleware("http")
    async def authenticate(request, call_next):
        request.state.auth_context = app.dependency_overrides[get_request_context]()
        return await call_next(request)

    app.dependency_overrides[get_request_context] = lambda: RequestContext(
        workspace_id="ws-1",
        principal_id="user-1",
        auth_token="t",
        scopes=["read", "write", "execute"],
    )
    return app


async def _put(app: FastAPI, lifecycle: MagicMock | Exception) -> int:
    load = (
        AsyncMock(side_effect=lifecycle)
        if isinstance(lifecycle, Exception)
        else AsyncMock(return_value=lifecycle)
    )
    with patch.object(execute_route, "_load_lifecycle", load):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://t"
        ) as client:
            response = await client.put("/executions/exec-1/ui-state", json=_REPORT)
    return response.status_code


class TestReportUIState:
    @pytest.mark.asyncio
    async def test_the_submitting_user_records_the_browser_state(self, app, kv):
        assert await _put(app, _lifecycle()) == 204

        stored = json.loads(kv.values["ui_state:exec-1"])
        assert stored["from_browser"] is True
        assert stored["applied_ui_actions"] == 2
        assert stored["state"]["maps"][0]["layers"][0]["dataset_id"] == "ds_routes"

    @pytest.mark.asyncio
    async def test_another_user_in_the_workspace_cannot_report(self, app, kv):
        assert await _put(app, _lifecycle(user_id="someone-else")) == 404
        assert kv.values == {}

    @pytest.mark.asyncio
    async def test_a_finished_execution_is_a_409(self, app, kv):
        assert await _put(app, _lifecycle(terminal=True)) == 409
        assert kv.values == {}

    @pytest.mark.asyncio
    async def test_an_unknown_execution_is_a_404(self, app):
        missing = HTTPException(status_code=404, detail="Execution not found")
        assert await _put(app, missing) == 404


async def _submit(app: FastAPI) -> httpx.Response:
    body = {
        "params": {
            "type": "agent",
            "agent_id": "chat",
            "messages": [{"role": "user", "content": "what's on the map?"}],
            "ui_state": _REPORT["state"],
        }
    }
    with (
        patch.object(execute_route, "_build_job_fields", AsyncMock(return_value={})),
        patch.object(
            execute_route.ExecutionLifecycle, "create_and_enqueue", AsyncMock()
        ),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://t"
        ) as client:
            return await client.post("/executions", json=body)


class TestSubmitSeedsUIState:
    @pytest.mark.asyncio
    async def test_a_failed_seed_does_not_fail_the_submission(self, app, kv):
        kv.put = AsyncMock(side_effect=ConnectionError("valkey down"))

        response = await _submit(app)

        assert response.status_code == 202

    @pytest.mark.asyncio
    async def test_the_state_sent_with_the_turn_is_readable_before_any_report(
        self, app, kv
    ):
        body = {
            "params": {
                "type": "agent",
                "agent_id": "chat",
                "messages": [{"role": "user", "content": "what's on the map?"}],
                "ui_state": _REPORT["state"],
            }
        }
        with (
            patch.object(
                execute_route, "_build_job_fields", AsyncMock(return_value={})
            ),
            patch.object(
                execute_route.ExecutionLifecycle,
                "create_and_enqueue",
                AsyncMock(),
            ),
        ):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://t"
            ) as client:
                response = await client.post("/executions", json=body)

        assert response.status_code == 202
        execution_id = response.json()["execution_id"]
        stored = json.loads(kv.values[f"ui_state:{execution_id}"])
        assert stored["from_browser"] is False
        assert stored["state"] == UIStateSnapshot.model_validate(
            _REPORT["state"]
        ).model_dump(mode="json")
