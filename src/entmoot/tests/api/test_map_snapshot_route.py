"""HTTP contract of the browser's reply to ``ui.snapshot()``."""

from __future__ import annotations

import base64
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from fangorn.entmoot.api.dependencies import get_dependencies
from fangorn.entmoot.api.routes import execute as execute_route
from fangorn.entmoot.application.map_snapshots import map_snapshot_key
from fangorn.entmoot.domain.models.agent import ExecutionStatus
from fangorn.heartwood import RequestContext
from fangorn.warden.client import get_request_context

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
REQUEST_ID = "0123456789abcdef0123456789abcdef"


class _MemoryStore:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def set_if_absent(self, key: str, value: str, ttl: int | None = None) -> bool:
        if key in self.values:
            return False
        self.values[key] = value
        return True


@pytest.fixture
def store() -> _MemoryStore:
    return _MemoryStore()


@pytest.fixture
def lifecycle() -> MagicMock:
    lifecycle = MagicMock()
    lifecycle.status = ExecutionStatus.RUNNING
    lifecycle.is_terminal = False
    lifecycle.raw_state = {"user_id": "user-1"}
    return lifecycle


@pytest.fixture
def client(store, lifecycle, monkeypatch):
    monkeypatch.setattr(
        execute_route, "_load_lifecycle", AsyncMock(return_value=lifecycle)
    )
    app = FastAPI()
    app.include_router(execute_route.router, prefix="/api/v1")
    deps = MagicMock()
    deps.valkey_client = store
    app.dependency_overrides[get_dependencies] = lambda: deps
    context = RequestContext(
        workspace_id="ws-1", principal_id="user-1", auth_token="t", scopes=["read"]
    )
    app.dependency_overrides[get_request_context] = lambda: context

    @app.middleware("http")
    async def authenticate(request, call_next):
        request.state.auth_context = context
        return await call_next(request)

    return TestClient(app)


def _image_body() -> dict:
    return {
        "image_base64": base64.b64encode(JPEG).decode(),
        "media_type": "image/jpeg",
        "width": 800,
        "height": 500,
    }


class TestSubmitMapSnapshot:
    def test_reply_is_delivered_to_the_mailbox(self, client, store):
        response = client.post(
            f"/api/v1/executions/exec-1/map-snapshots/{REQUEST_ID}",
            json=_image_body(),
        )

        assert response.status_code == 200
        assert response.json() == {
            "execution_id": "exec-1",
            "request_id": REQUEST_ID,
            "delivered": True,
        }
        assert map_snapshot_key("exec-1", REQUEST_ID) in store.values

    def test_second_reply_is_not_delivered(self, client):
        path = f"/api/v1/executions/exec-1/map-snapshots/{REQUEST_ID}"
        client.post(path, json=_image_body())

        response = client.post(path, json=_image_body())

        assert response.status_code == 200
        assert response.json()["delivered"] is False

    def test_another_users_execution_is_not_found(self, client, lifecycle, store):
        lifecycle.raw_state = {"user_id": "someone-else"}

        response = client.post(
            f"/api/v1/executions/exec-1/map-snapshots/{REQUEST_ID}",
            json=_image_body(),
        )

        assert response.status_code == 404
        assert store.values == {}

    def test_finished_execution_is_a_conflict(self, client, lifecycle):
        lifecycle.status = ExecutionStatus.COMPLETED
        lifecycle.is_terminal = True

        response = client.post(
            f"/api/v1/executions/exec-1/map-snapshots/{REQUEST_ID}",
            json=_image_body(),
        )

        assert response.status_code == 409

    def test_unknown_execution_is_not_found(self, client, monkeypatch):
        monkeypatch.setattr(
            execute_route,
            "_load_lifecycle",
            AsyncMock(side_effect=HTTPException(status_code=404, detail="nope")),
        )

        response = client.post(
            f"/api/v1/executions/missing/map-snapshots/{REQUEST_ID}",
            json=_image_body(),
        )

        assert response.status_code == 404

    @pytest.mark.parametrize(
        ("request_id", "body"),
        [
            ("not-a-request-id", _image_body()),
            (REQUEST_ID, {"image_base64": base64.b64encode(b"GIF89a").decode()}),
            (REQUEST_ID, {}),
        ],
    )
    def test_malformed_replies_are_rejected(self, client, store, request_id, body):
        response = client.post(
            f"/api/v1/executions/exec-1/map-snapshots/{request_id}", json=body
        )

        assert response.status_code == 422
        assert store.values == {}


class TestSubmissionCarriesTheClientCapabilities:
    """``client_capabilities`` on the submission reach the queued job."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("capabilities", [["map_snapshot"], []])
    async def test_capabilities_are_copied_into_the_agent_job(
        self, monkeypatch, capabilities
    ):
        from fangorn.entmoot.domain.models.agent import AgentDefinition
        from fangorn.entmoot.domain.models.execution import ExecutionSubmission
        from fangorn.entmoot.domain.models.job import AgentJob

        agent = AgentDefinition(
            id="chat",
            name="chat",
            description="Chat agent",
            system_prompt="Test",
            model_id="test-model",
        )
        prompts = MagicMock()
        prompts.builtin_agent = AsyncMock(return_value=agent)
        monkeypatch.setattr(execute_route, "_system_prompt_service", lambda _d: prompts)
        monkeypatch.setattr(
            execute_route, "_resolve_model_candidates", AsyncMock(return_value=[])
        )
        context = RequestContext(
            workspace_id="ws-1", principal_id="user-1", auth_token="t"
        )
        monkeypatch.setattr(
            execute_route,
            "stash_auth_token",
            AsyncMock(return_value=("token-ref", context.model_dump_json())),
        )
        body = ExecutionSubmission.model_validate({
            "params": {
                "type": "agent",
                "agent_id": "chat",
                "messages": [{"role": "user", "content": "map it"}],
                "client_capabilities": capabilities,
                "ui_state": {
                    "maps": [{"viewport_id": "vp-1", "layers": [{"dataset_id": "d"}]}]
                },
            }
        })

        fields = await execute_route._build_job_fields(
            body,
            "exec-1",
            context,
            MagicMock(),
        )

        job = AgentJob.model_validate_json(fields["payload"])
        assert job.client_capabilities == capabilities
        # The browser's map state rides the same hand-off (!1009).
        assert job.ui_state == body.params.ui_state

    def test_an_unknown_capability_is_rejected(self):
        from fangorn.entmoot.domain.models.execution import ExecutionSubmission

        with pytest.raises(ValueError, match="client_capabilities"):
            ExecutionSubmission.model_validate({
                "params": {
                    "type": "agent",
                    "agent_id": "chat",
                    "messages": [{"role": "user", "content": "hi"}],
                    "client_capabilities": ["telepathy"],
                }
            })
