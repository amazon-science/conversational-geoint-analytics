"""Tests for ScriptExecutor."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.entmoot.application.executors.script.executor import ScriptExecutor
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.script import Script
from fangorn.entmoot.infrastructure.sandbox.factory import SandboxFactory
from fangorn.heartwood.models import ToolContent, ToolContentType, ToolInvocationResult
from fangorn.heartwood.streaming.events import (
    ContentEvent,
    ErrorEvent,
    ResponseEndEvent,
)


def _make_script(
    code: str,
    sdk_scopes: list[str] | None = None,
    params: dict[str, Any] | None = None,
    name: str = "test-script",
) -> Script:
    return Script(
        id="script-tmpl-123",
        workspace_id="ws-test",
        name=name,
        code=code,
        sdk_scopes=sdk_scopes or [],
        params=params or {},
    )


@pytest.fixture
def mock_config():
    return EntmootConfig(sandbox_timeout_ms=30000)


@pytest.fixture
def mock_gateway():
    gw = AsyncMock()
    gw.invoke_tool = AsyncMock(
        return_value=MagicMock(
            is_error=False,
            content=[],
        )
    )
    return gw


@pytest.fixture
def executor(mock_gateway, mock_config):
    exc = ScriptExecutor(tool_gateway=mock_gateway, config=mock_config)
    yield exc
    exc.close()


def _fake_sandbox_factory(code_executor=None, namespaces=None):
    """Fake ISandboxFactory: hands back a stub code executor + namespaces.

    Injecting this keeps template tests at the port boundary — the executor
    only talks to ISandboxFactory, never to infrastructure sandbox internals.
    """
    sandbox = MagicMock()
    sandbox.build_namespaces.return_value = namespaces or {}
    sandbox.create_code_executor.return_value = code_executor or MagicMock()
    # The real factory's drain_call_logs() returns a list; the executor iterates
    # it to harvest output_refs, so the fake must too (a bare MagicMock would
    # return a non-iterable MagicMock and break the terminal event).
    sandbox.drain_call_logs.return_value = []
    return sandbox


class MockBuffer:
    """Minimal buffer that collects events without pub/sub."""

    def __init__(self):
        self.events: list = []
        self.saw_response_end = False

    async def publish(self, event):
        self.events.append(event)
        if event.get_event_type_name() == "response_end":
            self.saw_response_end = True

    async def execute(self, coro, timeout, response_id):
        await coro

    async def initialize(self, request):
        pass


def _make_request(script: Script, overrides: dict | None = None):
    request = MagicMock()
    request.script = script
    request.execution_id = "exec-test-1"
    request.execution_timeout = 60.0
    request.parameter_overrides = overrides or {}
    request.cancellation_token = None
    request.context = MagicMock()
    request.context.workspace_id = "ws-test"
    request.context.principal_id = "user-1"
    request.context.auth_token = "token"
    return request


class TestSingleStep:
    @pytest.mark.asyncio
    async def test_script_success(self, executor):
        script = _make_script("print('hello')")
        buffer = MockBuffer()
        request = _make_request(script)

        await executor.run(request, buffer)

        content_events = [e for e in buffer.events if isinstance(e, ContentEvent)]
        assert any("hello" in e.content for e in content_events)

        end_events = [e for e in buffer.events if isinstance(e, ResponseEndEvent)]
        assert len(end_events) == 1
        assert end_events[0].status == "completed"
        # The completed event carries a real wall-clock duration (not 0) so the
        # ExecutionRecord and the viewport's Recent-runs list show one.
        assert "duration_ms" in end_events[0].metadata
        assert isinstance(end_events[0].metadata["duration_ms"], int)

    @pytest.mark.asyncio
    async def test_printed_output_is_on_the_terminal_event(self, executor):
        """What the script PRINTED must reach the terminal event, not only the
        stream.

        ``scripts.invoke`` / ``GetExecutionStatus`` read the terminal
        ResponseEndEvent — the streamed ContentEvent is for the live UI. With the
        printed text only on the ContentEvent, a script whose whole purpose is
        ``print(count)`` returned a result with no visible answer, so the agent
        re-queried the output dataset to recover a number the run had already
        computed. Every adversarial scenario that ran a script was docked on
        efficiency for exactly that round trip.
        """
        script = _make_script("print('Active wildfires: 573')")
        buffer = MockBuffer()

        await executor.run(_make_request(script), buffer)

        end = [e for e in buffer.events if isinstance(e, ResponseEndEvent)][0]
        assert end.status == "completed"
        assert "573" in (end.metadata.get("final_content") or ""), (
            "the terminal event must carry the script's printed output — the "
            "caller cannot see the ContentEvent"
        )

    @pytest.mark.asyncio
    async def test_no_print_yields_empty_not_missing_final_content(self, executor):
        """A silent script still reports a (blank) answer rather than omitting it.

        The field must always be present so a consumer can distinguish "ran and
        printed nothing" from "field absent"; the latter reads as a broken run.
        """
        script = _make_script("x = 1")
        buffer = MockBuffer()

        await executor.run(_make_request(script), buffer)

        end = [e for e in buffer.events if isinstance(e, ResponseEndEvent)][0]
        assert end.metadata.get("final_content") == ""

    @pytest.mark.asyncio
    async def test_empty_code_completes(self, executor):
        script = _make_script("")
        buffer = MockBuffer()
        request = _make_request(script)

        await executor.run(request, buffer)

        end_events = [e for e in buffer.events if isinstance(e, ResponseEndEvent)]
        assert len(end_events) == 1
        assert end_events[0].status == "completed"


class TestMultiStatement:
    @pytest.mark.asyncio
    async def test_multi_statement_script(self, executor):
        """A script is one code body — multiple statements run in one pass."""
        script = _make_script("x = 10\ny = x * 2\nprint(f'result={y}')")
        buffer = MockBuffer()
        request = _make_request(script)

        await executor.run(request, buffer)

        content_events = [e for e in buffer.events if isinstance(e, ContentEvent)]
        output_events = [e for e in content_events if "result=20" in e.content]
        assert len(output_events) == 1

        end_events = [e for e in buffer.events if isinstance(e, ResponseEndEvent)]
        assert end_events[0].status == "completed"

    @pytest.mark.asyncio
    async def test_failure_surfaces_real_traceback(self, executor):
        script = _make_script("x = 1\n1 / 0\nprint('should not print')")
        buffer = MockBuffer()
        request = _make_request(script)

        await executor.run(request, buffer)

        error_events = [e for e in buffer.events if isinstance(e, ErrorEvent)]
        assert len(error_events) == 1
        assert "ZeroDivisionError" in error_events[0].message

        end_events = [e for e in buffer.events if isinstance(e, ResponseEndEvent)]
        assert len(end_events) == 1
        assert end_events[0].status == "failed"
        # The REAL traceback must ride the terminal event's metadata, not just
        # the streamed ErrorEvent — scripts.invoke/ExecuteScript read terminal
        # metadata, so without this the agent gets an opaque failure and thrashes
        # re-saving blind (#372 AC: real tracebacks on the terminal event).
        assert "ZeroDivisionError" in end_events[0].metadata["error"]
        # A failed run still carries a real wall-clock duration (every terminal
        # path stamps it) so the Recent-runs list shows a duration, not 0ms.
        assert isinstance(end_events[0].metadata.get("duration_ms"), int)


class TestParameterSubstitution:
    @pytest.mark.asyncio
    async def test_param_substitution_basic(self, executor):
        script = _make_script('name = $params.name\nprint(f"name={name}")')
        buffer = MockBuffer()
        request = _make_request(script, overrides={"name": "hello"})

        await executor.run(request, buffer)

        content_events = [e for e in buffer.events if isinstance(e, ContentEvent)]
        output = [e for e in content_events if "name=" in e.content]
        assert len(output) == 1
        assert "name=hello" in output[0].content

    @pytest.mark.asyncio
    async def test_saved_defaults_substitute_without_overrides(self, executor):
        """A script's saved params must feed substitution on a run with NO
        overrides (dry-run / scheduled). Without the saved defaults every
        $params.<name> fails with "Missing required template parameter" on the
        unattended path — breaking every parameterized script."""
        script = _make_script(
            'window = $params.timespan\nprint(f"window={window}")',
            params={"timespan": "7d"},
        )
        buffer = MockBuffer()
        request = _make_request(script, overrides={})  # no overrides — cron/dry-run

        await executor.run(request, buffer)

        end = [e for e in buffer.events if isinstance(e, ResponseEndEvent)][0]
        assert end.status == "completed"  # did NOT fail on missing param
        out = [
            e
            for e in buffer.events
            if isinstance(e, ContentEvent) and "window=" in e.content
        ]
        assert out and "window=7d" in out[0].content

    @pytest.mark.asyncio
    async def test_override_beats_saved_default(self, executor):
        """A per-run override wins over the script's saved default."""
        script = _make_script(
            'window = $params.timespan\nprint(f"window={window}")',
            params={"timespan": "7d"},
        )
        buffer = MockBuffer()
        request = _make_request(script, overrides={"timespan": "30d"})

        await executor.run(request, buffer)

        out = [
            e
            for e in buffer.events
            if isinstance(e, ContentEvent) and "window=" in e.content
        ]
        assert out and "window=30d" in out[0].content

    @pytest.mark.asyncio
    async def test_compound_value_inside_fstring_executes(self, executor):
        script = _make_script(
            'print(f"filters={$params.filters!r}")',
            params={"filters": {"kind": ["a", "b"]}},
        )
        buffer = MockBuffer()

        await executor.run(_make_request(script), buffer)

        output = "".join(
            event.content for event in buffer.events if isinstance(event, ContentEvent)
        )
        assert "filters={'kind': ['a', 'b']}" in output
        terminal = [
            event for event in buffer.events if isinstance(event, ResponseEndEvent)
        ][0]
        assert terminal.status == "completed"

    @pytest.mark.asyncio
    async def test_missing_param_raises(self, executor):
        script = _make_script("x = $params.missing")
        buffer = MockBuffer()
        request = _make_request(script, overrides={})

        await executor.run(request, buffer)

        error_events = [e for e in buffer.events if isinstance(e, ErrorEvent)]
        assert len(error_events) == 1
        assert "missing" in error_events[0].message

        end_events = [e for e in buffer.events if isinstance(e, ResponseEndEvent)]
        assert end_events[0].status == "failed"

    @pytest.mark.asyncio
    async def test_params_dict_injected(self, executor):
        script = _make_script('print(params["key"])')
        buffer = MockBuffer()
        request = _make_request(script, overrides={"key": "value"})

        await executor.run(request, buffer)

        content_events = [e for e in buffer.events if isinstance(e, ContentEvent)]
        output = [e for e in content_events if "value" in e.content]
        assert len(output) == 1

    @pytest.mark.asyncio
    async def test_code_without_params_runs_fine(self, executor):
        script = _make_script("print(42)")
        buffer = MockBuffer()
        request = _make_request(script, overrides={"unused": "val"})

        await executor.run(request, buffer)

        end_events = [e for e in buffer.events if isinstance(e, ResponseEndEvent)]
        assert end_events[0].status == "completed"


