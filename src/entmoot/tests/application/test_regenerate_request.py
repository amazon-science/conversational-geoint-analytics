"""Tests for regenerate-from-existing-request (#614).

Covers the full backend path: AgentJob carries the validated
regenerate_request_id, the worker assigns it to the final user Message,
the buffer's UserMessageEvent reuses that ID (so the session store's
``ON CONFLICT (message_id) DO NOTHING`` suppresses the duplicate insert),
and the response stays parented to the existing request (sibling topology).
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.entmoot.application.buffer import EventBuffer
from fangorn.entmoot.application.persistence import EventPersistence
from fangorn.entmoot.application.worker import WorkerLoop
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.agent import AgentDefinition, ExecutionMode
from fangorn.entmoot.domain.models.execution import AgentExecutionParams, MessageInput
from fangorn.entmoot.domain.models.execution_request import AgentExecutionRequest
from fangorn.entmoot.domain.models.job import AgentJob
from fangorn.entmoot.domain.models.llm import (
    LLMProvider,
    LLMSettings,
    ModelGovernancePolicy,
    ModelPolicyAction,
    ModelRef,
)
from fangorn.entmoot.domain.models.map_state import UIStateSnapshot
from fangorn.heartwood import RequestContext
from fangorn.heartwood.streaming.events import (
    ContentEvent,
    ResponseEndEvent,
    ResponseStartEvent,
    UserMessageEvent,
)


def _make_agent() -> AgentDefinition:
    return AgentDefinition(
        id="test-agent",
        name="Test Agent",
        description="A test agent",
        system_prompt="You are a test.",
        model_id="test-model",
        execution_mode=ExecutionMode.CHAT,
        max_iterations=10,
    )


def _make_context() -> RequestContext:
    return RequestContext(
        workspace_id="ws-1",
        principal_id="user-1",
        auth_token="test-token",
        scopes=["workspace:read"],
    )


def _make_worker() -> tuple[WorkerLoop, AsyncMock, AsyncMock]:
    valkey = AsyncMock()
    valkey.ensure_consumer_group = AsyncMock()
    valkey.xreadgroup = AsyncMock(return_value=[])
    valkey.hset = AsyncMock()
    valkey.xadd = AsyncMock()
    valkey.xack = AsyncMock()
    valkey.expire = AsyncMock()
    valkey.hgetall = AsyncMock(
        return_value={"status": "queued", "workspace_id": "ws-1"}
    )
    valkey.set_if_absent = AsyncMock(return_value=True)
    valkey.get = AsyncMock(return_value="test-worker")
    _zstore: dict[str, dict] = {}

    async def _zadd(key, mapping, **_kw):
        _zstore.setdefault(key, {}).update(mapping)

    async def _zrangebyscore(key, _min, _max, **_kw):
        return list(_zstore.get(key, {}).keys())

    valkey.zadd = _zadd
    valkey.zrangebyscore = _zrangebyscore
    valkey.zremrangebyrank = AsyncMock()
    valkey.publish = AsyncMock()
    valkey.exists = AsyncMock(return_value=0)
    valkey.delete = AsyncMock()

    store = AsyncMock()
    store.log_execution = AsyncMock()

    # The worker fails closed without a settings store; this test exercises
    # request-id reuse, not policy, so give it an allow-all one.
    llm_settings = AsyncMock()
    llm_settings.get = AsyncMock(
        return_value=LLMSettings(
            model_policy=ModelGovernancePolicy(default_action=ModelPolicyAction.ALLOW)
        )
    )

    worker = WorkerLoop(
        valkey_client=valkey,
        agent_store=store,
        xylem_client=MagicMock(),
        config=EntmootConfig(),
        consumer_name="test-worker",
        llm_settings_store=llm_settings,
    )
    return worker, valkey, store


def _make_job_fields(
    execution_id: str = "exec-regen-1",
    regenerate_request_id: str = "",
    parent_message_id: str = "",
    ui_state: UIStateSnapshot | None = None,
) -> dict[str, str]:
    context = _make_context()
    job = AgentJob(
        execution_id=execution_id,
        workspace_id=context.workspace_id,
        user_id=context.principal_id,
        agent_config=_make_agent().model_dump_json(),
        message="What moved near the port?",
        request_context=context.model_dump_json(),
        session_id="chat-1",
        parent_message_id=parent_message_id,
        regenerate_request_id=regenerate_request_id,
        model_candidates=[
            ModelRef(
                provider=LLMProvider.BEDROCK_RUNTIME,
                model_id="test-model",
                region="us-east-1",
            )
        ],
        ui_state=ui_state,
    )
    return {
        "job_type": "agent",
        "execution_id": execution_id,
        "payload": job.model_dump_json(),
    }


class TestAgentJobSerialization:
    """regenerate_request_id survives the Valkey Stream round-trip."""

    def test_round_trips_regenerate_request_id(self) -> None:
        context = _make_context()
        job = AgentJob(
            execution_id="exec-1",
            workspace_id="ws-1",
            user_id="user-1",
            request_context=context.model_dump_json(),
            regenerate_request_id="req-original-1",
        )
        restored = AgentJob.model_validate_json(job.model_dump_json())
        assert restored.regenerate_request_id == "req-original-1"

    def test_defaults_to_empty_for_normal_turns(self) -> None:
        context = _make_context()
        job = AgentJob(
            execution_id="exec-2",
            workspace_id="ws-1",
            user_id="user-1",
            request_context=context.model_dump_json(),
        )
        restored = AgentJob.model_validate_json(job.model_dump_json())
        assert restored.regenerate_request_id == ""

    def test_old_payload_without_field_still_parses(self) -> None:
        """Rolling-deploy compat: in-flight jobs predating the field parse."""
        context = _make_context()
        job = AgentJob(
            execution_id="exec-3",
            workspace_id="ws-1",
            user_id="user-1",
            request_context=context.model_dump_json(),
        )
        payload = job.model_dump()
        payload.pop("regenerate_request_id")
        restored = AgentJob.model_validate(payload)
        assert restored.regenerate_request_id == ""


class TestExecutionParamsContract:
    """AgentExecutionParams exposes the optional regenerate_request_id."""

    def test_defaults_to_none(self) -> None:
        params = AgentExecutionParams(
            agent_id="chat",
            messages=[MessageInput(role="user", content="hi")],
        )
        assert params.regenerate_request_id is None

    def test_accepts_request_id(self) -> None:
        params = AgentExecutionParams(
            agent_id="chat",
            messages=[MessageInput(role="user", content="hi")],
            session_id="chat-1",
            regenerate_request_id="req-1",
        )
        assert params.regenerate_request_id == "req-1"


class TestWorkerReusesRequestId:
    """The worker assigns the validated ID to the final user Message."""

    @pytest.mark.asyncio
    async def test_final_user_message_reuses_regenerate_id(self) -> None:
        worker, _valkey, _store = _make_worker()
        captured: dict = {}

        executor = AsyncMock()

        async def mock_run(request, buffer):
            captured["request"] = request
            await buffer.publish(
                ResponseEndEvent(
                    response_id=request.execution_id,
                    status="completed",
                    metadata={},
                )
            )

        executor.run = mock_run

        with patch.object(worker, "_create_executor", return_value=executor):
            await worker._process_job(
                "msg-1",
                _make_job_fields(
                    regenerate_request_id="req-original-1",
                    parent_message_id="resp-prev-1",
                ),
            )

        request: AgentExecutionRequest = captured["request"]
        final = request.messages[-1]
        assert final.message_id == "req-original-1"
        assert final.parent_id == "resp-prev-1"

    @pytest.mark.asyncio
    async def test_normal_turn_gets_fresh_id(self) -> None:
        worker, _valkey, _store = _make_worker()
        captured: dict = {}

        executor = AsyncMock()

        async def mock_run(request, buffer):
            captured["request"] = request
            await buffer.publish(
                ResponseEndEvent(
                    response_id=request.execution_id,
                    status="completed",
                    metadata={},
                )
            )

        executor.run = mock_run

        with patch.object(worker, "_create_executor", return_value=executor):
            await worker._process_job("msg-2", _make_job_fields())

        final = captured["request"].messages[-1]
        assert final.message_id  # a fresh nanoid was assigned
        assert final.message_id != "req-original-1"


class TestUserMessageEventReusesId:
    """buffer.initialize emits UserMessageEvent carrying the reused ID."""

    @pytest.mark.asyncio
    async def test_user_message_event_uses_reused_id(self) -> None:
        from fangorn.heartwood.models import Message

        store = AsyncMock()
        store.zadd = AsyncMock()
        store.expire = AsyncMock()
        store.zremrangebyrank = AsyncMock()
        store.publish = AsyncMock()
        published: list = []

        async def persistence(event):
            published.append(event)

        buffer = EventBuffer(store=store, persistence=persistence)

        request = AgentExecutionRequest(
            context=_make_context(),
            execution_id="exec-regen-2",
            session_id="chat-1",
            agent=_make_agent(),
            messages=[
                Message(
                    role="user",
                    content="What moved near the port?",
                    message_id="req-original-1",
                    parent_id="resp-prev-1",
                )
            ],
        )
        await buffer.initialize(request)

        user_events = [e for e in published if isinstance(e, UserMessageEvent)]
        assert len(user_events) == 1
        assert user_events[0].response_id == "req-original-1"
        assert user_events[0].parent_id == "resp-prev-1"

        start_events = [e for e in published if isinstance(e, ResponseStartEvent)]
        assert len(start_events) == 1
        # The response's parent is the reused request — sibling topology.
        assert start_events[0].request_id == "req-original-1"


class TestSiblingResponseTopology:
    """Persistence parents the new response under the existing request."""

    @pytest.mark.asyncio
    async def test_response_message_parented_to_reused_request(self) -> None:
        session_store = AsyncMock()
        persistence = EventPersistence(
            agent_store=None,
            session_store=session_store,
            user_id="user-1",
            workspace_id="ws-1",
            execution_mode="chat",
        )

        await persistence.handle(
            UserMessageEvent(
                response_id="req-original-1",
                chat_id="chat-1",
                parent_id="resp-prev-1",
                parts=[{"part_kind": "text", "content": "What moved near the port?"}],
                sequence=1,
            )
        )
        await persistence.handle(
            ResponseStartEvent(
                response_id="exec-regen-3",
                request_id="req-original-1",
                chat_id="chat-1",
                task="chat",
                model_id="test-model",
                sequence=2,
            )
        )
        await persistence.handle(
            ContentEvent(response_id="exec-regen-3", content="Answer.", sequence=3)
        )
        await persistence.handle(
            ResponseEndEvent(
                response_id="exec-regen-3",
                status="completed",
                metadata={},
                sequence=4,
            )
        )

        # First create_message call is the (idempotent) user request insert
        # reusing the original ID; the second is the response, parented to it.
        calls = session_store.create_message.await_args_list
        assert len(calls) == 2
        request_msg = calls[0].args[0]
        response_msg = calls[1].args[0]
        assert request_msg.message_id == "req-original-1"
        assert request_msg.kind == "request"
        assert response_msg.kind == "response"
        assert response_msg.parent_id == "req-original-1"
        assert response_msg.message_id == "exec-regen-3"


class TestWorkerCarriesUIState:
    """The map state sent with the turn survives the stream to the executor."""

    @pytest.mark.asyncio
    async def test_job_ui_state_reaches_the_request(self) -> None:
        worker, _valkey, _store = _make_worker()
        captured: dict = {}
        executor = AsyncMock()

        async def mock_run(request, buffer):
            captured["request"] = request
            await buffer.publish(
                ResponseEndEvent(
                    response_id=request.execution_id,
                    status="completed",
                    metadata={},
                )
            )

        executor.run = mock_run
        snapshot = UIStateSnapshot.model_validate({
            "maps": [{"viewport_id": "vp", "layers": [{"dataset_id": "ds"}]}]
        })

        with patch.object(worker, "_create_executor", return_value=executor):
            await worker._process_job("msg-1", _make_job_fields(ui_state=snapshot))

        assert captured["request"].ui_state == snapshot

    def test_a_payload_predating_the_field_parses_without_state(self) -> None:
        payload = json.loads(_make_job_fields()["payload"])
        payload.pop("ui_state")

        assert AgentJob.model_validate(payload).ui_state is None
