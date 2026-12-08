"""Tests for the Valkey Stream worker loop."""

import json
from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from fangorn.entmoot.application.builds import (
    RESULT_FIELD,
    BuildRunner,
    BuildSessionLock,
    record_result,
)
from fangorn.entmoot.application.capability_rollback import (
    CapabilityRollbackError,
    CapabilityRollbackRunner,
)
from fangorn.entmoot.application.job_handoff import JOB_STREAM
from fangorn.entmoot.application.lifecycle import ExecutionLifecycle
from fangorn.entmoot.application.map_snapshots import MapSnapshotInbox
from fangorn.entmoot.application.worker import (
    CONSUMER_GROUP,
    WorkerLoop,
    is_permanent_tool_failure,
)
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.agent import AgentDefinition, ExecutionMode
from fangorn.entmoot.domain.models.build import (
    BuildCompleted,
    BuildFailed,
    BuildSpec,
    BuildStage,
)
from fangorn.entmoot.domain.models.build_job import ModelBuildJobPayload
from fangorn.entmoot.domain.models.capability_rollback import (
    CapabilityRollbackJobPayload,
    CapabilityRollbackResult,
)
from fangorn.entmoot.domain.models.job import AgentJob
from fangorn.entmoot.domain.models.llm import (
    LLMProvider,
    LLMSettings,
    ModelGovernancePolicy,
    ModelIdPolicyRule,
    ModelPolicyAction,
    ModelRef,
)
from fangorn.entmoot.domain.models.script_job import ScriptJobPayload
from fangorn.entmoot.infrastructure.llm import LLMNotConfiguredError
from fangorn.heartwood import RequestContext
from fangorn.heartwood.models import Message
from fangorn.heartwood.streaming.events import ErrorEvent, ResponseEndEvent

_test_exporter: InMemorySpanExporter | None = None
_provider_initialized = False


@pytest.fixture
def span_exporter():
    """Provide InMemorySpanExporter, attaching to existing provider if needed."""
    global _test_exporter, _provider_initialized

    if not _provider_initialized:
        _test_exporter = InMemorySpanExporter()
        processor = SimpleSpanProcessor(_test_exporter)
        existing = trace.get_tracer_provider()
        if isinstance(existing, TracerProvider):
            existing.add_span_processor(processor)
        else:
            provider = TracerProvider()
            provider.add_span_processor(processor)
            trace.set_tracer_provider(provider)
        _provider_initialized = True

    _test_exporter.clear()
    yield _test_exporter
    _test_exporter.clear()


def _make_agent(agent_id: str = "test-agent") -> AgentDefinition:
    return AgentDefinition(
        id=agent_id,
        name="Test Agent",
        description="A test agent",
        system_prompt="You are a test.",
        model_id="test-model",
        execution_mode=ExecutionMode.CHAT,
        max_iterations=10,
    )


@dataclass
class _FakeRun:
    """What the mock executor should publish. Local scaffolding: a real executor
    returns None and publishes to the buffer, so there is no shared DTO."""

    message: Message
    stop_reason: str
    usage: dict
    duration_ms: int
    tool_calls: list = field(default_factory=list)


def _make_mock_executor(
    response: "_FakeRun | None" = None, error: Exception | None = None
):
    """Create a mock executor that uses run(request, buffer)."""
    executor = AsyncMock()

    async def mock_run(request, buffer):
        if error:
            raise error
        r = response or _make_response()
        await buffer.publish(
            ResponseEndEvent(
                response_id=request.execution_id,
                sequence=1,
                status="error" if r.stop_reason == "error" else r.stop_reason,
                metadata={
                    "final_content": r.message.content if r.message else "",
                    "duration_ms": r.duration_ms,
                    "usage": r.usage,
                    "tool_calls": [tc.model_dump() for tc in r.tool_calls]
                    if r.tool_calls
                    else [],
                },
            )
        )

    executor.run = mock_run
    return executor


def _make_response() -> _FakeRun:
    return _FakeRun(
        message=Message(role="assistant", content="Done."),
        tool_calls=[],
        stop_reason="end_turn",
        usage={"input_tokens": 100, "output_tokens": 50},
        duration_ms=500,
    )


def _make_context(
    workspace_id: str = "system",
    principal_id: str = "system",
    auth_token: str = "test-token",
    scopes: list[str] | None = None,
) -> RequestContext:
    return RequestContext(
        workspace_id=workspace_id,
        principal_id=principal_id,
        auth_token=auth_token,
        scopes=scopes or ["workspace:read"],
    )


def _make_job_fields(
    execution_id: str = "exec-1",
    agent: AgentDefinition | None = None,
    message: str = "Test",
    context: RequestContext | None = None,
    traceparent: str = "",
) -> dict[str, str]:
    """Build Valkey Stream fields dict for a job."""
    if agent is None:
        agent = _make_agent()
    if context is None:
        context = _make_context()
    job = AgentJob(
        execution_id=execution_id,
        workspace_id=context.workspace_id,
        user_id=context.principal_id,
        agent_config=agent.model_dump_json(),
        message=message,
        request_context=context.model_dump_json(),
        traceparent=traceparent,
        model_candidates=[
            ModelRef(
                provider=LLMProvider.BEDROCK_RUNTIME,
                model_id="test-model",
                region="us-east-1",
            )
        ],
    )
    return {
        "job_type": "agent",
        "execution_id": execution_id,
        "payload": job.model_dump_json(),
    }


def _make_worker(
    valkey=None,
    store=None,
    xylem=None,
    llm_settings=None,
    consumer_name: str = "test-worker",
):
    if valkey is None:
        valkey = AsyncMock()
        valkey.ensure_consumer_group = AsyncMock()
        valkey.xreadgroup = AsyncMock(return_value=[])
        valkey.hset = AsyncMock()
        valkey.xadd = AsyncMock()
        valkey.xack = AsyncMock()
        valkey.expire = AsyncMock()
        valkey.xautoclaim = AsyncMock(return_value=("0-0", []))
        valkey.hgetall = AsyncMock(
            return_value={"status": "queued", "workspace_id": "system"}
        )
        # Ownership lease primitives (see ExecutionLease). Default to "won the
        # lease" so single-worker tests claim uncontended; get returns this
        # consumer so renew/release treat it as owned.
        valkey.set_if_absent = AsyncMock(return_value=True)
        valkey.get = AsyncMock(return_value=consumer_name)
        _store: dict[str, dict] = {}

        async def _zadd(key, mapping, **_kw):
            if key not in _store:
                _store[key] = {}
            _store[key].update(mapping)

        async def _zrangebyscore(key, _min, _max, **_kw):
            return list(_store.get(key, {}).keys())

        valkey.zadd = _zadd
        valkey.zrangebyscore = _zrangebyscore
        valkey.zremrangebyrank = AsyncMock()
        valkey.publish = AsyncMock()
        valkey.exists = AsyncMock(return_value=0)
        valkey.delete = AsyncMock()
    if store is None:
        store = AsyncMock()
        store.log_execution = AsyncMock()
    if xylem is None:
        xylem = MagicMock()
    if llm_settings is None:
        # The worker fails closed without a settings store; tests that don't
        # exercise policy get an allow-all one so routing resolves normally.
        llm_settings = AsyncMock()
        llm_settings.get = AsyncMock(
            return_value=LLMSettings(
                model_policy=ModelGovernancePolicy(
                    default_action=ModelPolicyAction.ALLOW
                )
            )
        )

    config = EntmootConfig()
    return (
        WorkerLoop(
            valkey_client=valkey,
            agent_store=store,
            xylem_client=xylem,
            config=config,
            consumer_name=consumer_name,
            llm_settings_store=llm_settings,
        ),
        valkey,
        store,
    )


class TestWorkerLoop:
    @pytest.mark.asyncio
    async def test_ensures_consumer_group_on_start(self):
        worker, valkey, _ = _make_worker()
        worker.request_shutdown()
        await worker.start()
        valkey.ensure_consumer_group.assert_awaited_once_with(
            JOB_STREAM, CONSUMER_GROUP
        )

    @pytest.mark.asyncio
    async def test_request_shutdown_stops_loop(self):
        worker, _, _ = _make_worker()
        worker.request_shutdown()
        await worker.start()
        assert worker._shutdown is True