class TestCleanup:
    @pytest.mark.asyncio
    async def test_cleanup_called_on_success(self, mock_gateway, mock_config):
        script = _make_script("x = 1")
        buffer = MockBuffer()
        request = _make_request(script)

        mock_instance = MagicMock()
        mock_instance.execute.return_value = MagicMock(
            output="", success=True, error=None
        )
        sandbox = _fake_sandbox_factory(code_executor=mock_instance)

        executor = ScriptExecutor(
            tool_gateway=mock_gateway, config=mock_config, sandbox_factory=sandbox
        )
        try:
            await executor.run(request, buffer)
        finally:
            executor.close()

        mock_instance.cleanup.assert_called_once()

    @pytest.mark.asyncio
    async def test_timeout_uses_existing_failed_terminal_contract(
        self, mock_gateway, mock_config
    ):
        mock_config.sandbox_timeout_ms = 1_000
        script = _make_script("while True:\n    pass")
        buffer = MockBuffer()
        request = _make_request(script)

        mock_instance = MagicMock()
        mock_instance.execute.side_effect = TimeoutError(
            "Script exceeded its isolated execution deadline"
        )
        sandbox = _fake_sandbox_factory(code_executor=mock_instance)
        executor = ScriptExecutor(
            tool_gateway=mock_gateway,
            config=mock_config,
            sandbox_factory=sandbox,
        )
        try:
            await executor.run(request, buffer)
        finally:
            executor.close()

        errors = [event for event in buffer.events if isinstance(event, ErrorEvent)]
        terminals = [
            event for event in buffer.events if isinstance(event, ResponseEndEvent)
        ]
        assert len(errors) == 1
        assert errors[0].error_type == "Timeout"
        assert len(terminals) == 1
        assert terminals[0].status == "failed"
        assert terminals[0].metadata["error"] == "Script timed out after 1s"
        mock_instance.cleanup.assert_called_once()

    @pytest.mark.asyncio
    async def test_cleanup_called_on_failure(self, mock_gateway, mock_config):
        script = _make_script("1/0")
        buffer = MockBuffer()
        request = _make_request(script)

        mock_instance = MagicMock()
        mock_instance.execute.return_value = MagicMock(
            output="ZeroDivisionError", success=False, error="division by zero"
        )
        sandbox = _fake_sandbox_factory(code_executor=mock_instance)

        executor = ScriptExecutor(
            tool_gateway=mock_gateway, config=mock_config, sandbox_factory=sandbox
        )
        try:
            await executor.run(request, buffer)
        finally:
            executor.close()

        mock_instance.cleanup.assert_called_once()


