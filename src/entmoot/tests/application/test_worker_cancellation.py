"""Worker-side cancellation race tests (#615).

The agent worker path races ``executor.run()`` against
``CancellationToken.wait()`` (a bounded poll of the durable
``cancel:{execution_id}`` key) under the job timeout. These tests pin:

- A BLOCKED executor (e.g. a silent Bedrock stream) is interrupted in
  bounded time when the cancel key appears, and the executor task is
  cancelled and awaited before finalization.
- Exactly one cancelled ``ResponseEndEvent`` is emitted — from ``_finalize``
  when the executor emitted none, and suppressed when the executor already
  emitted its own terminal event.
- The expected ``CancelledError`` is not converted into an execution error.
- When execution wins, the waiter task is cancelled and awaited (no leak).
- The job-timeout race still fails the job with TIMEOUT when neither side
  finishes.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.entmoot.application.buffer import EventBuffer
from fangorn.entmoot.application.worker import WorkerLoop
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.agent import AgentDefinition, ExecutionMode
from fangorn.entmoot.domain.models.job import AgentJob
from fangorn.entmoot.domain.models.llm import (
    LLMProvider,
    LLMSettings,
    ModelGovernancePolicy,
    ModelPolicyAction,
    ModelRef,
)
from fangorn.entmoot.domain.models.script_job import ScriptJobPayload
from fangorn.heartwood import RequestContext
from fangorn.heartwood.streaming.events import ResponseEndEvent


class _FakeValkey:
    """In-memory stand-in for the worker's key-value/stream surface.

    Implements the subset used by ExecutionLifecycle, CancellationToken,
    ExecutionLease and the EventBuffer's ValkeyEventStore adapter — with a
    real string/hash/zset store so the cancel key and the event buffer are
    observable end to end.
    """

    def __init__(self, consumer: str = "test-worker") -> None:
        self.strings: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.zsets: dict[str, dict[str, float]] = {}
        self.acked: list[str] = []
        self._consumer = consumer

    # -- strings / cancel key --
    async def put(self, key: str, value: str, ttl: int | None = None) -> None:
        self.strings[key] = value

    async def get(self, key: str) -> str | None:
        return self.strings.get(key, self._consumer if "lease" in key else None)

    async def set_if_absent(self, key: str, value: str, ttl: int | None = None) -> bool:
        if key in self.strings:
            return False
        self.strings[key] = value
        return True

    async def exists(self, key: str, prefixed: bool = True) -> int:
        return 1 if key in self.strings else 0

    async def delete(self, key: str) -> None:
        self.strings.pop(key, None)

    async def delete_raw(self, key: str, prefixed: bool = True) -> int:
        self.strings.pop(key, None)
        return 1

    async def expire(self, key: str, seconds: int, prefixed: bool = True) -> None:
        return None

    # -- hashes (exec:{id}) --
    async def hset(self, key: str, mapping: dict[str, str]) -> None:
        self.hashes.setdefault(key, {}).update(mapping)

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    # -- zsets (event buffer) --
    async def zadd(self, key: str, mapping: dict[str, float], **_kw) -> int:
        self.zsets.setdefault(key, {}).update(mapping)
        return len(mapping)

    async def zrangebyscore(self, key: str, _min, _max, **_kw) -> list[str]:
        entries = self.zsets.get(key, {})
        return [m for m, _ in sorted(entries.items(), key=lambda kv: kv[1])]

    async def zremrangebyrank(self, key: str, start: int, stop: int, **_kw) -> int:
        return 0

    async def zrem(self, key: str, member: str) -> None:
        self.zsets.get(key, {}).pop(member, None)

    # -- streams / pubsub --
    async def xack(self, stream: str, group: str, msg_id: str) -> None:
        self.acked.append(msg_id)

    async def publish(self, channel: str, message: str) -> int:
        return 0

    # -- helpers for assertions --
    def response_end_events(self) -> list[dict]:
        """All response_end events stored in any stream buffer, in order."""
        out: list[dict] = []
        for key, entries in self.zsets.items():
            if not key.startswith("fangorn:stream:buffer:"):
                continue
            for member, _score in sorted(entries.items(), key=lambda kv: kv[1]):
                data = json.loads(member)
                if data.get("__event_type__") == "ResponseEndEvent":
                    out.append(data)
        return out


def _make_context() -> RequestContext:
    return RequestContext(
        workspace_id="ws-1",
        principal_id="user-1",
        auth_token="test-token",
        scopes=["workspace:read"],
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


def _make_job_fields(execution_id: str) -> dict[str, str]:
    job = AgentJob(
        execution_id=execution_id,
        workspace_id="ws-1",
        user_id="user-1",
        agent_config=_make_agent().model_dump_json(),
        message="Test",
        request_context=_make_context().model_dump_json(),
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


def _seed_queued_execution(valkey: _FakeValkey, execution_id: str) -> None:
    """Create the exec:{id} hash the API writes at submit time."""
    valkey.hashes[f"exec:{execution_id}"] = {
        "execution_id": execution_id,
        "status": "queued",
        "execution_type": "agent",
        "workspace_id": "ws-1",
        "user_id": "user-1",
    }


def _make_worker(valkey: _FakeValkey) -> WorkerLoop:
    store = AsyncMock()
    store.log_execution = AsyncMock()
    # The worker fails closed without a settings store; these cancellation
    # tests don't exercise policy, so give it an allow-all one.
    llm_settings = AsyncMock()
    llm_settings.get = AsyncMock(
        return_value=LLMSettings(
            model_policy=ModelGovernancePolicy(default_action=ModelPolicyAction.ALLOW)
        )
    )
    return WorkerLoop(
        valkey_client=valkey,  # type: ignore[arg-type]
        agent_store=store,
        xylem_client=MagicMock(),
        config=EntmootConfig(),
        consumer_name="test-worker",
        llm_settings_store=llm_settings,
    )


class TestRaceHelper:
    """Direct tests of WorkerLoop._race_executor_with_cancellation."""

    @pytest.mark.asyncio
    async def test_executor_wins_and_waiter_is_cancelled(self):
        token = MagicMock()
        waiter_cancelled = asyncio.Event()

        async def never_cancelled(poll_interval: float = 0.5) -> None:
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                waiter_cancelled.set()
                raise

        token.wait = never_cancelled

        async def quick_executor() -> None:
            await asyncio.sleep(0.01)

        cancelled = await WorkerLoop._race_executor_with_cancellation(
            quick_executor(), token, timeout=5.0
        )

        assert cancelled is False
        assert waiter_cancelled.is_set(), "waiter must be cancelled and awaited"

    @pytest.mark.asyncio
    async def test_cancellation_wins_cancels_and_awaits_executor(self):
        token = MagicMock()

        async def instant_cancel(poll_interval: float = 0.5) -> None:
            return None

        token.wait = instant_cancel

        executor_unwound = asyncio.Event()

        async def blocked_executor() -> None:
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                executor_unwound.set()
                raise

        cancelled = await WorkerLoop._race_executor_with_cancellation(
            blocked_executor(), token, timeout=5.0
        )

        assert cancelled is True
        # The executor task fully unwound BEFORE the helper returned — no
        # events can be published after finalization.
        assert executor_unwound.is_set()

    @pytest.mark.asyncio
    async def test_executor_exception_propagates(self):
        token = MagicMock()

        async def never(poll_interval: float = 0.5) -> None:
            await asyncio.sleep(3600)

        token.wait = never

        async def failing_executor() -> None:
            raise RuntimeError("Boom")

        with pytest.raises(RuntimeError, match="Boom"):
            await WorkerLoop._race_executor_with_cancellation(
                failing_executor(), token, timeout=5.0
            )

    @pytest.mark.asyncio
    async def test_timeout_raises_and_cleans_up_both_tasks(self):
        token = MagicMock()
        executor_cancelled = asyncio.Event()
        waiter_cancelled = asyncio.Event()

        async def never_wait(poll_interval: float = 0.5) -> None:
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                waiter_cancelled.set()
                raise

        token.wait = never_wait

        async def blocked_executor() -> None:
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                executor_cancelled.set()
                raise

        with pytest.raises(asyncio.TimeoutError):
            await WorkerLoop._race_executor_with_cancellation(
                blocked_executor(), token, timeout=0.05
            )

        assert executor_cancelled.is_set()
        assert waiter_cancelled.is_set()

    @pytest.mark.asyncio
    async def test_no_token_falls_back_to_wait_for(self):
        async def quick_executor() -> None:
            return None

        cancelled = await WorkerLoop._race_executor_with_cancellation(
            quick_executor(), None, timeout=5.0
        )
        assert cancelled is False


class TestAgentJobCancellation:
    """End-to-end agent job path with the durable cancel key."""

    @pytest.mark.asyncio
    async def test_blocked_executor_is_cancelled_with_one_terminal_event(
        self, monkeypatch
    ):
        """Setting cancel:{id} interrupts a blocked executor in bounded time,
        the execution resolves to cancelled, and exactly one cancelled
        ResponseEndEvent is stored."""
        import fangorn.entmoot.application.cancellation as cancellation_mod

        monkeypatch.setattr(cancellation_mod, "WAIT_POLL_INTERVAL_SECONDS", 0.02)

        valkey = _FakeValkey()
        worker = _make_worker(valkey)
        execution_id = "exec-cancel-1"
        _seed_queued_execution(valkey, "exec-cancel-1")

        executor_started = asyncio.Event()
        executor_cancelled = asyncio.Event()

        executor = AsyncMock()

        async def blocked_run(request, buffer):
            executor_started.set()
            try:
                await asyncio.sleep(3600)  # silent model stream
            except asyncio.CancelledError:
                executor_cancelled.set()
                raise

        executor.run = blocked_run

        with patch.object(worker, "_create_executor", return_value=executor):
            job = asyncio.create_task(
                worker._process_job("msg-c1", _make_job_fields(execution_id))
            )
            await asyncio.wait_for(executor_started.wait(), timeout=5.0)
            # User hits Stop → the cancel endpoint sets the durable key.
            valkey.strings[f"cancel:{execution_id}"] = "1"
            await asyncio.wait_for(job, timeout=5.0)

        assert executor_cancelled.is_set(), (
            "The blocked executor task must be cancelled and awaited"
        )
        assert valkey.hashes[f"exec:{execution_id}"]["status"] == "cancelled"

        ends = valkey.response_end_events()
        assert len(ends) == 1, f"expected exactly one terminal event, got {ends}"
        assert ends[0]["status"] == "cancelled"
        assert valkey.acked == ["msg-c1"]

    @pytest.mark.asyncio
    async def test_executor_own_terminal_event_suppresses_fallback(self, monkeypatch):
        """When the executor emitted its own ResponseEndEvent before the
        cancellation interrupted it, _finalize must not emit a second one."""
        import fangorn.entmoot.application.cancellation as cancellation_mod

        monkeypatch.setattr(cancellation_mod, "WAIT_POLL_INTERVAL_SECONDS", 0.02)

        valkey = _FakeValkey()
        worker = _make_worker(valkey)
        execution_id = "exec-cancel-2"
        _seed_queued_execution(valkey, "exec-cancel-2")

        end_published = asyncio.Event()
        executor = AsyncMock()

        async def run_then_block(request, buffer):
            await buffer.publish(
                ResponseEndEvent(
                    response_id=request.execution_id,
                    status="cancelled",
                    metadata={},
                )
            )
            end_published.set()
            await asyncio.sleep(3600)

        executor.run = run_then_block

        with patch.object(worker, "_create_executor", return_value=executor):
            job = asyncio.create_task(
                worker._process_job("msg-c2", _make_job_fields(execution_id))
            )
            await asyncio.wait_for(end_published.wait(), timeout=5.0)
            valkey.strings[f"cancel:{execution_id}"] = "1"
            await asyncio.wait_for(job, timeout=5.0)

        ends = valkey.response_end_events()
        assert len(ends) == 1, "buffer.saw_response_end must suppress the fallback"

    @pytest.mark.asyncio
    async def test_cancelled_error_is_not_recorded_as_execution_error(
        self, monkeypatch
    ):
        """Expected CancelledError from the interrupted executor must not turn
        the execution into a failure."""
        import fangorn.entmoot.application.cancellation as cancellation_mod

        monkeypatch.setattr(cancellation_mod, "WAIT_POLL_INTERVAL_SECONDS", 0.02)

        valkey = _FakeValkey()
        worker = _make_worker(valkey)
        execution_id = "exec-cancel-3"
        _seed_queued_execution(valkey, "exec-cancel-3")

        executor_started = asyncio.Event()
        executor = AsyncMock()

        async def blocked_run(request, buffer):
            executor_started.set()
            await asyncio.sleep(3600)

        executor.run = blocked_run

        with patch.object(worker, "_create_executor", return_value=executor):
            job = asyncio.create_task(
                worker._process_job("msg-c3", _make_job_fields(execution_id))
            )
            await asyncio.wait_for(executor_started.wait(), timeout=5.0)
            valkey.strings[f"cancel:{execution_id}"] = "1"
            await asyncio.wait_for(job, timeout=5.0)

        state = valkey.hashes[f"exec:{execution_id}"]
        assert state["status"] == "cancelled"
        assert state.get("error") in (None, "", "Execution cancelled by user")
        assert state.get("error_code") is None

    @pytest.mark.asyncio
    async def test_job_timeout_race_fails_with_timeout(self):
        """Neither the executor nor cancellation finishing before the job
        timeout still fails the job with TIMEOUT."""
        valkey = _FakeValkey()
        worker = _make_worker(valkey)
        worker._config = EntmootConfig(execution_timeout=0.05, worker_job_timeout=0.1)
        execution_id = "exec-timeout-1"
        _seed_queued_execution(valkey, "exec-timeout-1")

        executor = AsyncMock()

        async def blocked_run(request, buffer):
            await asyncio.sleep(3600)

        executor.run = blocked_run

        with patch.object(worker, "_create_executor", return_value=executor):
            await asyncio.wait_for(
                worker._process_job("msg-t1", _make_job_fields(execution_id)),
                timeout=5.0,
            )

        state = valkey.hashes[f"exec:{execution_id}"]
        assert state["status"] == "failed"
        assert "timed out" in state["error"]
        assert state["error_code"] == "TIMEOUT"

    @pytest.mark.asyncio
    async def test_completed_execution_leaves_no_lingering_waiter(self):
        """When execution wins, the cancellation waiter must be cancelled and
        awaited — no orphaned poll task survives the job."""
        valkey = _FakeValkey()
        worker = _make_worker(valkey)
        execution_id = "exec-done-1"
        _seed_queued_execution(valkey, "exec-done-1")

        executor = AsyncMock()

        async def quick_run(request, buffer):
            await buffer.publish(
                ResponseEndEvent(
                    response_id=request.execution_id,
                    status="end_turn",
                    metadata={"final_content": "Done.", "usage": {}},
                )
            )

        executor.run = quick_run

        with patch.object(worker, "_create_executor", return_value=executor):
            await worker._process_job("msg-d1", _make_job_fields(execution_id))

        await asyncio.sleep(0)
        lingering = [
            t
            for t in asyncio.all_tasks()
            if t is not asyncio.current_task()
            and not t.done()
            and "wait" in repr(t.get_coro())
        ]
        assert lingering == [], f"waiter task leaked: {lingering}"
        assert valkey.hashes[f"exec:{execution_id}"]["status"] == "completed"


class _OrderRecordingValkey(_FakeValkey):
    """Records how many terminal events were stored when each status was written.

    A client polls ``exec:{id}`` and, on a terminal status, reads the replay
    buffer once. The terminal event must therefore already be stored when the
    terminal status becomes visible.
    """

    def __init__(self) -> None:
        super().__init__()
        self.ends_at_status: dict[str, int] = {}

    async def hset(self, key: str, mapping: dict[str, str]) -> None:
        status = mapping.get("status")
        if key.startswith("exec:") and status in {"cancelled", "completed", "failed"}:
            self.ends_at_status.setdefault(status, len(self.response_end_events()))
        await super().hset(key, mapping)


class TestTerminalEventPrecedesTerminalStatus:
    @pytest.mark.asyncio
    async def test_a_cancelled_run(self, monkeypatch):
        import fangorn.entmoot.application.cancellation as cancellation_mod

        monkeypatch.setattr(cancellation_mod, "WAIT_POLL_INTERVAL_SECONDS", 0.02)
        valkey = _OrderRecordingValkey()
        worker = _make_worker(valkey)
        _seed_queued_execution(valkey, "exec-order-1")
        started = asyncio.Event()
        executor = AsyncMock()

        async def blocked_run(request, buffer):
            started.set()
            await asyncio.sleep(3600)

        executor.run = blocked_run

        with patch.object(worker, "_create_executor", return_value=executor):
            job = asyncio.create_task(
                worker._process_job("msg-o1", _make_job_fields("exec-order-1"))
            )
            await asyncio.wait_for(started.wait(), timeout=5.0)
            valkey.strings["cancel:exec-order-1"] = "1"
            await asyncio.wait_for(job, timeout=5.0)

        assert valkey.ends_at_status == {"cancelled": 1}

    @pytest.mark.asyncio
    async def test_a_run_cancelled_while_queued(self):
        valkey = _OrderRecordingValkey()
        worker = _make_worker(valkey)
        _seed_queued_execution(valkey, "exec-order-2")
        valkey.hashes["exec:exec-order-2"]["status"] = "cancelling"
        valkey.strings["cancel:exec-order-2"] = "1"
        executor = AsyncMock()

        with patch.object(worker, "_create_executor", return_value=executor):
            await asyncio.wait_for(
                worker._process_job("msg-o2", _make_job_fields("exec-order-2")),
                timeout=5.0,
            )

        executor.run.assert_not_called()
        assert valkey.ends_at_status == {"cancelled": 1}

    @pytest.mark.asyncio
    async def test_a_run_that_fails_without_a_terminal_of_its_own(self):
        valkey = _OrderRecordingValkey()
        worker = _make_worker(valkey)
        _seed_queued_execution(valkey, "exec-order-3")
        executor = AsyncMock()
        executor.run = AsyncMock(side_effect=RuntimeError("model unavailable"))

        with patch.object(worker, "_create_executor", return_value=executor):
            await asyncio.wait_for(
                worker._process_job("msg-o3", _make_job_fields("exec-order-3")),
                timeout=5.0,
            )

        assert valkey.ends_at_status == {"failed": 1}

    @pytest.mark.asyncio
    async def test_a_terminal_event_that_cannot_be_stored_still_ends_the_run(self):
        valkey = _FakeValkey()
        worker = _make_worker(valkey)
        _seed_queued_execution(valkey, "exec-order-4")
        executor = AsyncMock()
        executor.run = AsyncMock(side_effect=RuntimeError("model unavailable"))

        publish = EventBuffer.publish

        async def refuse_terminal(buffer, event, *args, **kwargs):
            if isinstance(event, ResponseEndEvent):
                raise ConnectionError("buffer down")
            return await publish(buffer, event, *args, **kwargs)

        with (
            patch.object(worker, "_create_executor", return_value=executor),
            patch.object(EventBuffer, "publish", refuse_terminal),
            patch("fangorn.entmoot.application.worker.logger") as logger,
        ):
            await asyncio.wait_for(
                worker._process_job("msg-o4", _make_job_fields("exec-order-4")),
                timeout=5.0,
            )

        assert valkey.hashes["exec:exec-order-4"]["status"] == "failed"
        warnings = [str(call.args[0]) for call in logger.warning.call_args_list]
        assert any(
            "Terminal event for exec-order-4 was not published" in w for w in warnings
        )

    @pytest.mark.asyncio
    async def test_a_script_run_whose_script_cannot_be_read(self):
        valkey = _OrderRecordingValkey()
        worker = _make_worker(valkey)
        _seed_queued_execution(valkey, "exec-order-5")
        payload = ScriptJobPayload(
            execution_id="exec-order-5",
            script_id="script-gone",
            workspace_id="ws-1",
            user_id="user-1",
            request_context=_make_context().model_dump_json(),
        )
        fields = {
            "job_type": "script",
            "execution_id": "exec-order-5",
            "payload": payload.model_dump_json(),
        }
        worker._script_store = AsyncMock()
        worker._script_store.get = AsyncMock(return_value=None)

        with patch.object(
            worker, "_resolve_auth_token", AsyncMock(side_effect=lambda c, _f: c)
        ):
            await asyncio.wait_for(
                worker._process_script_job("msg-o5", fields, fields["payload"]),
                timeout=5.0,
            )

        assert valkey.ends_at_status == {"failed": 1}

    @pytest.mark.asyncio
    async def test_a_run_that_fails_before_it_starts(self):
        valkey = _OrderRecordingValkey()
        worker = _make_worker(valkey)
        _seed_queued_execution(valkey, "exec-order-6")

        await worker._fail_lifecycle("exec-order-6", "bad context", "agent")

        assert valkey.ends_at_status == {"failed": 1}

    @pytest.mark.asyncio
    async def test_a_run_already_terminal_gets_no_second_terminal_event(self):
        valkey = _OrderRecordingValkey()
        worker = _make_worker(valkey)
        _seed_queued_execution(valkey, "exec-order-7")
        valkey.hashes["exec:exec-order-7"]["status"] = "cancelled"

        await worker._fail_lifecycle("exec-order-7", "bad context", "agent")

        assert valkey.response_end_events() == []
        assert valkey.hashes["exec:exec-order-7"]["status"] == "cancelled"

    @pytest.mark.asyncio
    async def test_an_orphaned_run(self):
        valkey = _OrderRecordingValkey()
        valkey.xrange_single = AsyncMock(return_value={"execution_id": "exec-order-8"})
        worker = _make_worker(valkey)
        _seed_queued_execution(valkey, "exec-order-8")

        await worker._fail_orphaned_execution("msg-o8")

        assert valkey.ends_at_status == {"failed": 1}

    @pytest.mark.asyncio
    async def test_a_job_cancelled_while_publishing_its_terminal_still_ends(self):
        valkey = _FakeValkey()
        worker = _make_worker(valkey)
        _seed_queued_execution(valkey, "exec-order-9")
        executor = AsyncMock()
        executor.run = AsyncMock(side_effect=RuntimeError("model unavailable"))
        publishing = asyncio.Event()
        publish = EventBuffer.publish

        async def stall_terminal(buffer, event, *args, **kwargs):
            if isinstance(event, ResponseEndEvent):
                publishing.set()
                await asyncio.sleep(3600)
            return await publish(buffer, event, *args, **kwargs)

        with (
            patch.object(worker, "_create_executor", return_value=executor),
            patch.object(EventBuffer, "publish", stall_terminal),
        ):
            job = asyncio.create_task(
                worker._process_job("msg-o9", _make_job_fields("exec-order-9"))
            )
            await asyncio.wait_for(publishing.wait(), timeout=5.0)
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job

        assert valkey.hashes["exec:exec-order-9"]["status"] == "failed"


class TestAScriptThatCannotBeFoundSaysWhy:
    @pytest.mark.asyncio
    async def test_its_error_event_is_stored_before_the_failed_terminal(self):
        valkey = _FakeValkey()
        worker = _make_worker(valkey)
        _seed_queued_execution(valkey, "exec-gone")
        payload = ScriptJobPayload(
            execution_id="exec-gone",
            script_id="script-gone",
            workspace_id="ws-1",
            user_id="user-1",
            request_context=_make_context().model_dump_json(),
        )
        fields = {
            "job_type": "script",
            "execution_id": "exec-gone",
            "payload": payload.model_dump_json(),
        }
        worker._script_store = AsyncMock()
        worker._script_store.get = AsyncMock(return_value=None)

        with patch.object(
            worker, "_resolve_auth_token", AsyncMock(side_effect=lambda c, _f: c)
        ):
            await asyncio.wait_for(
                worker._process_script_job("msg-gone", fields, fields["payload"]),
                timeout=5.0,
            )

        stored = valkey.zsets[EventBuffer.buffer_key("exec-gone")]
        events = [
            json.loads(member)
            for member, _ in sorted(stored.items(), key=lambda kv: kv[1])
        ]
        error, end = events
        assert error["__event_type__"] == "ErrorEvent"
        assert error["message"] == "Script script-gone not found"
        assert (end["__event_type__"], end["status"]) == ("ResponseEndEvent", "failed")