class TestJobRouting:
    """Serialized jobs are re-evaluated before lifecycle changes."""

    @staticmethod
    def _ref(model_id: str) -> ModelRef:
        return ModelRef(
            provider=LLMProvider.BEDROCK_RUNTIME,
            model_id=model_id,
            region="us-east-1",
        )

    @staticmethod
    def _allow_all() -> ModelGovernancePolicy:
        return ModelGovernancePolicy(default_action=ModelPolicyAction.ALLOW)

    @pytest.mark.asyncio
    async def test_active_policy_resolves_empty_capability_or_builtin_route(self):
        primary = self._ref("platform-primary")
        fallback = self._ref("platform-fallback")
        settings = AsyncMock()
        settings.get.return_value = LLMSettings(
            primary=primary,
            fallbacks=[fallback],
            model_policy=self._allow_all(),
        )
        worker, _, _ = _make_worker(llm_settings=settings)

        resolved = await worker._resolve_routing_candidates([])

        assert resolved == [primary, fallback]
        settings.get.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_bound_continuation_rechecks_live_policy(self):
        bound = self._ref("phase-one-model")
        settings = AsyncMock()
        settings.get.return_value = LLMSettings(model_policy=self._allow_all())
        worker, _, _ = _make_worker(llm_settings=settings)

        resolved = await worker._resolve_routing_candidates(
            [],
            bound_ref=bound,
        )

        assert resolved == [bound]
        settings.get.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_empty_policy_has_no_runtime_fallback(self):
        settings = AsyncMock()
        settings.get.return_value = LLMSettings()
        worker, _, _ = _make_worker(llm_settings=settings)

        resolved = await worker._resolve_routing_candidates([])

        assert resolved == []
        with pytest.raises(LLMNotConfiguredError):
            worker._create_routing_session(resolved)

    @pytest.mark.asyncio
    async def test_serialized_candidates_are_filtered_by_current_rules(self):
        denied = self._ref("denied-model")
        allowed = self._ref("allowed-model")
        settings = AsyncMock()
        settings.get.return_value = LLMSettings(
            model_policy=ModelGovernancePolicy(
                rules=[
                    ModelIdPolicyRule(
                        model_id_pattern=allowed.model_id,
                        action=ModelPolicyAction.ALLOW,
                    )
                ]
            )
        )
        worker, _, _ = _make_worker(llm_settings=settings)

        resolved = await worker._resolve_routing_candidates([denied, allowed])

        assert resolved == [allowed]

    @pytest.mark.asyncio
    async def test_new_ban_rejects_previously_bound_continuation(self):
        bound = self._ref("phase-one-model")
        settings = AsyncMock()
        settings.get.return_value = LLMSettings()
        worker, _, _ = _make_worker(llm_settings=settings)

        resolved = await worker._resolve_routing_candidates([], bound_ref=bound)

        assert resolved == []
        with pytest.raises(LLMNotConfiguredError, match="bound model is denied"):
            worker._create_routing_session(resolved, bound_ref=bound)

    @pytest.mark.asyncio
    async def test_unroutable_job_is_failed_and_acknowledged(self):
        worker, valkey, _ = _make_worker()
        worker._fail_lifecycle = AsyncMock()
        error = LLMNotConfiguredError("No LLM candidates were configured")

        await worker._fail_unroutable_job(
            "exec-denied",
            "message-1",
            error,
            "agent",
        )

        worker._fail_lifecycle.assert_awaited_once_with(
            "exec-denied",
            "LLM routing blocked by current platform policy: "
            "No LLM candidates were configured",
            "agent",
        )
        valkey.xack.assert_awaited_once_with(
            JOB_STREAM,
            CONSUMER_GROUP,
            "message-1",
        )

    @pytest.mark.asyncio
    async def test_agent_job_refreshes_provider_overrides_before_routing(self):
        # Stop at create_routing_session so the assertion is only about the refresh.
        worker, _, _ = _make_worker()
        worker._llm_model_factory = MagicMock()
        worker._llm_model_factory.refresh_provider_overrides = AsyncMock()
        worker._llm_model_factory.create_routing_session = MagicMock(
            side_effect=LLMNotConfiguredError("stop after refresh")
        )
        worker._fail_unroutable_job = AsyncMock()

        await worker._process_job("msg-refresh", _make_job_fields("exec-refresh"))

        worker._llm_model_factory.refresh_provider_overrides.assert_awaited_once()
        worker._fail_unroutable_job.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_routing_outcome_is_persisted_to_postgres_and_valkey(self):
        primary = self._ref("primary")
        fallback = self._ref("fallback")
        worker, valkey, store = _make_worker()
        session = MagicMock()
        session.attempted = [primary, fallback]
        session.bound_ref = fallback

        await worker._record_routing_outcome("exec-routed", session)

        store.update_execution.assert_awaited_once_with(
            "exec-routed",
            {
                "attempted_model_refs": [primary, fallback],
                "resolved_model_ref": fallback,
            },
        )
        (key, state), _ = valkey.hset.await_args
        assert key == "exec:exec-routed"
        attempted = json.loads(state["attempted_model_refs"])
        assert [a["model_id"] for a in attempted] == ["primary", "fallback"]
        assert json.loads(state["resolved_model_ref"])["model_id"] == "fallback"

    @pytest.mark.asyncio
    async def test_routing_outcome_writes_nothing_for_an_untouched_session(self):
        worker, valkey, store = _make_worker()
        session = MagicMock()
        session.attempted = []
        session.bound_ref = None

        await worker._record_routing_outcome("exec-noop", session)

        store.update_execution.assert_not_awaited()
        valkey.hset.assert_not_awaited()


class TestDeadLetterPoisonMessages:
    """Dead-lettering must scope to this consumer to avoid killing peer builds."""

    @pytest.mark.asyncio
    async def test_scans_only_this_workers_pending_entries(self):
        """XPENDING call must include consumername filter.

        Without the filter, Worker A's sweep returns pending entries
        owned by Worker B, and the _in_flight_msgs guard (local to
        Worker A) would let Worker A dead-letter Worker B's live
        build once autoclaim-to-self pushed its delivery counter
        past the threshold.
        """
        worker, valkey, _ = _make_worker(consumer_name="worker-alpha")

        valkey.xpending_range = AsyncMock(return_value=[])
        valkey.xack = AsyncMock()

        await worker._dead_letter_poison_messages()

        valkey.xpending_range.assert_awaited_once()
        call_kwargs = valkey.xpending_range.await_args.kwargs
        assert call_kwargs.get("consumername") == "worker-alpha", (
            "Dead-letter scan must filter by this consumer's name so it "
            "can't ACK peer consumers' in-flight messages."
        )

    @pytest.mark.asyncio
    async def test_skips_in_flight_messages_on_this_worker(self):
        """An in-flight build whose counter ticked past the threshold
        (from autoclaim-to-self) must not be ACKed."""
        from fangorn.entmoot.application.worker import MAX_DELIVERY_COUNT  # noqa: PLC0415

        worker, valkey, _ = _make_worker(consumer_name="worker-alpha")
        worker._in_flight_msgs.add("1-0")

        valkey.xpending_range = AsyncMock(
            return_value=[
                {
                    "message_id": "1-0",
                    "consumer": "worker-alpha",
                    "times_delivered": MAX_DELIVERY_COUNT + 1,
                }
            ]
        )
        valkey.xack = AsyncMock()

        await worker._dead_letter_poison_messages()

        valkey.xack.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_acks_poison_messages_past_threshold(self):
        """A stuck message not in this worker's in-flight set is poison."""
        from fangorn.entmoot.application.worker import MAX_DELIVERY_COUNT  # noqa: PLC0415

        worker, valkey, _ = _make_worker(consumer_name="worker-alpha")

        valkey.xpending_range = AsyncMock(
            return_value=[
                {
                    "message_id": "42-0",
                    "consumer": "worker-alpha",
                    "times_delivered": MAX_DELIVERY_COUNT + 5,
                }
            ]
        )
        valkey.xack = AsyncMock()

        await worker._dead_letter_poison_messages()

        valkey.xack.assert_awaited_once_with(JOB_STREAM, CONSUMER_GROUP, "42-0")