class TestSdkScopes:
    @pytest.mark.asyncio
    async def test_sdk_scopes_restrict_namespaces(self, mock_gateway, mock_config):
        script = _make_script("print('ml' in dir())", sdk_scopes=["ml"])
        buffer = MockBuffer()
        request = _make_request(script)

        # The executor asks the sandbox factory for exactly script.sdk_scopes.
        code_executor = MagicMock()
        code_executor.execute.return_value = MagicMock(
            output="", success=True, error=None
        )
        sandbox = _fake_sandbox_factory(
            code_executor=code_executor, namespaces={"ml": MagicMock()}
        )

        executor = ScriptExecutor(
            tool_gateway=mock_gateway, config=mock_config, sandbox_factory=sandbox
        )
        try:
            await executor.run(request, buffer)
        finally:
            executor.close()

        # Exactly script.sdk_scopes, and emit_events=True so a script's SDK tool
        # calls surface as ToolCall/ToolReturn events on the stream (the "real
        # tool work" guarantee — a completed run must be observable, not
        # green-but-anemic). The script's identity is also bound into the
        # ``alerts`` scope so alerts.alarm(...) records against this script.
        sandbox.build_namespaces.assert_called_once_with(
            ["ml"],
            emit_events=True,
            alert_script_id="script-tmpl-123",
            alert_execution_id="exec-test-1",
        )


class TestOutputRefHarvest:
    """A completed script run must report the datasets it produced.

    The output_refs are derived from the sandbox call log. Without this a
    script's output is opaque — the recorded blocker for plans-as-code.
    """

    def _entry(self, tool_name, *, result=None, datastore_ref=None, is_error=False):
        from fangorn.entmoot.domain.models.call_log import CallLogEntry

        return CallLogEntry(
            id=f"cedar-{tool_name}",
            tool_name=tool_name,
            arguments={},
            result=result,
            is_error=is_error,
            datastore_ref=datastore_ref,
        )

    def test_harvests_refs_in_creation_order_deduped(self):
        from fangorn.entmoot.domain.call_log_outputs import output_refs_from_call_log

        entries = [
            self._entry(
                "analytics.sql",
                result={"id": "ds-1", "location": "s3://b/1", "title": "first"},
                datastore_ref="ds-1",
            ),
            self._entry("workspace.find", result={"title": "no id here"}),
            self._entry(
                "analytics.sql",
                result={"id": "ds-2", "location": "s3://b/2"},
                datastore_ref="ds-2",
            ),
            # Duplicate id → collapsed.
            self._entry(
                "analytics.sql",
                result={"id": "ds-1", "location": "s3://b/1"},
                datastore_ref="ds-1",
            ),
        ]

        refs = output_refs_from_call_log(entries)

        assert [r["id"] for r in refs] == ["ds-1", "ds-2"]
        # Full result fields are preserved on the ref (UI/lineage want them).
        assert refs[0]["title"] == "first"

    def test_read_result_with_an_id_is_not_reported_as_an_output(self):
        from fangorn.entmoot.domain.call_log_outputs import output_refs_from_call_log

        entries = [
            self._entry(
                "workspace.find",
                result={"id": "existing-input", "location": "s3://b/input"},
            )
        ]

        assert output_refs_from_call_log(entries) == []

    def test_skips_errors_and_script_artifacts(self):
        from fangorn.entmoot.domain.call_log_outputs import output_refs_from_call_log

        entries = [
            self._entry(
                "boom", result={"id": "ds-err", "location": "s3://b/e"}, is_error=True
            ),
            self._entry("save_script", datastore_ref="script-abc"),
            self._entry("data.query", datastore_ref="ds-good"),
        ]

        refs = output_refs_from_call_log(entries)

        assert [r["id"] for r in refs] == ["ds-good"]

    def test_empty_call_log_yields_no_refs(self):
        from fangorn.entmoot.domain.call_log_outputs import output_refs_from_call_log

        assert output_refs_from_call_log([]) == []

    @pytest.mark.asyncio
    async def test_terminal_event_carries_output_refs(self, mock_gateway, mock_config):
        script = _make_script("x = 1")
        buffer = MockBuffer()
        request = _make_request(script)

        code_executor = MagicMock()
        code_executor.execute.return_value = MagicMock(
            output="", success=True, error=None
        )
        sandbox = _fake_sandbox_factory(code_executor=code_executor)
        sandbox.drain_call_logs.return_value = [
            self._entry(
                "analytics.sql",
                result={"id": "ds-out", "location": "s3://b"},
                datastore_ref="ds-out",
            ),
        ]

        executor = ScriptExecutor(
            tool_gateway=mock_gateway, config=mock_config, sandbox_factory=sandbox
        )
        try:
            await executor.run(request, buffer)
        finally:
            executor.close()

        end = [e for e in buffer.events if isinstance(e, ResponseEndEvent)][0]
        assert end.status == "completed"
        assert end.metadata["output_refs"] == [{"id": "ds-out", "location": "s3://b"}]
        assert end.metadata["output_ref"] == {"id": "ds-out", "location": "s3://b"}