class TestProcessJob:
    @pytest.mark.asyncio
    async def test_successful_job_updates_valkey_and_acks(self):
        agent = _make_agent()
        response = _make_response()
        ctx = _make_context(workspace_id="ws-1")

        worker, valkey, store = _make_worker()

        mock_executor = _make_mock_executor(response)

        with patch.object(worker, "_create_executor", return_value=mock_executor):
            await worker._process_job(
                "msg-1",
                _make_job_fields(
                    execution_id="exec-1",
                    agent=agent,
                    context=ctx,
                ),
            )

        # Should ACK the message
        valkey.xack.assert_awaited()
        # Should write to Postgres
        store.log_execution.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_failed_job_writes_error(self):
        agent = _make_agent()
        ctx = _make_context(workspace_id="ws-1")

        worker, valkey, store = _make_worker()

        mock_executor = _make_mock_executor(error=RuntimeError("Boom"))

        with patch.object(worker, "_create_executor", return_value=mock_executor):
            await worker._process_job(
                "msg-2",
                _make_job_fields(
                    execution_id="exec-2",
                    agent=agent,
                    context=ctx,
                ),
            )

        valkey.xack.assert_awaited()
        # Check that error state was written
        hset_calls = valkey.hset.call_args_list
        last_hset = hset_calls[-1]
        state = last_hset.args[1]
        assert state["status"] == "failed"
        assert "Boom" in state["error"]

    @pytest.mark.asyncio
    async def test_invalid_payload_acks_and_skips(self):
        worker, valkey, _ = _make_worker()

        await worker._process_job("msg-3", {"bad": "data"})

        valkey.xack.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_unparseable_payload_fails_lifecycle_before_ack(self):
        """A garbage payload still names its execution: fail it, don't strand it."""
        worker, valkey, _ = _make_worker()

        await worker._process_job(
            "msg-3",
            {"job_type": "agent", "execution_id": "exec-bad", "payload": "{not json"},
        )

        failed = [
            c
            for c in valkey.hset.call_args_list
            if c.args[0] == "exec:exec-bad" and c.args[1].get("status") == "failed"
        ]
        assert len(failed) == 1
        assert failed[0].args[1]["error"].startswith("Invalid job payload")
        valkey.xack.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_invalid_request_context_fails_with_truncated_reason(self):
        worker, valkey, _ = _make_worker()
        fields = _make_job_fields(execution_id="exec-ctx")

        with patch.object(
            AgentJob, "get_request_context", side_effect=ValueError("x" * 2000)
        ):
            await worker._process_job("msg-4", fields)

        failed = [
            c
            for c in valkey.hset.call_args_list
            if c.args[0] == "exec:exec-ctx" and c.args[1].get("status") == "failed"
        ]
        assert len(failed) == 1
        assert failed[0].args[1]["error"].startswith("Invalid request_context")
        assert len(failed[0].args[1]["error"]) == 500
        valkey.xack.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "job_type,expected_hint",
        [
            ("plan", "Recreate the plan as a script"),
            ("capability", "Ask the chat agent to build the capability"),
            ("continuation", "build the capability again"),
        ],
    )
    async def test_a_retired_job_type_fails_and_is_acknowledged(
        self, job_type: str, expected_hint: str
    ):
        """A rolling deploy can leave one of these in the stream. Falling through
        to the agent handler would ACK it without failing the lifecycle, leaving
        the execution QUEUED forever."""
        worker, valkey, _ = _make_worker()

        with patch.object(worker, "_fail_lifecycle", new_callable=AsyncMock) as fail:
            await worker._process_job(
                f"msg-{job_type}",
                {
                    "job_type": job_type,
                    "execution_id": f"exec-{job_type}",
                    "payload": "{}",
                },
            )

        fail.assert_awaited_once()
        assert fail.await_args.args[0] == f"exec-{job_type}"
        assert expected_hint in fail.await_args.args[1]
        valkey.xack.assert_awaited_once_with(
            JOB_STREAM, CONSUMER_GROUP, f"msg-{job_type}"
        )

    @pytest.mark.asyncio
    async def test_invalid_agent_config_fails_gracefully(self):
        ctx = _make_context()
        worker, valkey, _ = _make_worker()

        job = AgentJob(
            execution_id="exec-4",
            agent_config="not-valid-json",
            message="Test",
            request_context=ctx.model_dump_json(),
        )
        await worker._process_job(
            "msg-4",
            {
                "job_type": "agent",
                "execution_id": "exec-4",
                "payload": job.model_dump_json(),
            },
        )

        valkey.xack.assert_awaited()

    @pytest.mark.asyncio
    async def test_sets_ttl_on_completion(self):
        agent = _make_agent()
        response = _make_response()

        worker, valkey, _ = _make_worker()

        mock_executor = _make_mock_executor(response)

        with patch.object(worker, "_create_executor", return_value=mock_executor):
            await worker._process_job(
                "msg-5",
                _make_job_fields(execution_id="exec-5", agent=agent),
            )

        valkey.expire.assert_awaited()
        ttl_call = valkey.expire.call_args
        assert ttl_call.args[0] == "exec:exec-5"
        assert ttl_call.args[1] == 24 * 3600  # 24h for completed


class TestUserIdentityPropagation:
    """Verify worker preserves original user identity from serialized RequestContext."""

    @pytest.mark.asyncio
    async def test_principal_id_preserved_from_context(self):
        """Worker deserializes RequestContext and preserves principal_id."""
        agent = _make_agent()
        ctx = _make_context(
            workspace_id="ws-1",
            principal_id="user-alice-123",
        )

        worker, valkey, store = _make_worker()

        captured_requests = []

        async def capture_run(request, buffer):
            captured_requests.append(request)
            await buffer.publish(
                ResponseEndEvent(
                    response_id=request.execution_id,
                    sequence=1,
                    status="end_turn",
                    metadata={
                        "final_content": "Done.",
                        "duration_ms": 500,
                        "usage": {},
                        "tool_calls": [],
                    },
                )
            )

        mock_executor = _make_mock_executor()
        mock_executor.run = capture_run

        with patch.object(worker, "_create_executor", return_value=mock_executor):
            await worker._process_job(
                "msg-uid-1",
                _make_job_fields(
                    execution_id="exec-uid-1",
                    agent=agent,
                    message="Test identity",
                    context=ctx,
                ),
            )

        assert len(captured_requests) == 1
        assert captured_requests[0].context.principal_id == "user-alice-123"

    @pytest.mark.asyncio
    async def test_principal_type_preserved_from_context(self):
        """Worker preserves the original principal_type instead of forcing 'service'."""
        agent = _make_agent()
        ctx = _make_context(workspace_id="ws-1", principal_id="user-bob")

        worker, valkey, store = _make_worker()

        captured_requests = []

        async def capture_run(request, buffer):
            captured_requests.append(request)
            await buffer.publish(
                ResponseEndEvent(
                    response_id=request.execution_id,
                    sequence=1,
                    status="end_turn",
                    metadata={
                        "final_content": "Done.",
                        "duration_ms": 500,
                        "usage": {},
                        "tool_calls": [],
                    },
                )
            )

        mock_executor = _make_mock_executor()
        mock_executor.run = capture_run

        with patch.object(worker, "_create_executor", return_value=mock_executor):
            await worker._process_job(
                "msg-uid-2",
                _make_job_fields(
                    execution_id="exec-uid-2",
                    agent=agent,
                    context=ctx,
                ),
            )

        assert len(captured_requests) == 1
        # Original principal_type ("user") preserved, not forced to "service"
        assert captured_requests[0].context.principal_type == "user"

    @pytest.mark.asyncio
    async def test_scopes_preserved_from_context(self):
        """Worker preserves original scopes instead of hardcoding."""
        agent = _make_agent()
        ctx = _make_context(
            workspace_id="ws-1",
            scopes=["workspace:read", "workspace:write", "agent:execute"],
        )

        worker, valkey, store = _make_worker()

        captured_requests = []

        async def capture_run(request, buffer):
            captured_requests.append(request)
            await buffer.publish(
                ResponseEndEvent(
                    response_id=request.execution_id,
                    sequence=1,
                    status="end_turn",
                    metadata={
                        "final_content": "Done.",
                        "duration_ms": 500,
                        "usage": {},
                        "tool_calls": [],
                    },
                )
            )

        mock_executor = _make_mock_executor()
        mock_executor.run = capture_run

        with patch.object(worker, "_create_executor", return_value=mock_executor):
            await worker._process_job(
                "msg-uid-3",
                _make_job_fields(
                    execution_id="exec-uid-3",
                    agent=agent,
                    context=ctx,
                ),
            )

        assert len(captured_requests) == 1
        assert "workspace:read" in captured_requests[0].context.scopes
        assert "workspace:write" in captured_requests[0].context.scopes

    @pytest.mark.asyncio
    async def test_execution_record_uses_context_principal_id(self):
        """ExecutionRecord written to Postgres uses context.principal_id."""
        agent = _make_agent()
        response = _make_response()
        ctx = _make_context(
            workspace_id="ws-1",
            principal_id="user-bob-456",
        )

        worker, valkey, store = _make_worker()

        mock_executor = _make_mock_executor(response)

        with patch.object(worker, "_create_executor", return_value=mock_executor):
            await worker._process_job(
                "msg-uid-4",
                _make_job_fields(
                    execution_id="exec-uid-4",
                    agent=agent,
                    message="Test record",
                    context=ctx,
                ),
            )

        store.log_execution.assert_awaited_once()
        record = store.log_execution.call_args.args[0]
        assert record.user_id == "user-bob-456"

    @pytest.mark.asyncio
    async def test_delegation_fields_set_by_worker(self):
        """Worker sets delegation fields on the deserialized context."""
        agent = _make_agent()
        ctx = _make_context(workspace_id="ws-1")

        worker, valkey, store = _make_worker()

        captured_requests = []

        async def capture_run(request, buffer):
            captured_requests.append(request)
            await buffer.publish(
                ResponseEndEvent(
                    response_id=request.execution_id,
                    sequence=1,
                    status="end_turn",
                    metadata={
                        "final_content": "Done.",
                        "duration_ms": 500,
                        "usage": {},
                        "tool_calls": [],
                    },
                )
            )

        mock_executor = _make_mock_executor()
        mock_executor.run = capture_run

        with patch.object(worker, "_create_executor", return_value=mock_executor):
            await worker._process_job(
                "msg-uid-5",
                _make_job_fields(
                    execution_id="exec-uid-5",
                    agent=agent,
                    context=ctx,
                ),
            )

        assert len(captured_requests) == 1
        captured_context = captured_requests[0].context
        assert captured_context.is_delegated is True
        assert captured_context.delegate_id == "entmoot-worker"
        assert captured_context.execution_id == "exec-uid-5"