class TestToolEventPublishing:
    """A script run must surface its SDK tool calls as stream events — the
    "real tool work" guarantee. Without wiring the buffer as the invoker's
    publish sink, a completed run emits only response_start/content/
    response_end (green-but-anemic): the tool activity is invisible to the UI
    and indistinguishable from a run that did nothing."""

    @pytest.mark.asyncio
    async def test_default_factory_wired_with_publish_sink_and_emit(
        self, mock_gateway, mock_config
    ):
        from unittest.mock import patch

        script = _make_script("print('ok')", sdk_scopes=["data"])
        buffer = MockBuffer()
        request = _make_request(script)

        code_executor = MagicMock()
        code_executor.execute.return_value = MagicMock(
            output="ok", success=True, error=None
        )
        fake = _fake_sandbox_factory(code_executor=code_executor)

        # No injected factory → the executor builds a real SandboxFactory; patch
        # it to capture the constructor kwargs + the build_namespaces call.
        with patch(
            "fangorn.entmoot.application.executors.script.executor.SandboxFactory",
            return_value=fake,
        ) as factory_cls:
            executor = ScriptExecutor(tool_gateway=mock_gateway, config=mock_config)
            try:
                await executor.run(request, buffer)
            finally:
                executor.close()

        # The factory was constructed with the buffer as the publish sink + the
        # run's response_id, so SDK calls can emit ToolCall/ToolReturn events.
        _, kwargs = factory_cls.call_args
        assert kwargs.get("publish") == buffer.publish
        assert kwargs.get("response_id") == request.execution_id
        assert kwargs.get("wrap_objects") is True
        # And per-call event emission is turned on, with the script's identity
        # bound into the ``alerts`` scope.
        fake.build_namespaces.assert_called_once_with(
            ["data"],
            emit_events=True,
            alert_script_id="script-tmpl-123",
            alert_execution_id="exec-test-1",
        )


class TestTheRunHonoursTheSandboxGuards:
    """A saved script is a persisted cell, so the guards chat's cells run under
    bound it too: here the configured total-call budget."""

    @pytest.mark.asyncio
    async def test_a_call_past_the_configured_budget_is_refused(self, mock_gateway):
        mock_gateway.invoke_tool = AsyncMock(
            return_value=ToolInvocationResult(
                content=[ToolContent(type=ToolContentType.TEXT, text="ok")]
            )
        )
        config = EntmootConfig(sandbox_timeout_ms=30000, sandbox_max_total_calls=10)
        script = _make_script(
            "for n in range(11):\n    tools.call('srv_Read', n=n)",
            sdk_scopes=["tools"],
        )
        buffer = MockBuffer()
        executor = ScriptExecutor(tool_gateway=mock_gateway, config=config)
        try:
            await executor.run(_make_request(script), buffer)
        finally:
            executor.close()

        end = [e for e in buffer.events if isinstance(e, ResponseEndEvent)][0]
        assert end.status == "failed"
        assert "budget exhausted (10 calls" in end.metadata["error"]
        assert mock_gateway.invoke_tool.await_count == 10

    @pytest.mark.asyncio
    async def test_every_guard_the_factory_forwards_is_the_configured_one(
        self, mock_gateway
    ):
        config = EntmootConfig(
            sandbox_timeout_ms=30000,
            sandbox_max_identical_calls=4,
            sandbox_max_total_calls=50,
            sandbox_replay_max_bytes=2048,
            sandbox_replay_cache_max_bytes=128 * 1024,
            sdk_tool_name_hint_max_matches=3,
            sdk_repeat_effect_notice_floor=6,
            sandbox_max_replays_per_signature=5,
        )
        code_executor = MagicMock()
        code_executor.execute.return_value = MagicMock(
            output="", success=True, error=None
        )
        fake = _fake_sandbox_factory(code_executor=code_executor)
        with patch(
            "fangorn.entmoot.application.executors.script.executor.SandboxFactory",
            return_value=fake,
            knobs_from=SandboxFactory.knobs_from,
        ) as factory_cls:
            executor = ScriptExecutor(tool_gateway=mock_gateway, config=config)
            try:
                await executor.run(_make_request(_make_script("x = 1")), MockBuffer())
            finally:
                executor.close()

        _, kwargs = factory_cls.call_args
        assert {
            knob: kwargs.get(knob) for knob in SandboxFactory.OVERRIDABLE_KNOBS
        } == {
            "max_identical_calls": 4,
            "max_total_calls": 50,
            "replay_max_bytes": 2048,
            "replay_cache_max_bytes": 128 * 1024,
            "tool_name_hint_max_matches": 3,
            "repeat_effect_notice_floor": 6,
            "max_replays_per_signature": 5,
        }