class TestAgentJobModel:
    """Tests for AgentJob model with serialized RequestContext."""

    def test_request_context_round_trips(self):
        """RequestContext survives serialization into AgentJob and back."""

        ctx = _make_context(
            workspace_id="ws-1",
            principal_id="user-123",
            auth_token="secret-jwt",
            scopes=["workspace:read", "agent:execute"],
        )

        job = AgentJob(
            execution_id="test-1",
            agent_config="{}",
            message="hello",
            request_context=ctx.model_dump_json(),
        )

        restored = job.get_request_context()
        assert restored.workspace_id == "ws-1"
        assert restored.principal_id == "user-123"
        assert restored.auth_token == "secret-jwt"
        assert "workspace:read" in restored.scopes

    def test_empty_request_context_raises(self):
        """AgentJob with empty request_context raises ValueError."""

        job = AgentJob(
            execution_id="test-2",
            agent_config="{}",
            message="hello",
        )
        with pytest.raises(ValueError, match="no request_context"):
            job.get_request_context()

    def test_request_context_included_in_model_dump(self):
        """request_context is serialized in model_dump for Valkey stream."""

        ctx = _make_context(workspace_id="ws-1", principal_id="user-456")

        job = AgentJob(
            execution_id="test-3",
            agent_config="{}",
            message="hello",
            request_context=ctx.model_dump_json(),
        )
        dumped = job.model_dump()
        assert "request_context" in dumped
        assert "ws-1" in dumped["request_context"]


class TestCreateExecutor:
    def test_creates_chat_executor(self):
        worker, _, _ = _make_worker()
        executor = worker._create_executor(ExecutionMode.CHAT)
        assert type(executor).__name__ == "ChatExecutor"

    def test_chat_executor_gets_the_map_snapshot_mailbox(self):
        worker, _, _ = _make_worker()
        executor = worker._create_executor(ExecutionMode.CHAT)
        assert isinstance(executor._map_snapshots, MapSnapshotInbox)