class TestEveryTerminalCarriesDuration:
    """`duration_ms` must be on EVERY terminal event, not just the happy path.

    The persisted ExecutionRecord reads its duration straight off the terminal
    event's metadata (`persistence._flush`: `meta.get("duration_ms", 0)`) — it
    never measures anything itself. So any terminal published without the stamp
    silently records the run as 0ms, which is what the viewport then displays.
    Coverage that only exercises the SUCCESS terminal misses that, so this
    enumerates the failure terminals instead of trusting one path.
    """

    @staticmethod
    def _terminal(buffer: MockBuffer) -> ResponseEndEvent:
        ends = [e for e in buffer.events if isinstance(e, ResponseEndEvent)]
        assert len(ends) == 1, f"expected exactly one terminal, got {len(ends)}"
        return ends[0]

    def _assert_stamped(self, end: ResponseEndEvent) -> None:
        assert "duration_ms" in (end.metadata or {}), (
            f"terminal status={end.status} has no duration_ms — the persisted "
            "ExecutionRecord will read 0ms"
        )
        assert isinstance(end.metadata["duration_ms"], int)
        assert end.metadata["duration_ms"] >= 0

    @pytest.mark.asyncio
    async def test_failed_script_terminal_is_stamped(self, executor):
        buffer = MockBuffer()
        await executor.run(_make_request(_make_script("1 / 0")), buffer)
        end = self._terminal(buffer)
        assert end.status == "failed"
        self._assert_stamped(end)

    @pytest.mark.asyncio
    async def test_invalid_sdk_scope_terminal_is_stamped(self, executor):
        # ConfigurationError path: build_namespaces raises on an unknown scope.
        buffer = MockBuffer()
        script = _make_script("print('x')", sdk_scopes=["not-a-real-namespace"])
        await executor.run(_make_request(script), buffer)
        end = self._terminal(buffer)
        assert end.status == "failed"
        self._assert_stamped(end)

    @pytest.mark.asyncio
    async def test_missing_parameter_terminal_is_stamped(self, executor):
        # ParameterError path: the code references a $params key with no default
        # and no override.
        buffer = MockBuffer()
        script = _make_script("threshold = $params.absent_key")
        await executor.run(_make_request(script), buffer)
        end = self._terminal(buffer)
        assert end.status == "failed"
        self._assert_stamped(end)

    @pytest.mark.asyncio
    async def test_success_terminal_is_stamped(self, executor):
        buffer = MockBuffer()
        await executor.run(_make_request(_make_script("print('ok')")), buffer)
        end = self._terminal(buffer)
        assert end.status == "completed"
        self._assert_stamped(end)

    @pytest.mark.asyncio
    async def test_empty_script_terminal_is_stamped(self, executor):
        buffer = MockBuffer()
        await executor.run(_make_request(_make_script("")), buffer)
        self._assert_stamped(self._terminal(buffer))


class TestPoolSizing:
    """The pool must be sized to the worker's concurrency, not to 1.

    This is the throughput half of the scripts move: ``ThreadPoolExecutor(
    max_workers=1)`` meant N concurrent script jobs ran strictly serially no
    matter how many slots the worker handed out, so a scheduler fan-out aged in
    the queue until delivery retries redelivered work that had never failed.

    Untested until now, and worse than untested: ``mock_config`` is a bare
    MagicMock, so ``getattr(config, "worker_concurrency", 1)`` returns an
    auto-created MagicMock rather than reaching the default — ``isinstance(..., int)``
    is False and every other test in this file silently falls through to the
    ``else 1`` branch. The regression these tests prevent (back to a serial pool)
    would have passed CI green.
    """

    def _pool_size(self, mock_gateway, concurrency) -> int:
        config = MagicMock()
        config.sandbox_timeout_ms = 30000
        config.worker_concurrency = concurrency
        executor = ScriptExecutor(tool_gateway=mock_gateway, config=config)
        try:
            return executor._pool._max_workers
        finally:
            executor.close()

    def test_pool_matches_worker_concurrency(self, mock_gateway):
        assert self._pool_size(mock_gateway, 4) == 4

    @pytest.mark.parametrize("bad", [0, -1])
    def test_a_nonpositive_concurrency_clamps_to_one(self, mock_gateway, bad):
        """A misconfigured 0 must not construct a pool with no threads."""
        assert self._pool_size(mock_gateway, bad) == 1

    def test_a_non_int_concurrency_falls_back_to_one(self, mock_gateway):
        """Sizing a pool with a MagicMock would raise at construction.

        The isinstance guard exists so a bad config fails where the config is
        wrong, not deep inside ThreadPoolExecutor — and so this file's own mock
        config cannot blow up every test.
        """
        assert self._pool_size(mock_gateway, MagicMock()) == 1
        assert self._pool_size(mock_gateway, "8") == 1