class TestClientCapabilitiesReachTheExecutor:
    """The client's declared capabilities survive the job hand-off."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("capabilities", [["map_snapshot"], []])
    async def test_capabilities_reach_the_request(self, capabilities):
        worker, _, _ = _make_worker()
        captured = []

        async def capture_run(request, buffer):
            captured.append(request)
            await buffer.publish(
                ResponseEndEvent(
                    response_id=request.execution_id,
                    sequence=1,
                    status="end_turn",
                    metadata={},
                )
            )

        mock_executor = _make_mock_executor()
        mock_executor.run = capture_run
        fields = _make_job_fields(execution_id="exec-snap-1")
        payload = json.loads(fields["payload"])
        payload["client_capabilities"] = capabilities
        fields["payload"] = json.dumps(payload)

        with patch.object(worker, "_create_executor", return_value=mock_executor):
            await worker._process_job("msg-snap-1", fields)

        assert captured[0].client_capabilities == capabilities

    def test_old_payload_without_capabilities_defaults_to_none(self):
        payload = json.loads(_make_job_fields()["payload"])
        payload.pop("client_capabilities")

        assert AgentJob.model_validate(payload).client_capabilities == []


class TestTraceContextPropagation:
    @pytest.mark.asyncio
    async def test_creates_child_span_from_traceparent(self, span_exporter):
        """Worker creates a span linked to the parent trace via traceparent."""
        from opentelemetry import propagate

        agent = _make_agent()
        response = _make_response()
        ctx = _make_context(workspace_id="ws-1")

        # Create a parent span and capture its traceparent
        tracer = trace.get_tracer("test-parent")
        with tracer.start_as_current_span("parent.invoke_agent") as parent_span:
            carrier: dict[str, str] = {}
            propagate.inject(carrier)
            parent_trace_id = parent_span.get_span_context().trace_id
            parent_span_id = parent_span.get_span_context().span_id
            traceparent = carrier["traceparent"]

        worker, valkey, _ = _make_worker()
        mock_executor = _make_mock_executor(response)

        with patch.object(worker, "_create_executor", return_value=mock_executor):
            await worker._process_job(
                "msg-trace-1",
                _make_job_fields(
                    execution_id="exec-trace-1",
                    agent=agent,
                    message="Test trace propagation",
                    context=ctx,
                    traceparent=traceparent,
                ),
            )

        worker_spans = [
            s
            for s in span_exporter.get_finished_spans()
            if s.name == "entmoot.worker.agent"
        ]
        assert len(worker_spans) == 1

        worker_span = worker_spans[0]
        # Same trace_id = linked to the parent trace
        assert worker_span.context.trace_id == parent_trace_id
        # Parent span_id matches the original invoking span
        assert worker_span.parent.span_id == parent_span_id

    @pytest.mark.asyncio
    async def test_creates_independent_span_without_traceparent(self, span_exporter):
        """Worker creates a root span when no traceparent is provided."""
        agent = _make_agent()
        response = _make_response()

        worker, valkey, _ = _make_worker()
        mock_executor = _make_mock_executor(response)

        with patch.object(worker, "_create_executor", return_value=mock_executor):
            await worker._process_job(
                "msg-trace-2",
                _make_job_fields(
                    execution_id="exec-trace-2",
                    agent=agent,
                    message="Test without trace",
                ),
            )

        worker_spans = [
            s
            for s in span_exporter.get_finished_spans()
            if s.name == "entmoot.worker.agent"
        ]
        assert len(worker_spans) == 1
        # No parent context — span has no remote parent
        assert worker_spans[0].parent is None

    @pytest.mark.asyncio
    async def test_span_has_execution_attributes(self, span_exporter):
        """Worker span carries execution metadata as attributes."""
        agent = _make_agent("mlops-eda")
        response = _make_response()
        ctx = _make_context(workspace_id="ws-42")

        worker, valkey, _ = _make_worker()
        mock_executor = _make_mock_executor(response)

        with patch.object(worker, "_create_executor", return_value=mock_executor):
            await worker._process_job(
                "msg-trace-3",
                _make_job_fields(
                    execution_id="exec-trace-3",
                    agent=agent,
                    message="Test attrs",
                    context=ctx,
                ),
            )

        worker_spans = [
            s
            for s in span_exporter.get_finished_spans()
            if s.name == "entmoot.worker.agent"
        ]
        assert len(worker_spans) == 1

        attrs = dict(worker_spans[0].attributes)
        assert attrs["fangorn.execution_id"] == "exec-trace-3"
        assert attrs["fangorn.workspace_id"] == "ws-42"
        assert attrs["entmoot.agent_id"] == "mlops-eda"
        assert attrs["entmoot.execution_mode"] == "chat"

    @pytest.mark.asyncio
    async def test_span_records_error_on_failure(self, span_exporter):
        """Worker span records exception and ERROR status on agent failure."""
        agent = _make_agent()

        worker, valkey, _ = _make_worker()
        mock_executor = _make_mock_executor(error=RuntimeError("LLM timeout"))

        with patch.object(worker, "_create_executor", return_value=mock_executor):
            await worker._process_job(
                "msg-trace-4",
                _make_job_fields(
                    execution_id="exec-trace-4",
                    agent=agent,
                    message="Test error",
                ),
            )

        from opentelemetry.trace import StatusCode

        worker_spans = [
            s
            for s in span_exporter.get_finished_spans()
            if s.name == "entmoot.worker.agent"
        ]
        assert len(worker_spans) == 1

        span = worker_spans[0]
        assert span.status.status_code == StatusCode.ERROR
        assert "LLM timeout" in span.status.description

        exception_events = [e for e in span.events if e.name == "exception"]
        assert len(exception_events) >= 1


class TestEnsureAndStartEarlyCancellation:
    @pytest.mark.asyncio
    async def test_early_cancel_resolves_to_cancelled(self):
        """Job cancelled before worker pickup transitions CANCELLING -> CANCELLED."""
        worker, valkey, _ = _make_worker()

        valkey.hgetall.return_value = {
            "status": "cancelling",
            "workspace_id": "ws-1",
        }
        valkey.exists.return_value = 1

        result = await worker._ensure_and_start("exec-1", "capability")

        assert result is None
        hset_calls = valkey.hset.call_args_list
        statuses = [
            c.args[1].get("status") for c in hset_calls if "status" in c.args[1]
        ]
        assert "cancelled" in statuses

    @pytest.mark.asyncio
    async def test_terminal_state_does_not_resolve(self):
        """Job already terminal is skipped without extra writes."""
        worker, valkey, _ = _make_worker()

        valkey.hgetall.return_value = {
            "status": "completed",
            "workspace_id": "ws-1",
        }

        result = await worker._ensure_and_start("exec-1", "capability")

        assert result is None
        valkey.hset.assert_not_awaited()


class TestConcurrentJobProcessing:
    """Verify the worker dispatches and bounds concurrent tasks correctly."""

    @pytest.mark.asyncio
    async def test_jobs_run_concurrently(self):
        """Multiple jobs execute in parallel, not serially."""
        import asyncio
        import time

        worker, valkey, _ = _make_worker()
        config = EntmootConfig(worker_concurrency=4)
        worker._config = config
        worker._semaphore = asyncio.Semaphore(config.worker_concurrency)

        job_duration = 0.2
        completed: list[str] = []

        async def slow_process_job(msg_id, fields):
            await asyncio.sleep(job_duration)
            completed.append(msg_id)

        worker._process_job = slow_process_job

        fields = _make_job_fields()
        call_count = 0

        async def mock_xreadgroup(**kwargs):
            nonlocal call_count
            call_count += 1
            if call_count <= 4:
                return [(JOB_STREAM, [(f"msg-{call_count - 1}", fields)])]
            worker.request_shutdown()
            return []

        valkey.xreadgroup = mock_xreadgroup
        valkey.xinfo_consumers = AsyncMock(return_value=[])

        start = time.monotonic()
        await worker.start()
        elapsed = time.monotonic() - start

        assert len(completed) == 4
        assert elapsed < job_duration * 2

    @pytest.mark.asyncio
    async def test_backpressure_stops_polling_at_capacity(self):
        """When semaphore is exhausted, worker blocks at acquire, not at XREADGROUP."""
        import asyncio

        config = EntmootConfig(worker_concurrency=2)
        worker, valkey, _ = _make_worker()
        worker._config = config
        worker._semaphore = asyncio.Semaphore(config.worker_concurrency)

        gate = asyncio.Event()
        poll_count = 0

        async def blocking_process_job(msg_id, fields):
            await gate.wait()

        worker._process_job = blocking_process_job

        fields = _make_job_fields()

        async def mock_xreadgroup(**kwargs):
            nonlocal poll_count
            poll_count += 1
            return [(JOB_STREAM, [(f"msg-{poll_count}", fields)])]

        valkey.xreadgroup = mock_xreadgroup
        valkey.xinfo_consumers = AsyncMock(return_value=[])

        task = asyncio.create_task(worker.start())
        await asyncio.sleep(0.1)

        assert poll_count == 2
        assert worker._semaphore._value == 0

        gate.set()
        worker.request_shutdown()
        await task

    @pytest.mark.asyncio
    async def test_graceful_shutdown_drains_active_tasks(self):
        """Shutdown waits for in-flight tasks to complete."""
        import asyncio

        config = EntmootConfig(worker_concurrency=4)
        worker, valkey, _ = _make_worker()
        worker._config = config
        worker._semaphore = asyncio.Semaphore(config.worker_concurrency)

        completed = False

        async def slow_process_job(msg_id, fields):
            nonlocal completed
            await asyncio.sleep(0.2)
            completed = True

        worker._process_job = slow_process_job

        fields = _make_job_fields()
        call_count = 0

        async def mock_xreadgroup(**kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return [(JOB_STREAM, [("msg-1", fields)])]
            worker.request_shutdown()
            return []

        valkey.xreadgroup = mock_xreadgroup
        valkey.xinfo_consumers = AsyncMock(return_value=[])

        await worker.start()
        assert completed is True

    @pytest.mark.asyncio
    async def test_in_flight_dedup_still_works(self):
        """AUTOCLAIM reclaim of a running job is deduplicated by _in_flight_msgs."""
        import asyncio

        config = EntmootConfig(worker_concurrency=4)
        worker, valkey, _ = _make_worker()
        worker._config = config
        worker._semaphore = asyncio.Semaphore(config.worker_concurrency)

        gate = asyncio.Event()
        call_count = 0

        async def slow_process_job(msg_id, fields):
            nonlocal call_count
            if msg_id in worker._in_flight_msgs:
                return
            worker._in_flight_msgs.add(msg_id)
            try:
                call_count += 1
                await gate.wait()
            finally:
                worker._in_flight_msgs.discard(msg_id)

        worker._process_job = slow_process_job

        fields = _make_job_fields()
        task1 = asyncio.create_task(worker._run_and_release("msg-dup", fields))
        await asyncio.sleep(0)  # let task1 enter the gate.wait()
        task2 = asyncio.create_task(worker._run_and_release("msg-dup", fields))
        await asyncio.sleep(0)  # let task2 hit the dedup check

        gate.set()
        await asyncio.gather(task1, task2)

        assert call_count == 1


class _InMemoryKV:
    """Minimal shared IKeyValueStore double backing the exec:{id} hash.

    Models one Valkey instance shared by every worker pod — the same
    execution hash is visible to all consumers, which is the whole point
    of the cross-consumer claim. Only the surface ExecutionLifecycle and
    CancellationToken touch is implemented.
    """

    def __init__(self) -> None:
        self._strings: dict[str, str] = {}
        self._hashes: dict[str, dict[str, str]] = {}
        self.acked: list[str] = []

    async def xack(self, stream: str, group: str, msg_id: str) -> None:
        self.acked.append(msg_id)

    async def hset(self, key: str, mapping: dict[str, str]) -> None:
        self._hashes.setdefault(key, {}).update(mapping)

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self._hashes.get(key, {}))

    async def expire(self, key: str, seconds: int, prefixed: bool = True) -> None:
        return None

    async def exists(self, key: str, prefixed: bool = True) -> int:
        return 1 if key in self._strings else 0

    async def put(self, key: str, value: str, ttl: int | None = None) -> None:
        self._strings[key] = value

    async def set_if_absent(self, key: str, value: str, ttl: int | None = None) -> bool:
        if key in self._strings:
            return False
        self._strings[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self._strings.get(key)

    async def delete(self, key: str) -> None:
        self._strings.pop(key, None)


class TestValidateAutoclaimTimings:
    """Startup guard relating AUTOCLAIM_MIN_IDLE to the job ceiling."""

    def test_shipped_defaults_are_valid(self):
        from fangorn.entmoot.application.worker import validate_autoclaim_timings

        validate_autoclaim_timings(EntmootConfig())  # must not raise

    def test_rejects_min_idle_above_job_ceiling(self, monkeypatch):
        """If min-idle exceeds the job ceiling, crash recovery is delayed for
        the full job lifetime — the guard must reject it at startup."""
        import fangorn.entmoot.application.worker as worker_mod
        from fangorn.entmoot.application.worker import validate_autoclaim_timings

        # Job ceiling is 1800s by default; push min-idle above it.
        monkeypatch.setattr(worker_mod, "AUTOCLAIM_MIN_IDLE", 2_000_000)
        with pytest.raises(ValueError, match="AUTOCLAIM_MIN_IDLE"):
            validate_autoclaim_timings(EntmootConfig())


class TestDuplicateExecutionAcrossConsumers:
    """A healthy long-running job reclaimed by XAUTOCLAIM to a second
    consumer must NOT execute twice.

    Regression for the incident where a chat job outran AUTOCLAIM_MIN_IDLE
    (5 min), got reclaimed to a peer worker, and both workers ran the agent
    loop to completion — producing two divergent artifacts and a
    duplicate-key crash on the second worker's chat-message flush.

    The claim decision is ExecutionLifecycle.start() via _ensure_and_start.
    The '_in_flight_msgs' set cannot help here: it is per-consumer in-memory
    state, and the two claims land on DIFFERENT worker pods.
    """

    @pytest.mark.asyncio
    async def test_second_consumer_does_not_reclaim_running_job(self):
        """Two workers claim the same execution; exactly one may proceed.

        Worker A claims a QUEUED execution and transitions it to RUNNING
        (start() -> True). While A is still running, XAUTOCLAIM redelivers
        the message to Worker B, which calls _ensure_and_start on the SAME
        execution hash. B must be told to skip (result is None), because A
        still owns the live execution.
        """
        kv = _InMemoryKV()

        worker_a, _, _ = _make_worker(valkey=kv, consumer_name="worker-a")
        worker_b, _, _ = _make_worker(valkey=kv, consumer_name="worker-b")

        # Worker A submits + claims the job: hash created QUEUED, then RUNNING.
        await ExecutionLifecycle.create(
            kv,
            "exec-dup",
            execution_type="agent",
            workspace_id="ws-1",
            user_id="user-1",
        )
        lifecycle_a = await worker_a._ensure_and_start("exec-dup", "agent")
        assert lifecycle_a is not None, "Worker A should claim the QUEUED job"

        # XAUTOCLAIM redelivers the still-running job to Worker B.
        lifecycle_b = await worker_b._ensure_and_start("exec-dup", "agent")

        assert lifecycle_b is None, (
            "Worker B reclaimed a job still owned by Worker A and would "
            "re-run the agent loop — the duplicate-execution bug. A healthy "
            "RUNNING execution owned by a live peer must not be re-claimed."
        )

    @pytest.mark.asyncio
    async def test_crashed_owner_lease_lapses_allows_reclaim(self):
        """A genuinely dead owner's job MUST stay re-runnable (crash recovery).

        The lease exists to block a LIVE peer, not to freeze a job when its
        owner dies. When Worker A crashes, its heartbeat stops and the lease
        key lapses (TTL). Worker B, redelivered the job, must then be able to
        claim it. Modeled here by dropping the lapsed lease key, which is what
        the TTL expiry does in Valkey.
        """
        kv = _InMemoryKV()

        worker_a, _, _ = _make_worker(valkey=kv, consumer_name="worker-a")
        worker_b, _, _ = _make_worker(valkey=kv, consumer_name="worker-b")

        await ExecutionLifecycle.create(
            kv,
            "exec-crash",
            execution_type="agent",
            workspace_id="ws-1",
            user_id="user-1",
        )
        lifecycle_a = await worker_a._ensure_and_start("exec-crash", "agent")
        assert lifecycle_a is not None
        # Stop A's heartbeat so it can't keep renewing (A has "crashed").
        await worker_a._release_lease("exec-crash")
        # release() also drops the key; simulate the more general case where
        # the crash left the key to lapse by ensuring it's gone.
        await kv.delete("exec:lease:exec-crash")

        # The execution is already RUNNING on the hash (A never got to finalize
        # it). B must reclaim: lease acquired, start() idempotent on RUNNING.
        lifecycle_b = await worker_b._ensure_and_start("exec-crash", "agent")

        assert lifecycle_b is not None, (
            "After the owner crashed and its lease lapsed, a peer must be able "
            "to reclaim the job — crash recovery must survive the lease."
        )


def _build_job_fields(build_id: str) -> dict[str, str]:
    """Stream fields for a classification build in session s-1, workspace ws-1."""
    context = _make_context(workspace_id="ws-1", principal_id="u-1")
    payload = ModelBuildJobPayload(
        execution_id=build_id,
        workspace_id="ws-1",
        user_id="u-1",
        session_id="s-1",
        request_context=context.model_copy(
            update={"auth_token": "REDACTED"}
        ).model_dump_json(),
        spec=BuildSpec(
            objective="Predict the weather.",
            capability_name="weather",
            task_type="classification",
            dataset_id="ds-1",
            target="weather",
            primary_metric="accuracy",
            recipe={
                "training_code": "train()",
                "input_schema": {"type": "object"},
                "output_schema": {"type": "object"},
                "sample_input": {"temperature": 21.0},
                "description": "Predicts the weather.",
                "instructions": "Pass temperature.",
            },
        ),
    )
    return {
        "job_type": "model_build",
        "execution_id": build_id,
        "payload": payload.model_dump_json(),
        "auth_token_ref": f"auth:{build_id}",
    }


async def _queue_build(kv: "_InMemoryKV", build_id: str) -> BuildSessionLock:
    """Create the QUEUED hash, auth key and session lock submit would leave."""
    await ExecutionLifecycle.create(
        kv,
        build_id,
        execution_type="model_build",
        workspace_id="ws-1",
        user_id="u-1",
    )
    await kv.put(f"auth:{build_id}", "live-token")
    lock = BuildSessionLock(kv, "ws-1", "s-1")
    assert await lock.acquire(build_id, ttl_s=60)
    return lock


class TestModelBuildJob:
    @pytest.mark.parametrize(
        ("result", "status", "error"),
        [
            (
                BuildCompleted(
                    build_id="b-1",
                    capability_name="weather",
                    capability_id="cap-1",
                    endpoint_name="mlops-serve-weather-abc123",
                ),
                "completed",
                None,
            ),
            (
                BuildFailed(build_id="b-1", stage=BuildStage.TRAIN, error="OOMKilled"),
                "failed",
                "train: OOMKilled",
            ),
        ],
        ids=["completed", "failed"],
    )
    async def test_records_the_result_and_frees_the_session(
        self, result: BuildCompleted | BuildFailed, status: str, error: str | None
    ) -> None:
        kv = _InMemoryKV()
        lock = await _queue_build(kv, "b-1")
        worker, _, _ = _make_worker(valkey=kv)

        with patch.object(
            BuildRunner, "run", new_callable=AsyncMock, return_value=result
        ) as run:
            await worker._run_and_release("msg-1", _build_job_fields("b-1"))

        context = run.await_args.args[2]
        assert context.execution_id == "b-1"
        assert context.auth_token == "live-token"
        state = await kv.hgetall("exec:b-1")
        assert state["status"] == status
        assert state.get("error") == error
        assert json.loads(state[RESULT_FIELD]) == result.model_dump(mode="json")
        assert await lock.holder() is None
        assert kv.acked == ["msg-1"]

    async def test_a_build_cancelled_mid_run_is_recorded_cancelled(self) -> None:
        kv = _InMemoryKV()
        await _queue_build(kv, "b-1")
        worker, _, _ = _make_worker(valkey=kv)

        async def cancel_then_stop(*_args: object, **_kwargs: object) -> BuildFailed:
            lifecycle = await ExecutionLifecycle.from_hash(kv, "b-1")
            await lifecycle.request_cancel()
            return BuildFailed(build_id="b-1", stage=BuildStage.TRAIN, error="stop")

        with patch.object(BuildRunner, "run", side_effect=cancel_then_stop):
            await worker._run_and_release("msg-1", _build_job_fields("b-1"))

        assert (await kv.hgetall("exec:b-1"))["status"] == "cancelled"

    async def test_a_build_ended_elsewhere_keeps_that_outcome(self) -> None:
        """Reported lost while still running: the worker stops, records nothing,
        and removes the capability it went on to register."""
        kv = _InMemoryKV()
        await _queue_build(kv, "b-1")
        worker, _, _ = _make_worker(valkey=kv)
        lost = BuildFailed(build_id="b-1", stage=BuildStage.WORKER_LOST, error="gone")
        completed = BuildCompleted(
            build_id="b-1",
            capability_name="weather",
            capability_id="cap-1",
            endpoint_name="mlops-serve-weather-abc123",
        )
        told_to_stop: list[bool] = []

        async def lost_mid_run(*_args: object, is_cancelled, **_kwargs: object):
            await record_result(
                kv, await ExecutionLifecycle.from_hash(kv, "b-1"), lost, duration_ms=0
            )
            told_to_stop.append(await is_cancelled())
            return completed

        with (
            patch.object(BuildRunner, "run", side_effect=lost_mid_run),
            patch.object(BuildRunner, "discard", new_callable=AsyncMock) as discard,
        ):
            await worker._run_and_release("msg-1", _build_job_fields("b-1"))

        state = await kv.hgetall("exec:b-1")
        assert state["status"] == "failed"
        assert json.loads(state[RESULT_FIELD])["stage"] == "worker_lost"
        assert told_to_stop == [True]
        assert discard.await_args.args[0] == completed

    @pytest.mark.parametrize(
        ("prior", "keeps_lock"),
        [("lease-held-by-peer", True), ("cancelled-before-start", False)],
    )
    async def test_a_skipped_build_frees_the_session_only_if_it_ended(
        self, prior: str, keeps_lock: bool
    ) -> None:
        kv = _InMemoryKV()
        lock = await _queue_build(kv, "b-1")
        if prior == "lease-held-by-peer":
            await kv.put("exec:lease:b-1", "worker-peer")
        else:
            lifecycle = await ExecutionLifecycle.from_hash(kv, "b-1")
            await lifecycle.request_cancel()
        worker, _, _ = _make_worker(valkey=kv)

        with patch.object(BuildRunner, "run", new_callable=AsyncMock) as run:
            await worker._run_and_release("msg-1", _build_job_fields("b-1"))

        run.assert_not_awaited()
        assert (await lock.holder() == "b-1") is keeps_lock
        assert kv.acked == ["msg-1"]


class TestSessionNamespaceStoreConstruction:
    """The worker builds the #701 cross-turn store per the config flag.

    This is the one config-gated branch the ChatExecutor/store unit tests don't
    reach — they inject a store directly. Verifies flag-on builds a real
    SessionNamespaceStore threaded with the configured TTL + byte cap, and
    flag-off leaves it None (so persistence is fully disabled)."""

    def _worker_with(self, config: EntmootConfig) -> WorkerLoop:
        return WorkerLoop(
            valkey_client=AsyncMock(),
            agent_store=AsyncMock(),
            xylem_client=MagicMock(),
            config=config,
        )

    def test_flag_on_builds_store_with_configured_caps(self):
        from fangorn.entmoot.infrastructure.sandbox.session_namespace import (
            SessionNamespaceStore,
        )

        config = EntmootConfig(
            chat_persist_session_namespace=True,
            chat_session_namespace_ttl_s=1800.0,
            chat_session_namespace_max_bytes=2 * 1024 * 1024,
        )
        worker = self._worker_with(config)

        store = worker._session_namespace_store
        assert isinstance(store, SessionNamespaceStore)
        assert store._ttl_s == 1800  # cast to int seconds
        assert store._max_bytes == 2 * 1024 * 1024

    def test_flag_off_disables_store(self):
        config = EntmootConfig(chat_persist_session_namespace=False)
        worker = self._worker_with(config)
        assert worker._session_namespace_store is None


class TestIsPermanentToolFailure:
    """Classify a scheduled run's error as a dead reference vs a transient blip.

    The two positive cases are the exact messages from the 2026-07-27 review-env
    sweep that motivated the auto-suspend backstop: a removed server (404) and a
    tool that migrated off the server the plan names.
    """

    @pytest.mark.parametrize(
        "error_msg",
        [
            "Tool roots-maritime_GetAISPositions returned 404: "
            "Server roots-maritime not found",
            "Tool RunSQLQuery not found on server xylem-workspace",
            "SDK tool not found (xylem-workspace_RunSQLQuery)",
            "Error: no such server 'roots-maritime'",
        ],
    )
    def test_dead_reference_is_permanent(self, error_msg):
        assert is_permanent_tool_failure(error_msg) is True

    @pytest.mark.parametrize(
        "error_msg",
        [
            "SDK tool error (roots-platform-analytics_RunSQLQuery): upstream returned 503",
            "Script execution timed out after 300s",
            # A per-run data condition, NOT a dead reference — must stay transient
            # so a flaky source doesn't get the plan suspended on the first fire.
            "Error: Dataset 'quakes' not found in workspace.",
            None,
            "",
        ],
    )
    def test_transient_or_data_errors_are_not_permanent(self, error_msg):
        assert is_permanent_tool_failure(error_msg) is False


class TestHandleScheduledFailure:
    """The worker's failed-scheduled-run path: count, and surface on suspension.

    Exercises WorkerLoop._handle_scheduled_failure directly with a mocked script
    store and activity publisher — the seam the full _process_script_job finally
    block delegates to — so the record + notify wiring is unit-tested without
    standing up a whole scheduled job.
    """

    def _worker(self, script_store):
        worker, _, _ = _make_worker()
        worker._script_store = script_store
        return worker

    @pytest.mark.asyncio
    async def test_transient_failure_counts_toward_the_threshold(self):
        # A transient failure is recorded with permanent=False and the configured
        # K, so it only suspends after K in a row (record reports no transition).
        store = AsyncMock()
        store.record_scheduled_failure = AsyncMock(return_value=False)
        activity = AsyncMock()
        worker = self._worker(store)

        await worker._handle_scheduled_failure(
            workspace_id="ws-1",
            script_id="script-1",
            execution_id="exec-1",
            error_msg="upstream returned 503",
            activity=activity,
        )

        store.record_scheduled_failure.assert_awaited_once()
        kwargs = store.record_scheduled_failure.await_args.kwargs
        assert kwargs["permanent"] is False
        assert kwargs["threshold"] == EntmootConfig().schedule_suspend_threshold
        # No transition → nothing surfaced.
        activity.publish.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_permanent_failure_suspends_immediately_with_threshold_one(self):
        # A dead-reference 404 is recorded with permanent=True and threshold=1, so
        # it suspends on the first fire rather than churning K times.
        store = AsyncMock()
        store.record_scheduled_failure = AsyncMock(return_value=True)
        activity = AsyncMock()
        worker = self._worker(store)

        await worker._handle_scheduled_failure(
            workspace_id="ws-1",
            script_id="script-1",
            execution_id="exec-1",
            error_msg="Tool X returned 404: Server roots-maritime not found",
            activity=activity,
        )

        kwargs = store.record_scheduled_failure.await_args.kwargs
        assert kwargs["permanent"] is True
        assert kwargs["threshold"] == 1
        assert "permanent failure" in kwargs["reason"]

    @pytest.mark.asyncio
    async def test_on_suspension_publishes_a_notification_error_event(self):
        # The transition into suspension is surfaced (not silent): an ErrorEvent
        # with the auto-suspend code reaches the activity stream / UI pipeline.
        store = AsyncMock()
        store.record_scheduled_failure = AsyncMock(return_value=True)
        activity = AsyncMock()
        worker = self._worker(store)

        await worker._handle_scheduled_failure(
            workspace_id="ws-1",
            script_id="script-1",
            execution_id="exec-42",
            error_msg="Tool RunSQLQuery not found on server xylem-workspace",
            activity=activity,
        )

        activity.publish.assert_awaited_once()
        event = activity.publish.await_args.args[0]
        assert isinstance(event, ErrorEvent)
        assert event.error_code == "SCHEDULE_AUTO_SUSPENDED"
        assert event.response_id == "exec-42"
        assert event.details["script_id"] == "script-1"
        assert event.details["permanent"] is True

    @pytest.mark.asyncio
    async def test_no_transition_publishes_nothing(self):
        # record reporting False (below threshold, or already suspended) must not
        # emit a notification.
        store = AsyncMock()
        store.record_scheduled_failure = AsyncMock(return_value=False)
        activity = AsyncMock()
        worker = self._worker(store)

        await worker._handle_scheduled_failure(
            workspace_id="ws-1",
            script_id="script-1",
            execution_id="exec-1",
            error_msg="boom",
            activity=activity,
        )
        activity.publish.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_store_error_is_swallowed_not_raised(self):
        # Best-effort bookkeeping: a counter-write failure must not fail an
        # already-finalized run, and must not attempt to notify.
        store = AsyncMock()
        store.record_scheduled_failure = AsyncMock(side_effect=RuntimeError("db down"))
        activity = AsyncMock()
        worker = self._worker(store)

        await worker._handle_scheduled_failure(
            workspace_id="ws-1",
            script_id="script-1",
            execution_id="exec-1",
            error_msg="boom",
            activity=activity,
        )
        activity.publish.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_suspension_without_an_activity_stream_does_not_crash(self):
        # A run with no activity publisher still suspends cleanly (the log is the
        # only surface); the notify branch must guard on activity being present.
        store = AsyncMock()
        store.record_scheduled_failure = AsyncMock(return_value=True)
        worker = self._worker(store)

        await worker._handle_scheduled_failure(
            workspace_id="ws-1",
            script_id="script-1",
            execution_id="exec-1",
            error_msg="Server gone not found",
            activity=None,
        )
        store.record_scheduled_failure.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_delegated_context_resolution_failure_feeds_auto_suspend(self):
        # A scheduled run whose owner lost access (or whose workspace was
        # archived) fails delegated-context resolution on every tick. That bail
        # must feed the auto-suspend backstop, not just fail-and-ack — otherwise
        # a dead schedule fires every minute forever and is never suspended.
        worker, valkey, _ = _make_worker()
        worker._resolve_delegated_context = AsyncMock(return_value=None)
        worker._fail_lifecycle = AsyncMock()
        worker._handle_scheduled_failure = AsyncMock()

        payload = ScriptJobPayload(
            execution_id="exec-dead",
            script_id="script-dead",
            workspace_id="ws-1",
            user_id="owner-1",
        )
        await worker._process_script_job(
            "msg-1",
            {"execution_id": "exec-dead", "delegated_context": "{}"},
            payload.model_dump_json(),
        )

        worker._handle_scheduled_failure.assert_awaited_once()
        kwargs = worker._handle_scheduled_failure.await_args.kwargs
        assert kwargs["workspace_id"] == "ws-1"
        assert kwargs["script_id"] == "script-dead"
        assert kwargs["execution_id"] == "exec-dead"
        # No activity stream exists this early in the job — suspend is recorded
        # (stamped reason) without a UI event.
        assert kwargs["activity"] is None
        # The failed run is still finalized and the message acked (no redelivery).
        worker._fail_lifecycle.assert_awaited_once()
        valkey.xack.assert_awaited_once()


def _rollback_job_fields(execution_id: str) -> dict[str, str]:
    """Stream fields for rolling capability weather in ws-1 back to version 1."""
    context = _make_context(workspace_id="ws-1", principal_id="u-1")
    payload = CapabilityRollbackJobPayload(
        execution_id=execution_id,
        workspace_id="ws-1",
        user_id="u-1",
        request_context=context.model_copy(
            update={"auth_token": "REDACTED"}
        ).model_dump_json(),
        capability_name="weather",
        to_version=1,
        reason="v2 misclassifies storms",
    )
    return {
        "job_type": "capability_rollback",
        "execution_id": execution_id,
        "payload": payload.model_dump_json(),
        "auth_token_ref": f"auth:{execution_id}",
    }


async def _queue_rollback(kv: "_InMemoryKV", execution_id: str) -> None:
    await ExecutionLifecycle.create(
        kv,
        execution_id,
        execution_type="capability_rollback",
        workspace_id="ws-1",
        user_id="u-1",
    )
    await kv.put(f"auth:{execution_id}", "live-token")


class TestCapabilityRollbackJob:
    async def test_a_completed_rollback_records_the_new_version(self) -> None:
        kv = _InMemoryKV()
        await _queue_rollback(kv, "rb-1")
        worker, _, _ = _make_worker(valkey=kv)
        name = "w" * 45
        result = CapabilityRollbackResult(
            capability_name=name,
            rolled_back_from=1,
            version=3,
            endpoint_name=f"mlops-serve-{name}-abcdef",
            model_uri=f"models:/ws-0123456789ab__{name}/12",
            code_sha256="c" * 64,
            evaluation={
                "endpoint_name": f"mlops-serve-{name}-abcdef",
                "holdout_location": f"s3://bucket/xylem/ws-1/roots-mlops-training/holdouts/{name}.parquet",
                "target": "weather",
                "primary_metric": "accuracy",
                "metric_value": 0.9,
                "baseline_value": 0.3,
                "rows": 150,
                "evaluated_at": "2026-11-18T22:43:24.108671+00:00",
            },
            replaced_version=2,
            discoverable=True,
            duration_ms=1234,
        )

        with patch.object(
            CapabilityRollbackRunner, "run", new_callable=AsyncMock, return_value=result
        ) as run:
            await worker._run_and_release("msg-1", _rollback_job_fields("rb-1"))

        payload, context = run.await_args.args
        assert (payload.capability_name, payload.to_version) == ("weather", 1)
        assert context.execution_id == "rb-1"
        assert context.auth_token == "live-token"
        state = await kv.hgetall("exec:rb-1")
        assert state["status"] == "completed"
        assert json.loads(state["output_summary"]) == result.model_dump(
            mode="json", exclude={"evaluation"}
        )
        assert state["duration_ms"] == "1234"
        assert kv.acked == ["msg-1"]

    async def test_a_failed_rollback_records_why(self) -> None:
        kv = _InMemoryKV()
        await _queue_rollback(kv, "rb-1")
        worker, _, _ = _make_worker(valkey=kv)

        with patch.object(
            CapabilityRollbackRunner,
            "run",
            new_callable=AsyncMock,
            side_effect=CapabilityRollbackError("there is no version 1"),
        ):
            await worker._run_and_release("msg-1", _rollback_job_fields("rb-1"))

        state = await kv.hgetall("exec:rb-1")
        assert state["status"] == "failed"
        assert state["error"] == (
            "Rollback of weather to version 1 failed: there is no version 1"
        )
        assert kv.acked == ["msg-1"]

    async def test_a_cancelled_rollback_ends_cancelled_not_completed(self) -> None:
        from fangorn.entmoot.application.capability_rollback import (
            CapabilityRollbackCancelled,
        )

        kv = _InMemoryKV()
        await _queue_rollback(kv, "rb-1")
        # What POST /executions/{id}/cancel writes.
        await kv.put("cancel:rb-1", "1")
        worker, _, _ = _make_worker(valkey=kv)

        with patch.object(
            CapabilityRollbackRunner,
            "run",
            new_callable=AsyncMock,
            side_effect=CapabilityRollbackCancelled("cancelled before the publish"),
        ) as run:
            await worker._run_and_release("msg-1", _rollback_job_fields("rb-1"))

        assert run.await_args.kwargs["is_cancelled"] is not None
        state = await kv.hgetall("exec:rb-1")
        assert state["status"] == "cancelled"
        assert kv.acked == ["msg-1"]

    async def test_an_unreadable_job_fails_without_running(self) -> None:
        kv = _InMemoryKV()
        await _queue_rollback(kv, "rb-1")
        worker, _, _ = _make_worker(valkey=kv)
        fields = {**_rollback_job_fields("rb-1"), "payload": "{}"}

        with patch.object(CapabilityRollbackRunner, "run") as run:
            await worker._run_and_release("msg-1", fields)

        run.assert_not_called()
        assert (await kv.hgetall("exec:rb-1"))["status"] == "failed"
        assert kv.acked == ["msg-1"]
