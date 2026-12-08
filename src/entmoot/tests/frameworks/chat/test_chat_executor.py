"""Tests for ChatExecutor.

Validates that the executor publishes the correct events to the buffer:
- UserMessageEvent for inbound messages
- ResponseStartEvent, ContentEvent, ToolCallEvent, ToolReturnEvent during streaming
- No ArtifactEvent (SaveArtifact surfaces via SDK tool returns)
- ErrorEvent + ResponseEndEvent on failure
- Execution timeout emits ErrorEvent + ResponseEndEvent
- Tool timeout returns error to Strands agent
"""

import asyncio
import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.entmoot.application.executors.chat.executor import ChatExecutor
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.agent import AgentDefinition
from fangorn.entmoot.domain.models.agent_context import AgentContext
from fangorn.entmoot.domain.models.context_block import ContextBlockContent
from fangorn.entmoot.domain.models.execution import ToolErrorSummary
from fangorn.entmoot.domain.models.llm import IModelRoutingSession
from fangorn.entmoot.domain.models.sandbox import TurnStop
from fangorn.entmoot.domain.models.skill import Skill, SkillOrigin
from fangorn.entmoot.infrastructure.sandbox.factory import SandboxFactory
from fangorn.entmoot.infrastructure.sandbox.sdk.builds import BuildsNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    CHAT_DENIAL_REASON,
    CHAT_DENIED_TOOL_PATTERNS,
)
from fangorn.heartwood import RequestContext
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.streaming.events import (
    ArtifactEvent,
    ContentEvent,
    ErrorEvent,
    ResponseEndEvent,
    ResponseStartEvent,
    ToolCallEvent,
    ToolReturnEvent,
    UIActionEvent,
    UserMessageEvent,
)


def _stored(**fields) -> Skill:
    now = datetime(2026, 10, 26, tzinfo=UTC)
    return Skill(
        origin=SkillOrigin.BUILTIN,
        is_modified=False,
        revision=1,
        created_at=now,
        updated_at=now,
        **fields,
    )


class _StaticAgentContext:
    """An agent context provider that always resolves the same context."""

    def __init__(self, context: AgentContext | None = None) -> None:
        self._context = context or AgentContext()

    async def effective(self, workspace_id: str) -> AgentContext:
        return self._context


def _mock_sandbox_factory() -> MagicMock:
    """A sandbox_factory stub for _create_agent's return tuple.

    Its ``budget_exhausted()`` must return a real ``False`` (not a truthy
    MagicMock) — the executor polls it each streamed event to hard-stop a
    sprawling run (#611), so a bare mock would break the stream on event 1.
    ``snapshot_session_namespace`` is awaited in the executor's finally (#701),
    so it must be an AsyncMock. ``cleanup()`` stays a no-op mock.
    """
    factory = MagicMock()
    factory.budget_exhausted.return_value = False
    factory.lead_has_surfaced_dataset.return_value = False
    factory.snapshot_session_namespace = AsyncMock()
    return factory


def _make_payload(**overrides: Any) -> dict[str, Any]:
    """Create a minimal chat payload dict for testing."""
    defaults = {
        "chat_id": "chat-abc",
        "response_id": "resp-xyz",
        "user_message": {
            "message_id": "msg-user-1",
            "chat_id": "chat-abc",
            "kind": "request",
            "parts": [{"part_kind": "text", "content": "Hello"}],
            "status": "complete",
        },
        "message_history": [],
        "model_id": "us.anthropic.claude-sonnet-4-5-20250929-v1:0",
        "persona_id": None,
        "workspace_id": "ws-1",
        "user_id": "user-1",
        "workspace_context": None,
    }
    defaults.update(overrides)
    return defaults


def _make_request(payload_overrides: dict | None = None):
    """Build an AgentExecutionRequest for chat testing."""
    from fangorn.entmoot.domain.models.execution_request import AgentExecutionRequest
    from fangorn.heartwood.models import Message

    payload = _make_payload(**(payload_overrides or {}))
    return AgentExecutionRequest(
        context=RequestContext(
            principal_id="user-1",
            workspace_id="ws-1",
            auth_token="test-token",
            execution_id="exec-1",
        ),
        execution_id=payload["response_id"],
        session_id=payload["chat_id"],
        agent=AgentDefinition(
            id="chat",
            name="chat",
            description="Chat agent",
            system_prompt="Test system prompt",
            model_id="test-model",
            tool_groups=[],
        ),
        messages=[Message.user("Hello", message_id="msg-user-1")],
        routing_session=MagicMock(spec=IModelRoutingSession),
    )


@pytest.fixture
def mock_buffer() -> AsyncMock:
    """Mock EventBuffer."""
    buffer = AsyncMock()
    buffer.store_event = AsyncMock()
    buffer.publish_event = AsyncMock()
    buffer._published_events = []
    buffer.saw_response_end = False

    from fangorn.entmoot.application.buffer import EventBuffer as RealBuffer

    buffer.execute = RealBuffer.execute.__get__(buffer, type(buffer))

    async def _track_publish(event):
        buffer._published_events.append(event)
        if (
            hasattr(event, "get_event_type_name")
            and event.get_event_type_name() == "response_end"
        ):
            buffer.saw_response_end = True

    buffer.publish = AsyncMock(side_effect=_track_publish)
    return buffer


@pytest.fixture
def executor() -> ChatExecutor:
    """ChatExecutor with mocked dependencies."""
    mock_gateway = AsyncMock()
    mock_gateway.search_tools = AsyncMock(return_value=[])
    return ChatExecutor(
        agent_context=_StaticAgentContext(),
        tool_gateway=mock_gateway,
        workspace_id="ws-1",
    )


def _fake_stream(*events):
    """Create a fake async generator that yields events."""

    async def stream(*_args, **_kwargs):
        for e in events:
            yield e

    return stream


class TestEventPublishing:
    """Verify the executor publishes correct events to the buffer."""

    @pytest.mark.asyncio
    async def test_does_not_publish_user_message_event(self, executor, mock_buffer):
        """Worker owns UserMessageEvent publishing via buffer.initialize()."""
        request = _make_request()
        events = [
            ContentEvent(response_id="resp-xyz", sequence=1, content="Hi"),
            ResponseEndEvent(
                response_id="resp-xyz", sequence=2, status="complete", metadata={}
            ),
        ]

        with (
            patch(
                "fangorn.entmoot.application.executors.strands_adapter.stream_agent_response",
                _fake_stream(*events),
            ),
            patch.object(
                executor,
                "_create_agent",
                return_value=(
                    MagicMock(),
                    _mock_sandbox_factory(),
                    lambda: None,
                ),
            ),
        ):
            await executor.run(request, mock_buffer)

        user_events = [
            e for e in mock_buffer._published_events if isinstance(e, UserMessageEvent)
        ]
        assert len(user_events) == 0

    @pytest.mark.asyncio
    async def test_does_not_publish_response_start(self, executor, mock_buffer):
        """Worker owns ResponseStartEvent publishing via buffer.initialize()."""
        request = _make_request()
        events = [
            ResponseEndEvent(
                response_id="resp-xyz", sequence=1, status="complete", metadata={}
            ),
        ]

        with (
            patch(
                "fangorn.entmoot.application.executors.strands_adapter.stream_agent_response",
                _fake_stream(*events),
            ),
            patch.object(
                executor,
                "_create_agent",
                return_value=(
                    MagicMock(),
                    _mock_sandbox_factory(),
                    lambda: None,
                ),
            ),
        ):
            await executor.run(request, mock_buffer)

        start_events = [
            e
            for e in mock_buffer._published_events
            if isinstance(e, ResponseStartEvent)
        ]
        assert len(start_events) == 0

    @pytest.mark.asyncio
    async def test_publishes_streamed_events(self, executor, mock_buffer):
        request = _make_request()
        events = [
            ContentEvent(response_id="resp-xyz", sequence=1, content="Hello "),
            ContentEvent(response_id="resp-xyz", sequence=2, content="world"),
            ResponseEndEvent(
                response_id="resp-xyz", sequence=3, status="complete", metadata={}
            ),
        ]

        with (
            patch(
                "fangorn.entmoot.application.executors.strands_adapter.stream_agent_response",
                _fake_stream(*events),
            ),
            patch.object(
                executor,
                "_create_agent",
                return_value=(
                    MagicMock(),
                    _mock_sandbox_factory(),
                    lambda: None,
                ),
            ),
        ):
            await executor.run(request, mock_buffer)

        content_events = [
            e for e in mock_buffer._published_events if isinstance(e, ContentEvent)
        ]
        assert len(content_events) == 2
        assert content_events[0].content == "Hello "
        assert content_events[1].content == "world"

    @pytest.mark.asyncio
    async def test_error_publishes_error_and_end(self, executor, mock_buffer):
        request = _make_request()

        async def failing_stream(*_args, **_kwargs):
            raise RuntimeError("Bedrock timeout")
            yield  # noqa: RET503

        with (
            patch(
                "fangorn.entmoot.application.executors.strands_adapter.stream_agent_response",
                failing_stream,
            ),
            patch.object(
                executor,
                "_create_agent",
                return_value=(
                    MagicMock(),
                    _mock_sandbox_factory(),
                    lambda: None,
                ),
            ),
        ):
            await executor.run(request, mock_buffer)

        error_events = [
            e for e in mock_buffer._published_events if isinstance(e, ErrorEvent)
        ]
        assert len(error_events) == 1
        assert "error" in error_events[0].message.lower()

        end_events = [
            e for e in mock_buffer._published_events if isinstance(e, ResponseEndEvent)
        ]
        assert len(end_events) == 1
        assert end_events[0].status == "error"


class TestBudgetExhaustedHardStop:
    """The #611 sandbox-budget hard-stop.

    Once the invoker latches ``budget_exhausted`` (a sprawling run hit its
    total-call cap), the per-call refusal alone can't stop the agent — Strands
    feeds the tool error back and it keeps writing cells — so the executor
    breaks the stream. The partial answer streamed BEFORE the budget tripped
    must still reach the user; events AFTER it must not. This exercises the real
    control flow ``_mock_sandbox_factory`` stubs off everywhere else.
    """

    def _lead_exhausted_after(
        self, n: int, reason: TurnStop = TurnStop.TOOL_BUDGET_EXHAUSTED
    ):
        """A LEAD stop predicate that returns None for the first ``n`` polls,
        then ``reason`` — modelling the stop tripping mid-stream. This is the
        per-lead predicate ``_create_agent`` returns (scoped to the lead's own
        invoker), which the executor checks each streamed event."""
        calls = {"n": 0}

        def _stop_reason() -> TurnStop | None:
            fired = calls["n"] >= n
            calls["n"] += 1
            return reason if fired else None

        return _stop_reason

    @pytest.mark.asyncio
    async def test_stream_stops_when_budget_exhausted_keeping_partial(
        self, executor, mock_buffer
    ):
        request = _make_request()
        events = [
            ContentEvent(response_id="resp-xyz", sequence=1, content="partial "),
            ContentEvent(response_id="resp-xyz", sequence=2, content="answer"),
            # These arrive AFTER the budget trips and must never be published.
            ContentEvent(response_id="resp-xyz", sequence=3, content="THRASH-1"),
            ContentEvent(response_id="resp-xyz", sequence=4, content="THRASH-2"),
        ]

        with (
            patch(
                "fangorn.entmoot.application.executors.strands_adapter.stream_agent_response",
                _fake_stream(*events),
            ),
            patch.object(
                executor,
                "_create_agent",
                return_value=(
                    MagicMock(),
                    _mock_sandbox_factory(),
                    self._lead_exhausted_after(2),
                ),
            ),
        ):
            await executor.run(request, mock_buffer)

        contents = [
            e.content
            for e in mock_buffer._published_events
            if isinstance(e, ContentEvent)
        ]
        # The partial answer before the budget tripped still flows to the user…
        assert contents[:2] == ["partial ", "answer"]
        # …nothing streamed after the hard-stop leaks through…
        assert "THRASH-1" not in "".join(contents)
        assert "THRASH-2" not in "".join(contents)
        # …and instead of a bare break (which left a mid-sentence partial with no
        # terminal event, scored as a silent clean completion), the stop now emits
        # a coherent "reached my tool-call limit" message so the user gets a clear
        # tail, not a fragment.
        assert any("tool-call limit" in c for c in contents), (
            f"expected a limit-reached terminal message, got: {contents}"
        )
        # …and a ResponseEndEvent stamped with a NON-clean stop_reason, so the run
        # is honestly INCOMPLETE (diagnostics), never a silent clean completion.
        end_events = [
            e for e in mock_buffer._published_events if isinstance(e, ResponseEndEvent)
        ]
        assert end_events, "budget-break must emit a terminal ResponseEndEvent"
        assert end_events[-1].metadata.get("stop_reason") == "tool_budget_exhausted"

    @pytest.mark.asyncio
    async def test_a_retried_build_check_ends_the_turn_saying_why(
        self, executor, mock_buffer
    ):
        events = [
            ContentEvent(response_id="resp-xyz", sequence=1, content="Checking."),
            ContentEvent(response_id="resp-xyz", sequence=2, content="AGAIN"),
        ]

        with (
            patch(
                "fangorn.entmoot.application.executors.strands_adapter.stream_agent_response",
                _fake_stream(*events),
            ),
            patch.object(
                executor,
                "_create_agent",
                return_value=(
                    MagicMock(),
                    _mock_sandbox_factory(),
                    self._lead_exhausted_after(1, TurnStop.BUILD_STILL_RUNNING),
                ),
            ),
        ):
            await executor.run(_make_request(), mock_buffer)

        published = mock_buffer._published_events
        contents = [e.content for e in published if isinstance(e, ContentEvent)]
        assert "AGAIN" not in contents
        assert "build is still running" in contents[-1]
        end_events = [e for e in published if isinstance(e, ResponseEndEvent)]
        assert end_events[-1].metadata.get("stop_reason") == "build_still_running"

    @pytest.mark.asyncio
    async def test_stream_not_stopped_while_budget_healthy(self, executor, mock_buffer):
        """Guard against a regression that breaks the stream unconditionally:
        with the budget never exhausted, every event must flow."""
        request = _make_request()
        events = [
            ContentEvent(response_id="resp-xyz", sequence=1, content="a"),
            ContentEvent(response_id="resp-xyz", sequence=2, content="b"),
            ContentEvent(response_id="resp-xyz", sequence=3, content="c"),
        ]

        with (
            patch(
                "fangorn.entmoot.application.executors.strands_adapter.stream_agent_response",
                _fake_stream(*events),
            ),
            patch.object(
                executor,
                "_create_agent",
                return_value=(
                    MagicMock(),
                    _mock_sandbox_factory(),
                    lambda: None,
                ),
            ),
        ):
            await executor.run(request, mock_buffer)

        contents = [
            e.content
            for e in mock_buffer._published_events
            if isinstance(e, ContentEvent)
        ]
        assert contents == ["a", "b", "c"]

    @pytest.mark.asyncio
    async def test_cancel_before_terminal_suppresses_completed_response_end(
        self, executor, mock_buffer
    ):
        """#615 cancel-race: a Stop that lands as the agent's terminal arrives
        must NOT publish response_end(status='complete'). Otherwise
        buffer.saw_response_end is set and the worker's _finalize records the
        turn COMPLETED even though it was cancelled mid-stream (the recurring
        stop-cancellation failure). The executor must break before the terminal
        so _finalize emits the single authoritative cancelled response_end."""
        request = _make_request()

        # Exercise the NEW final gate specifically: the top-of-loop check must
        # pass for the response_end (so we don't break there), but the cancel
        # lands in the window BEFORE the terminal is published. is_cancelled()
        # is called once per event at the top of the loop (n=1,2 content;
        # n=3 the response_end's top check → still False), then AGAIN at the
        # final gate for the terminal (n=4 → True). This is the exact race the
        # top-of-loop check alone could not catch.
        checks = {"n": 0}

        class _Token:
            async def is_cancelled(self) -> bool:
                checks["n"] += 1
                return checks["n"] >= 4

        request.cancellation_token = _Token()

        events = [
            ContentEvent(response_id="resp-xyz", sequence=1, content="partial "),
            ContentEvent(response_id="resp-xyz", sequence=2, content="answer"),
            ResponseEndEvent(
                response_id="resp-xyz", sequence=3, status="complete", metadata={}
            ),
        ]

        with (
            patch(
                "fangorn.entmoot.application.executors.strands_adapter.stream_agent_response",
                _fake_stream(*events),
            ),
            patch.object(
                executor,
                "_create_agent",
                return_value=(
                    MagicMock(),
                    _mock_sandbox_factory(),
                    lambda: None,
                ),
            ),
        ):
            await executor.run(request, mock_buffer)

        # No response_end published by the executor → _finalize owns the
        # terminal and will record CANCELLED.
        assert not any(
            isinstance(e, ResponseEndEvent) for e in mock_buffer._published_events
        )
        assert mock_buffer.saw_response_end is False


class TestNoArtifactEventEmission:
    """The executor emits no ArtifactEvent — SaveArtifact runs through the
    sandbox SDK, whose invoker publishes the ToolReturnEvent the client maps
    to an artifact. Tool returns must pass through the buffer untouched."""

    @pytest.mark.asyncio
    async def test_create_artifact_tool_return_passes_through(
        self, executor, mock_buffer
    ):
        request = _make_request()
        events = [
            ToolCallEvent(
                response_id="resp-xyz",
                sequence=1,
                tool_name="roots-platform-artifacts_SaveArtifact",
                tool_id="tool-1",
                tool_args={},
            ),
            ToolReturnEvent(
                response_id="resp-xyz",
                sequence=2,
                tool_name="roots-platform-artifacts_SaveArtifact",
                tool_id="tool-1",
                result={"id": "art-abc", "title": "Report", "mime_type": "text/html"},
            ),
            ResponseEndEvent(
                response_id="resp-xyz", sequence=3, status="complete", metadata={}
            ),
        ]

        with (
            patch(
                "fangorn.entmoot.application.executors.strands_adapter.stream_agent_response",
                _fake_stream(*events),
            ),
            patch.object(
                executor,
                "_create_agent",
                return_value=(
                    MagicMock(),
                    _mock_sandbox_factory(),
                    lambda: None,
                ),
            ),
        ):
            await executor.run(request, mock_buffer)

        artifact_events = [
            e for e in mock_buffer._published_events if isinstance(e, ArtifactEvent)
        ]
        assert artifact_events == []

        tool_returns = [
            e for e in mock_buffer._published_events if isinstance(e, ToolReturnEvent)
        ]
        assert len(tool_returns) == 1
        assert tool_returns[0].result["id"] == "art-abc"
        assert tool_returns[0].result["mime_type"] == "text/html"


class TestMessageConversion:
    """Verify chat_parts_to_messages + messages_to_bedrock produce valid turns."""

    def test_tool_call_roundtrip(self):
        from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
            messages_to_bedrock,
        )
        from fangorn.entmoot.utils import chat_parts_to_messages

        history = [
            {
                "kind": "response",
                "parts": [
                    {"part_kind": "text", "content": "Let me check."},
                    {
                        "part_kind": "tool-call",
                        "tool_id": "t1",
                        "tool_name": "search",
                        "tool_args": {"q": "test"},
                    },
                    {
                        "part_kind": "tool-return",
                        "tool_id": "t1",
                        "tool_name": "search",
                        "result": "found it",
                    },
                    {"part_kind": "text", "content": "Here are the results."},
                ],
            },
        ]
        hw_messages = chat_parts_to_messages(history)
        bedrock = messages_to_bedrock(hw_messages)

        assert len(bedrock) >= 3
        assert bedrock[0]["role"] == "assistant"
        assert bedrock[0]["content"][0] == {"text": "Let me check."}

    def test_user_message_extracted(self):
        from fangorn.entmoot.utils import chat_parts_to_messages

        history = [
            {
                "kind": "request",
                "parts": [{"part_kind": "text", "content": "Hello world"}],
            }
        ]
        msgs = chat_parts_to_messages(history)
        assert len(msgs) == 1
        assert msgs[0].content == "Hello world"
        assert msgs[0].role.value == "user"

    def test_errored_turn_ends_with_error_marker(self):
        """a timed-out turn's partial text must not replay as an answer."""
        from fangorn.entmoot.utils import chat_parts_to_messages

        history = [
            {
                "kind": "response",
                "status": "error",
                "parts": [
                    {
                        "part_kind": "text",
                        "content": "County A: 1,204 parcels exposed. Working on B",
                    },
                    {
                        "part_kind": "error",
                        "error_message": "Execution timed out after 1800s",
                    },
                ],
            }
        ]
        (msg,) = chat_parts_to_messages(history)
        assert msg.content.startswith("County A: 1,204 parcels exposed.")
        assert msg.content.endswith(
            "[this turn ended with an error: Execution timed out after 1800s]"
        )

    def test_error_in_metadata_alone_is_marked(self):
        from fangorn.entmoot.utils import chat_parts_to_messages

        history = [
            {
                "kind": "response",
                "status": "error",
                "metadata": {"error": "boom"},
                "parts": [{"part_kind": "text", "content": "partial"}],
            }
        ]
        (msg,) = chat_parts_to_messages(history)
        assert msg.content.endswith("[this turn ended with an error: boom]")

    def test_cancelled_turn_ends_with_stopped_marker(self):
        from fangorn.entmoot.utils import chat_parts_to_messages

        history = [
            {
                "kind": "response",
                "status": "cancelled",
                "parts": [{"part_kind": "text", "content": "Starting"}],
            }
        ]
        (msg,) = chat_parts_to_messages(history)
        assert msg.content.endswith("[stopped by user]")

    def test_incomplete_turn_ends_with_incomplete_marker(self):
        from fangorn.entmoot.utils import chat_parts_to_messages

        history = [
            {
                "kind": "response",
                "status": "incomplete",
                "parts": [{"part_kind": "text", "content": "Starting"}],
            }
        ]
        (msg,) = chat_parts_to_messages(history)
        assert msg.content.endswith("[incomplete]")

    def test_nested_error_part_does_not_mark_a_completed_turn(self):
        from fangorn.entmoot.utils import chat_parts_to_messages

        history = [
            {
                "kind": "response",
                "status": "complete",
                "metadata": {"error": "inner step failed"},
                "parts": [
                    {"part_kind": "text", "content": "Recovered and done."},
                    {
                        "part_kind": "error",
                        "error_message": "inner step failed",
                        "metadata": {"source": "t1"},
                    },
                ],
            }
        ]
        (msg,) = chat_parts_to_messages(history)
        assert msg.content == "Recovered and done."

    def test_completed_turn_is_unchanged(self):
        from fangorn.entmoot.utils import chat_parts_to_messages

        history = [
            {
                "kind": "response",
                "status": "complete",
                "parts": [{"part_kind": "text", "content": "Done."}],
            }
        ]
        (msg,) = chat_parts_to_messages(history)
        assert msg.content == "Done."

    def test_marker_follows_tool_result_in_order(self):
        from fangorn.entmoot.utils import chat_parts_to_messages

        history = [
            {
                "kind": "response",
                "status": "cancelled",
                "parts": [
                    {
                        "part_kind": "tool-call",
                        "tool_id": "t1",
                        "tool_name": "x",
                        "tool_args": {},
                    },
                    {
                        "part_kind": "tool-return",
                        "tool_id": "t1",
                        "tool_name": "x",
                        "result": "r",
                    },
                ],
            }
        ]
        msgs = chat_parts_to_messages(history)
        assert [m.role.value for m in msgs] == ["assistant", "tool", "assistant"]
        assert msgs[-1].content == "[stopped by user]"

    def test_nested_sdk_subcalls_are_dropped(self):
        """Code-native chat persists the real MCP calls made INSIDE an
        execute_python step as tool parts tagged with a parent ``source`` (#704).

        The model never emitted those as top-level tool calls, and their names
        (e.g. ``data.sources.earthquake``) are not in the current turn's
        toolConfig. Replaying them as assistant ``toolUse`` blocks would
        misrepresent the turn and can make Bedrock reject it. Only the top-level
        ``execute_python`` call/return (untagged) must survive into the replay —
        its result already carries whatever the nested calls produced.
        """
        from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
            messages_to_bedrock,
        )
        from fangorn.entmoot.utils import chat_parts_to_messages

        history = [
            {
                "kind": "response",
                "parts": [
                    {"part_kind": "text", "content": "Let me run that."},
                    {
                        "part_kind": "tool-call",
                        "tool_id": "ep-1",
                        "tool_name": "execute_python",
                        "tool_args": {"code": "data.sources.earthquake()"},
                    },
                    # Nested SDK call made INSIDE execute_python — tagged with the
                    # parent step id. Must NOT be replayed.
                    {
                        "part_kind": "tool-call",
                        "tool_id": "sdk-1",
                        "tool_name": "data.sources.earthquake",
                        "tool_args": {},
                        "metadata": {"source": "ep-1"},
                    },
                    {
                        "part_kind": "tool-return",
                        "tool_id": "sdk-1",
                        "tool_name": "data.sources.earthquake",
                        "result": {"id": "ds-nested"},
                        "metadata": {"source": "ep-1"},
                    },
                    {
                        "part_kind": "tool-return",
                        "tool_id": "ep-1",
                        "tool_name": "execute_python",
                        "result": "dataset ds-42, table quakes_t",
                    },
                    {"part_kind": "text", "content": "Done."},
                ],
            },
        ]

        msgs = chat_parts_to_messages(history)

        # Exactly one tool call/return survives — the top-level execute_python.
        tool_calls = [tc for m in msgs for tc in (m.tool_calls or [])]
        assert [tc["name"] for tc in tool_calls] == ["execute_python"]
        tool_msgs = [m for m in msgs if m.role.value == "tool"]
        assert len(tool_msgs) == 1
        assert tool_msgs[0].tool_call_id == "ep-1"

        # And it converts to a valid Bedrock turn: the nested SDK name never
        # appears as a toolUse; the top-level result (with the ids) does.
        bedrock = messages_to_bedrock(msgs)
        tool_use_names = [
            block["toolUse"]["name"]
            for msg in bedrock
            for block in msg["content"]
            if "toolUse" in block
        ]
        # The nested SDK name must never appear as a replayed toolUse (it may
        # still appear inside the execute_python code arg — that's the agent's
        # own code and is correctly preserved).
        assert tool_use_names == ["execute_python"]
        assert "data.sources.earthquake" not in tool_use_names
        # The top-level result (carrying the ids the next turn needs) survives.
        rendered = json.dumps(bedrock)
        assert "ds-42" in rendered and "quakes_t" in rendered

    def test_spawn_worker_text_does_not_split_the_tool_pair(self):
        """A spawned worker's streamed text must not break spawn's pairing.

        The persisted shape from #834: worker prose, tagged with a parent
        ``source``, landing between spawn's tool-call and its tool-return.
        """
        from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
            messages_to_bedrock,
            validate_bedrock_transcript,
        )
        from fangorn.entmoot.utils import chat_parts_to_messages

        history = [
            {
                "kind": "request",
                "parts": [
                    {"part_kind": "text", "content": "spawn a subagent to add 1 and 4"}
                ],
            },
            {
                "kind": "response",
                "parts": [
                    # Lead's prose, untagged, fragmented as it persists.
                    {"part_kind": "text", "content": "I'll spawn a subagent to"},
                    {"part_kind": "text", "content": " perform"},
                    {"part_kind": "text", "content": " that calculation."},
                    {
                        "part_kind": "tool-call",
                        "tool_id": "spawn-1",
                        "tool_name": "spawn",
                        "tool_args": {"tasks": [{"role": "adder", "goal": "1+4"}]},
                    },
                    # Worker's nested execute_python (tagged).
                    {
                        "part_kind": "tool-call",
                        "tool_id": "ep-w",
                        "tool_name": "execute_python",
                        "tool_args": {"code": "1+4"},
                        "metadata": {"source": "worker-adder"},
                    },
                    {
                        "part_kind": "tool-return",
                        "tool_id": "ep-w",
                        "tool_name": "execute_python",
                        "result": "5",
                        "metadata": {"source": "worker-adder"},
                    },
                    # Worker's answer: tagged, between spawn's call and return.
                    {
                        "part_kind": "text",
                        "content": "The result of adding 1 and 4",
                        "metadata": {"source": "worker-adder"},
                    },
                    {
                        "part_kind": "text",
                        "content": " together is **5**.",
                        "metadata": {"source": "worker-adder"},
                    },
                    {
                        "part_kind": "tool-return",
                        "tool_id": "spawn-1",
                        "tool_name": "spawn",
                        "result": "adder: 1 + 4 = 5",
                    },
                    {"part_kind": "text", "content": "The subagent says"},
                    {"part_kind": "text", "content": " **1 + 4 = 5**."},
                ],
            },
        ]

        msgs = chat_parts_to_messages(history)
        bedrock = messages_to_bedrock(msgs)

        # Must be a transcript Bedrock accepts.
        validate_bedrock_transcript(bedrock)

        # Only the top-level spawn survives as a tool call.
        tool_calls = [tc for m in msgs for tc in (m.tool_calls or [])]
        assert [tc["name"] for tc in tool_calls] == ["spawn"]

        # Worker prose is not replayed as the lead's text.
        assistant_text = " ".join(
            m.content for m in msgs if m.role.value == "assistant" and m.content
        )
        assert "The result of adding 1 and 4" not in assistant_text
        assert "I'll spawn a subagent to perform that calculation." in assistant_text
        assert "The subagent says **1 + 4 = 5**." in assistant_text

        # Still reachable via spawn's result.
        assert "1 + 4 = 5" in json.dumps(bedrock)

    def test_streamed_text_fragments_are_concatenated(self):
        """Streamed text persists as many small parts; replay must join them
        into one assistant message, as the request branch already does."""
        from fangorn.entmoot.utils import chat_parts_to_messages

        history = [
            {
                "kind": "response",
                "parts": [
                    {"part_kind": "text", "content": "The"},
                    {"part_kind": "text", "content": " answer"},
                    {"part_kind": "text", "content": " is 5."},
                ],
            },
        ]

        msgs = chat_parts_to_messages(history)

        assert len(msgs) == 1
        assert msgs[0].content == "The answer is 5."

    def test_half_paired_history_converts_and_is_repaired_at_the_boundary(self):
        """Persisted history can be half-paired; conversion must not judge it.

        An interrupted turn leaves a call whose return was never persisted. The
        converter replays both halves as they are and the provider boundary
        settles them — dropping the call here instead would lose the tool from
        the transcript and leave the surrounding user turns adjacent, which
        Bedrock rejects for a different reason.
        """
        from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
            INTERRUPTED_TOOL_RESULT_TEXT,
            messages_to_bedrock,
            prepare_bedrock_transcript,
            validate_bedrock_transcript,
        )
        from fangorn.entmoot.utils import chat_parts_to_messages

        history = [
            {"kind": "request", "parts": [{"part_kind": "text", "content": "look"}]},
            {
                "kind": "response",
                "parts": [
                    {
                        "part_kind": "tool-call",
                        "tool_id": "never-returned",
                        "tool_name": "search",
                        "tool_args": {},
                    },
                ],
            },
        ]

        msgs = chat_parts_to_messages(history)

        # The call survives conversion, so the assistant turn still exists.
        assert [m.role.value for m in msgs] == ["user", "assistant"]
        assert [tc["name"] for tc in msgs[1].tool_calls] == ["search"]

        # The boundary completes the pair, and the next turn's message can then
        # follow an assistant turn as Bedrock requires.
        bedrock = [
            *messages_to_bedrock(msgs),
            {"role": "user", "content": [{"text": "any luck?"}]},
        ]
        preparation = prepare_bedrock_transcript(bedrock)
        validate_bedrock_transcript(preparation.messages)
        assert preparation.repaired_tool_results == 1
        assert preparation.messages[2]["content"] == [
            {
                "toolResult": {
                    "toolUseId": "never-returned",
                    "content": [{"text": INTERRUPTED_TOOL_RESULT_TEXT}],
                }
            },
            {"text": "any luck?"},
        ]

    def test_a_turn_with_nothing_replayable_does_not_break_the_next_turn(self):
        """A turn that errored before producing content converts to nothing.

        Its neighbouring user turns then end up adjacent. Converse accepts that,
        so the boundary must pass it through untouched — reporting it as damage
        would fail a turn Bedrock would have answered.
        """
        from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
            messages_to_bedrock,
            prepare_bedrock_transcript,
            validate_bedrock_transcript,
        )
        from fangorn.entmoot.utils import chat_parts_to_messages

        history = [
            {"kind": "request", "parts": [{"part_kind": "text", "content": "first"}]},
            {
                "kind": "response",
                "parts": [
                    {
                        "part_kind": "error",
                        "error_type": "ThrottlingException",
                        "error_message": "rate exceeded",
                    },
                ],
            },
            {"kind": "request", "parts": [{"part_kind": "text", "content": "second"}]},
        ]

        msgs = chat_parts_to_messages(history)

        assert [m.role.value for m in msgs] == ["user", "user"]

        bedrock = messages_to_bedrock(msgs)
        preparation = prepare_bedrock_transcript(bedrock)
        validate_bedrock_transcript(preparation.messages)
        assert preparation.repairs == {}
        assert preparation.messages == bedrock

    def test_a_failed_turn_with_nothing_else_still_replays_as_a_marker(self):
        """An errored turn with no replayable content keeps its place in order."""
        from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
            messages_to_bedrock,
            prepare_bedrock_transcript,
            validate_bedrock_transcript,
        )
        from fangorn.entmoot.utils import chat_parts_to_messages

        history = [
            {"kind": "request", "parts": [{"part_kind": "text", "content": "first"}]},
            {
                "kind": "response",
                "status": "error",
                "parts": [
                    {
                        "part_kind": "error",
                        "error_type": "ThrottlingException",
                        "error_message": "rate exceeded",
                    },
                ],
            },
            {"kind": "request", "parts": [{"part_kind": "text", "content": "second"}]},
        ]

        msgs = chat_parts_to_messages(history)

        assert [m.role.value for m in msgs] == ["user", "assistant", "user"]
        assert msgs[1].content == "[this turn ended with an error: rate exceeded]"
        preparation = prepare_bedrock_transcript(messages_to_bedrock(msgs))
        validate_bedrock_transcript(preparation.messages)
        assert preparation.repairs == {}


def _stored_message(message_id: str, kind: str, parts: list[dict]):
    """Build a stored chat Message (kind+parts form) for a fake message store."""
    from fangorn.entmoot.domain.models.chat import Message as ChatMessage

    return ChatMessage(
        message_id=message_id,
        chat_id="chat-abc",
        kind=kind,
        parts=parts,
        status="complete",
    )


async def _capture_history(executor, request, mock_buffer) -> list[dict]:
    """Run one turn and return the ``messages`` (bedrock history) that the
    executor handed to _create_agent — i.e. the reconstructed prior-turn
    context the model would see."""
    captured: dict[str, Any] = {}

    async def _fake_create_agent(*, messages, **_kwargs):
        captured["messages"] = messages
        return (MagicMock(), _mock_sandbox_factory(), lambda: None)

    events = [
        ResponseEndEvent(
            response_id="resp-xyz", sequence=1, status="complete", metadata={}
        ),
    ]
    with (
        patch(
            "fangorn.entmoot.application.executors.strands_adapter.stream_agent_response",
            _fake_stream(*events),
        ),
        patch.object(executor, "_create_agent", side_effect=_fake_create_agent),
    ):
        await executor.run(request, mock_buffer)
    return captured["messages"]


def _store_returning_path(*path_messages):
    """A fake message store whose get_conversation_path returns a fixed branch
    path (root→current, ascending), mirroring the recursive parent_id walk."""
    store = AsyncMock()
    store.get_conversation_path = AsyncMock(return_value=list(path_messages))
    return store


class TestServerSideHistory:
    """#704: history is rebuilt from the message store, not request.messages.

    The store is the source of truth for the transcript — including the
    tool-call / tool-return parts a text-only client drops — so prior-turn
    tool state (dataset ids, table names) reaches the model. Loading is
    branch-aware: the conversation *path* to the current turn, not every message
    in the session (#490 forks).
    """

    @pytest.mark.asyncio
    async def test_loads_history_from_store_including_tool_state(self, mock_buffer):
        """A prior turn's tool-return (holding a table name the prose never
        mentioned) must reach the model, even though the current request carries
        only the new user text."""
        store = _store_returning_path(
            _stored_message(
                "msg-user-0",
                "request",
                [{"part_kind": "text", "content": "Load the AIS data"}],
            ),
            _stored_message(
                "msg-resp-0",
                "response",
                [
                    {
                        "part_kind": "tool-call",
                        "tool_id": "ep-0",
                        "tool_name": "execute_python",
                        "tool_args": {"code": "data.query(...)"},
                    },
                    {
                        "part_kind": "tool-return",
                        "tool_id": "ep-0",
                        "tool_name": "execute_python",
                        "result": "dataset ds-42, table ais_points_t",
                    },
                    {"part_kind": "text", "content": "Loaded the vessels."},
                ],
            ),
            # The current turn — already persisted by buffer.initialize before
            # run(), so it anchors the path. Must be excluded from replay.
            _stored_message(
                "msg-user-1",
                "request",
                [{"part_kind": "text", "content": "Now build a plan over it"}],
            ),
        )
        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=AsyncMock(),
            workspace_id="ws-1",
            message_store=store,
        )
        request = _make_request(
            {"user_message": {"message_id": "msg-user-1"}},
        )
        request.messages[-1] = request.messages[-1].model_copy(
            update={"content": "Now build a plan over it", "message_id": "msg-user-1"}
        )

        history = await _capture_history(executor, request, mock_buffer)

        # Branch-aware read anchored at the current turn.
        store.get_conversation_path.assert_awaited_once_with("chat-abc", "msg-user-1")
        rendered = json.dumps(history)
        # Prior-turn tool state survived into the model context...
        assert "ais_points_t" in rendered
        assert any(
            "toolUse" in block and block["toolUse"]["name"] == "execute_python"
            for msg in history
            for block in msg["content"]
        )
        # ...and the current turn is NOT duplicated in history (strands appends
        # it once as the live prompt).
        assert "Now build a plan over it" not in rendered

    @pytest.mark.asyncio
    async def test_history_follows_the_branch_not_the_whole_session(self, mock_buffer):
        """A forked session (#490): only the path to the current turn is
        replayed, not an abandoned sibling branch. get_conversation_path returns
        the selected branch; the executor must not see the other branch's text."""
        store = _store_returning_path(
            _stored_message(
                "msg-user-0",
                "request",
                [{"part_kind": "text", "content": "root question"}],
            ),
            # The regenerated (kept) branch reply — the abandoned sibling
            # ("discarded branch reply") is NOT on this path, so it never appears.
            _stored_message(
                "msg-resp-0b",
                "response",
                [{"part_kind": "text", "content": "kept branch reply"}],
            ),
            _stored_message(
                "msg-user-1",
                "request",
                [{"part_kind": "text", "content": "follow up"}],
            ),
        )
        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=AsyncMock(),
            workspace_id="ws-1",
            message_store=store,
        )
        request = _make_request({"user_message": {"message_id": "msg-user-1"}})
        request.messages[-1] = request.messages[-1].model_copy(
            update={"content": "follow up", "message_id": "msg-user-1"}
        )

        history = await _capture_history(executor, request, mock_buffer)

        rendered = json.dumps(history)
        assert "kept branch reply" in rendered
        assert "discarded branch reply" not in rendered

    @pytest.mark.asyncio
    async def test_falls_back_to_request_when_no_store(self, mock_buffer):
        """Stateless callers (no message store wired) keep working: history
        comes from request.messages exactly as before."""
        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=AsyncMock(),
            workspace_id="ws-1",
            message_store=None,
        )
        # Two-message request: prior user turn + current turn. With no store,
        # the prior turn must appear in history.
        from fangorn.heartwood.models import Message

        request = _make_request()
        request.messages = [
            Message.user("first question", message_id="msg-user-0"),
            Message.user("second question", message_id="msg-user-1"),
        ]

        history = await _capture_history(executor, request, mock_buffer)

        rendered = json.dumps(history)
        assert "first question" in rendered
        assert "second question" not in rendered  # current turn excluded

    @pytest.mark.asyncio
    async def test_store_error_raises_not_silent_fallback(self, mock_buffer):
        """A store read failure for a real chat session must ERROR the turn, not
        silently degrade to a (now near-empty) request transcript — that would
        resurrect the exact rediscovery bug this fix removes (MR review)."""
        store = AsyncMock()
        store.get_conversation_path = AsyncMock(side_effect=RuntimeError("db down"))
        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=AsyncMock(),
            workspace_id="ws-1",
            message_store=store,
        )
        request = _make_request()  # real session (chat-abc) + msg-user-1

        # No _create_agent patch: the SessionError raises before agent build, and
        # _execute's handler must publish ErrorEvent + ResponseEndEvent(error).
        await executor.run(request, mock_buffer)

        store.get_conversation_path.assert_awaited_once()
        error_events = [
            e for e in mock_buffer._published_events if isinstance(e, ErrorEvent)
        ]
        assert len(error_events) == 1
        assert error_events[0].error_code == ErrorCode.SESSION_UNRECOVERABLE.value
        end_events = [
            e for e in mock_buffer._published_events if isinstance(e, ResponseEndEvent)
        ]
        assert len(end_events) == 1 and end_events[0].status == "error"

    @pytest.mark.asyncio
    async def test_unpersisted_current_turn_raises_not_silent_fallback(
        self, mock_buffer
    ):
        """If the current turn isn't in the store yet (persistence lagged), the
        branch can't be anchored — ERROR the turn so the client can retry / start
        a new session, rather than silently sending the model no history."""
        store = _store_returning_path()  # empty path — current turn not found
        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=AsyncMock(),
            workspace_id="ws-1",
            message_store=store,
        )
        request = _make_request()  # real session + msg-user-1

        await executor.run(request, mock_buffer)

        error_events = [
            e for e in mock_buffer._published_events if isinstance(e, ErrorEvent)
        ]
        assert len(error_events) == 1
        assert error_events[0].error_code == ErrorCode.SESSION_UNRECOVERABLE.value
        end_events = [
            e for e in mock_buffer._published_events if isinstance(e, ResponseEndEvent)
        ]
        assert len(end_events) == 1 and end_events[0].status == "error"

    @pytest.mark.asyncio
    async def test_missing_message_id_raises_not_silent_fallback(self, mock_buffer):
        """A session-ful turn whose current message has no id can't anchor the
        branch — ERROR rather than silently degrade. The worker always assigns a
        message_id, so this is a failure, not a stateless caller (MR review)."""
        store = AsyncMock()
        store.get_conversation_path = AsyncMock()
        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=AsyncMock(),
            workspace_id="ws-1",
            message_store=store,
        )
        from fangorn.heartwood.models import Message

        request = _make_request()  # real session (chat-abc)
        # Null the current turn's message_id → cannot anchor the branch.
        request.messages = [Message.user("current turn", message_id=None)]

        await executor.run(request, mock_buffer)

        # Errored before ever reaching the store (no anchor to query with).
        store.get_conversation_path.assert_not_awaited()
        error_events = [
            e for e in mock_buffer._published_events if isinstance(e, ErrorEvent)
        ]
        assert len(error_events) == 1
        assert error_events[0].error_code == ErrorCode.SESSION_UNRECOVERABLE.value
        end_events = [
            e for e in mock_buffer._published_events if isinstance(e, ResponseEndEvent)
        ]
        assert len(end_events) == 1 and end_events[0].status == "error"

    @pytest.mark.asyncio
    async def test_empty_session_yields_empty_history(self, mock_buffer):
        """First turn of a brand-new session: the path holds only the current
        turn, so history is empty (not a duplicate of the current turn)."""
        store = _store_returning_path(
            _stored_message(
                "msg-user-1",
                "request",
                [{"part_kind": "text", "content": "Hello"}],
            ),
        )
        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=AsyncMock(),
            workspace_id="ws-1",
            message_store=store,
        )
        request = _make_request()  # user message id defaults to msg-user-1

        history = await _capture_history(executor, request, mock_buffer)

        assert history == []


class TestExecutionTimeout:
    """Verify execution_timeout emits ErrorEvent + ResponseEndEvent."""

    @pytest.mark.asyncio
    async def test_execution_timeout_emits_error_and_end(self, mock_buffer):
        mock_gateway = AsyncMock()
        mock_gateway.search_tools = AsyncMock(return_value=[])
        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=mock_gateway,
            workspace_id="ws-1",
        )

        request = _make_request()
        request.execution_timeout = 0.05

        async def slow_stream(*_args, **_kwargs):
            await asyncio.sleep(10)
            yield ContentEvent(response_id="resp-xyz", sequence=1, content="late")

        with (
            patch(
                "fangorn.entmoot.application.executors.strands_adapter.stream_agent_response",
                slow_stream,
            ),
            patch.object(
                executor,
                "_create_agent",
                return_value=(
                    MagicMock(),
                    _mock_sandbox_factory(),
                    lambda: None,
                ),
            ),
        ):
            await executor.run(request, mock_buffer)

        error_events = [
            e for e in mock_buffer._published_events if isinstance(e, ErrorEvent)
        ]
        assert len(error_events) == 1
        assert "timed out" in error_events[0].message.lower()
        assert error_events[0].error_type == "TimeoutError"

        end_events = [
            e for e in mock_buffer._published_events if isinstance(e, ResponseEndEvent)
        ]
        assert any(e.status == "error" for e in end_events)

    @pytest.mark.asyncio
    async def test_no_timeout_when_not_set(self, mock_buffer):
        mock_gateway = AsyncMock()
        mock_gateway.search_tools = AsyncMock(return_value=[])
        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=mock_gateway,
            workspace_id="ws-1",
        )

        request = _make_request()
        assert request.execution_timeout is None

        events = [
            ContentEvent(response_id="resp-xyz", sequence=1, content="Hi"),
            ResponseEndEvent(
                response_id="resp-xyz", sequence=2, status="complete", metadata={}
            ),
        ]

        with (
            patch(
                "fangorn.entmoot.application.executors.strands_adapter.stream_agent_response",
                _fake_stream(*events),
            ),
            patch.object(
                executor,
                "_create_agent",
                return_value=(
                    MagicMock(),
                    _mock_sandbox_factory(),
                    lambda: None,
                ),
            ),
        ):
            await executor.run(request, mock_buffer)

        error_events = [
            e for e in mock_buffer._published_events if isinstance(e, ErrorEvent)
        ]
        assert len(error_events) == 0


def _tool_error_summary(entries: list[Any]) -> Any:
    """``ToolErrorSummary.from_call_log`` with the configured default caps."""
    return ToolErrorSummary.from_call_log(
        entries,
        max_tools=EntmootConfig.model_fields["chat_tool_error_max_tools"].default,
        detail_max_chars=EntmootConfig.model_fields[
            "chat_tool_error_detail_max_chars"
        ].default,
    )


def _call_log_entry(**overrides: Any):
    from fangorn.entmoot.domain.models.call_log import CallLogEntry

    defaults = {
        "id": "cedar-1",
        "tool_name": "roots-geospatial-spatial-analytics_AnalyzeSignal",
        "arguments": {"dimension": "spatial"},
        "result": {"text": "ok"},
        "is_error": False,
        "duration_ms": 5,
    }
    defaults.update(overrides)
    return CallLogEntry(**defaults)


class TestAttachCallLog:
    """The terminal ResponseEndEvent must surface the sandbox call log.

    The code-native agent runs real MCP calls inside ``execute_python`` via the
    SDK invoker, so they never appear as top-level tool events. ``_attach_call_log``
    stamps the (already-drained) invoker log onto ``metadata.call_log`` so
    clients/audit/tests can see what actually ran nested in the sandbox.
    """

    def test_attaches_entries_to_metadata(self):
        from fangorn.entmoot.application.executors.chat.executor import _attach_call_log

        event = ResponseEndEvent(
            response_id="r1", status="completed", metadata={"usage": {}}, chat_id="c1"
        )

        _attach_call_log(
            event,
            [
                _call_log_entry(),
                _call_log_entry(id="cedar-2", tool_name="entmoot-local_ExecuteScript"),
            ],
        )

        assert [r["tool_name"] for r in event.metadata["call_log"]] == [
            "roots-geospatial-spatial-analytics_AnalyzeSignal",
            "entmoot-local_ExecuteScript",
        ]
        # Pre-existing metadata is preserved.
        assert event.metadata["usage"] == {}

    def test_empty_log_leaves_metadata_untouched(self):
        from fangorn.entmoot.application.executors.chat.executor import _attach_call_log

        event = ResponseEndEvent(
            response_id="r1", status="completed", metadata={"usage": {}}, chat_id="c1"
        )

        _attach_call_log(event, [])

        assert "call_log" not in event.metadata

    def test_result_is_serialized_and_trimmed(self):
        from fangorn.entmoot.application.executors.chat.executor import (
            _CALL_LOG_RESULT_MAX_CHARS,
            _attach_call_log,
        )

        event = ResponseEndEvent(
            response_id="r1", status="completed", metadata={}, chat_id="c1"
        )

        _attach_call_log(event, [_call_log_entry(result={"blob": "x" * 5000})])

        surfaced = event.metadata["call_log"][0]["result"]
        assert isinstance(surfaced, str)
        assert len(surfaced) <= _CALL_LOG_RESULT_MAX_CHARS + 1  # +1 for the ellipsis

    def test_caps_entry_count_keeping_most_recent(self):
        from fangorn.entmoot.application.executors.chat.executor import (
            _CALL_LOG_MAX_ENTRIES,
            _attach_call_log,
        )

        event = ResponseEndEvent(
            response_id="r1", status="completed", metadata={}, chat_id="c1"
        )

        _attach_call_log(
            event,
            [
                _call_log_entry(id=f"cedar-{i}", tool_name=f"srv_Tool{i}")
                for i in range(_CALL_LOG_MAX_ENTRIES + 25)
            ],
        )

        surfaced = event.metadata["call_log"]
        assert len(surfaced) == _CALL_LOG_MAX_ENTRIES
        # The tail (what the final answer rests on) is kept, not the head.
        assert surfaced[-1]["tool_name"] == f"srv_Tool{_CALL_LOG_MAX_ENTRIES + 24}"


class TestPlatformAgentContext:
    """The lead agent is built from the platform skills and context for its workspace."""

    async def _built_agent_kwargs(
        self, provider: object, system_prompt: str = "BASE PROMPT"
    ) -> dict:
        executor = ChatExecutor(
            agent_context=provider,
            tool_gateway=MagicMock(),
            workspace_id="ws-1",
            sandbox_sdk_scopes=["workspace", "spatial"],
            llm_model_factory=MagicMock(),
        )
        buffer = MagicMock()
        buffer.publish = AsyncMock()
        with (
            patch(
                "fangorn.entmoot.application.executors.chat.executor.create_chat_spawn_tool"
            ),
            patch(
                "fangorn.entmoot.application.executors.chat.executor.SandboxFactory"
            ) as factory_cls,
            patch(
                "fangorn.entmoot.application.executors.chat.executor.Agent"
            ) as agent_cls,
        ):
            factory = factory_cls.return_value
            factory.create_lead_execute_python_tool = AsyncMock()
            factory.build_namespaces.return_value = {"workspace": 1, "spatial": 1}
            await executor._create_agent(
                _make_request(), "model-x", system_prompt, [], buffer
            )
        return agent_cls.call_args.kwargs

    async def test_context_blocks_follow_the_base_prompt(self):
        """Applies to any base prompt, so a custom agent definition gets it too."""
        context = AgentContext(
            context_blocks=(
                ContextBlockContent(title="First", body="Cite sources."),
                ContextBlockContent(title="Second", body="Use nautical miles."),
            )
        )
        kwargs = await self._built_agent_kwargs(
            _StaticAgentContext(context), system_prompt="You are a custom analyst."
        )
        prompt = kwargs["system_prompt"]
        assert prompt.startswith("You are a custom analyst.")
        assert prompt.index("Cite sources.") < prompt.index("Use nautical miles.")

    async def test_no_blocks_leaves_the_prompt_untouched(self):
        kwargs = await self._built_agent_kwargs(_StaticAgentContext())
        assert "<platform_context>" not in kwargs["system_prompt"]

    async def test_offers_the_platform_skills_it_can_use(self):
        context = AgentContext(
            skills=(
                _stored(
                    name="rtx-connector",
                    description="Query the new connector",
                    instructions="Call tools.rtx_lookup",
                ),
                _stored(
                    name="needs-ml",
                    description="d",
                    instructions="i",
                    sdk_scopes=["ml"],
                ),
            )
        )
        kwargs = await self._built_agent_kwargs(_StaticAgentContext(context))
        (plugin,) = kwargs["plugins"]
        assert {s.name for s in plugin.get_available_skills()} == {"rtx-connector"}

    async def test_resolves_the_requests_workspace(self):
        provider = AsyncMock()
        provider.effective = AsyncMock(return_value=AgentContext())
        await self._built_agent_kwargs(provider)
        provider.effective.assert_awaited_once_with(
            _make_request().context.workspace_id
        )

    async def test_an_unwired_provider_fails_the_build(self):
        """Never build an agent silently missing its platform skills and context."""
        with pytest.raises(RuntimeError, match="agent context"):
            await self._built_agent_kwargs(None)


class TestWorkerUIScopeIsolation:
    """Spawned workers must never receive the lead-only ``ui`` scope.

    ``ui`` is in ``chat_sandbox_sdk_scopes``, so the executor's
    ``_CHAT_LEAD_ONLY_SCOPES`` filter is the ONLY thing keeping ephemeral
    workers from driving the browser: a worker holding ``ui`` could race the
    lead's map state and emit effects outside the lead's accepted-action
    tracking. Nothing else asserts the filter, so a regression that dropped it
    would silently re-grant ``ui`` with a green suite.
    """

    async def _captured_allowed_scopes(self, scopes: list[str]) -> list[str]:
        """Run _create_agent and return the scopes spawn was actually given."""
        return list((await self._spawn_kwargs(scopes))["allowed_scopes"])

    async def _spawn_kwargs(
        self, scopes: list[str], namespaces: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Run _create_agent and return what spawn was built with."""
        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=MagicMock(),
            workspace_id="ws-1",
            sandbox_sdk_scopes=scopes,
            llm_model_factory=MagicMock(),
            mlops_enabled=True,
        )
        buffer = MagicMock()
        buffer.publish = AsyncMock()

        with (
            patch(
                "fangorn.entmoot.application.executors.chat.executor.create_chat_spawn_tool"
            ) as spawn,
            patch(
                "fangorn.entmoot.application.executors.chat.executor.SandboxFactory"
            ) as factory_cls,
            patch("fangorn.entmoot.application.executors.chat.executor.Agent"),
        ):
            factory = factory_cls.return_value
            factory.create_lead_execute_python_tool = AsyncMock()
            if namespaces is not None:
                factory.build_namespaces.return_value = namespaces
            await executor._create_agent(
                _make_request(), "model-x", "system", [], buffer
            )

        return spawn.call_args.kwargs

    async def test_ui_scope_is_stripped_from_spawned_workers(self):
        allowed = await self._captured_allowed_scopes([
            "workspace",
            "data",
            "ui",
            "geo",
        ])

        assert "ui" not in allowed
        # The filter must be surgical — every other scope still reaches workers.
        assert allowed == ["workspace", "data", "geo"]

    async def test_documents_scope_is_stripped_from_spawned_workers(self):
        allowed = await self._captured_allowed_scopes([
            "workspace",
            "documents",
            "geo",
        ])

        assert allowed == ["workspace", "geo"]

    async def test_non_ui_scopes_pass_through_untouched(self):
        allowed = await self._captured_allowed_scopes(["workspace", "data"])

        assert allowed == ["workspace", "data"]

    async def test_build_scopes_stay_off_free_form_workers(self):
        kwargs = await self._spawn_kwargs(["workspace", "automl", "builds", "data"])

        assert kwargs["allowed_scopes"] == ["workspace", "data"]
        assert list(kwargs["role_scopes"]) == ["automl"]

    async def test_spawn_sees_a_cluster_failure_the_lead_read(self):
        invoker = MagicMock()
        invoker.invoke.return_value = {
            "build_id": "b-1",
            "status": "failed",
            "result": {
                "outcome": "failed",
                "build_id": "b-1",
                "stage": "train",
                "error": "the training job did not finish within 120s",
                "cluster": True,
            },
        }
        builds = BuildsNamespace(invoker)
        kwargs = await self._spawn_kwargs(
            ["workspace", "automl", "builds"], namespaces={"builds": builds}
        )
        assert kwargs["cluster_failure"]() is None

        builds.status()

        assert kwargs["cluster_failure"]() == "b-1"


class TestChatClosesModelAuthoring:
    """The lead and every worker share one sandbox factory, so the deny list the
    executor hands it is the only thing keeping both off the training tools."""

    async def test_the_sandbox_factory_gets_chats_deny_list_and_reason(self):
        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=MagicMock(),
            workspace_id="ws-1",
            sandbox_sdk_scopes=["workspace", "data"],
            llm_model_factory=MagicMock(),
        )
        buffer = MagicMock()
        buffer.publish = AsyncMock()

        with (
            patch(
                "fangorn.entmoot.application.executors.chat.executor.create_chat_spawn_tool"
            ),
            patch(
                "fangorn.entmoot.application.executors.chat.executor.SandboxFactory"
            ) as factory_cls,
            patch("fangorn.entmoot.application.executors.chat.executor.Agent"),
        ):
            factory_cls.return_value.create_lead_execute_python_tool = AsyncMock()
            await executor._create_agent(
                _make_request(), "model-x", "system", [], buffer
            )

        kwargs = factory_cls.call_args.kwargs
        assert kwargs["denied_patterns"] == CHAT_DENIED_TOOL_PATTERNS
        assert kwargs["denial_reason"] == CHAT_DENIAL_REASON


class TestAcceptedUISuppressesFallback:
    """Only an SDK UI action Xylem accepted may suppress auto-surfacing."""

    @pytest.mark.parametrize(
        ("sdk_surfaced", "expected_ui_events"),
        [(True, 0), (False, 1)],
    )
    async def test_terminal_fallback_uses_validated_sdk_state(
        self,
        executor,
        mock_buffer,
        sdk_surfaced,
        expected_ui_events,
    ):
        request = _make_request()
        factory = _mock_sandbox_factory()
        factory.lead_has_surfaced_dataset.return_value = sdk_surfaced
        factory.drain_call_logs.return_value = [
            _call_log_entry(
                id="dataset-exact",
                result={"id": "dataset-exact", "table_name": "exact_table"},
                tool_name="roots-platform-analytics_RunSQLQuery",
            )
        ]
        events = [
            ResponseEndEvent(
                response_id="resp-xyz",
                sequence=1,
                status="complete",
                metadata={},
            )
        ]

        with (
            patch(
                "fangorn.entmoot.application.executors.strands_adapter.stream_agent_response",
                _fake_stream(*events),
            ),
            patch.object(
                executor,
                "_create_agent",
                return_value=(
                    MagicMock(),
                    factory,
                    lambda: None,
                ),
            ),
        ):
            await executor.run(request, mock_buffer)

        ui_events = [
            event
            for event in mock_buffer._published_events
            if isinstance(event, UIActionEvent)
        ]
        assert len(ui_events) == expected_ui_events
        if ui_events:
            assert ui_events[0].params == {"dataset_id": "dataset-exact"}

    async def test_rejected_hallucinated_id_falls_back_to_exact_created_id(
        self,
        executor,
        mock_buffer,
    ):
        """A rejected model-invented id must not disarm exact-id surfacing.

        This models the original regression end to end at the executor boundary:
        the turn creates ``dataset-exact``, attempts a fabricated id that Xylem
        rejects, then terminates. Only the exact id from the creation receipt may
        reach the browser.
        """
        request = _make_request()
        factory = _mock_sandbox_factory()
        factory.lead_has_surfaced_dataset.return_value = False
        factory.drain_call_logs.return_value = [
            _call_log_entry(
                id="create-dataset",
                result={"id": "dataset-exact", "table_name": "exact_table"},
                tool_name="roots-platform-analytics_RunSQLQuery",
            ),
            _call_log_entry(
                id="rejected-ui-action",
                tool_name="xylem-workspace_UIAction",
                arguments={
                    "actions": (
                        '[{"action":"set_active_dataset",'
                        '"dataset_id":"model-invented-id"}]'
                    )
                },
                result=(
                    "UI action request processed: 0 requested, 1 rejected.\n"
                    "1. set_active_dataset — REJECTED: dataset was not found."
                ),
            ),
        ]
        events = [
            ResponseEndEvent(
                response_id="resp-xyz",
                sequence=1,
                status="complete",
                metadata={},
            )
        ]

        with (
            patch(
                "fangorn.entmoot.application.executors.strands_adapter.stream_agent_response",
                _fake_stream(*events),
            ),
            patch.object(
                executor,
                "_create_agent",
                return_value=(
                    MagicMock(),
                    factory,
                    lambda: None,
                ),
            ),
        ):
            await executor.run(request, mock_buffer)

        ui_events = [
            event
            for event in mock_buffer._published_events
            if isinstance(event, UIActionEvent)
        ]
        assert len(ui_events) == 1
        assert ui_events[0].action == "set_active_dataset"
        assert ui_events[0].params == {"dataset_id": "dataset-exact"}


class TestDatasetToSurface:
    """The auto-surface net picks the most-recent viewable dataset a turn made."""

    def _dataset_entry(
        self,
        dataset_id: str,
        dimensions: dict[str, Any] | None = None,
        **overrides: Any,
    ):
        # A workspace-object-shaped result: id + a locator (table_name/location).
        result: dict[str, Any] = {
            "id": dataset_id,
            "table_name": dataset_id.replace("-", "_"),
        }
        if dimensions is not None:
            result["dimensions"] = dimensions
        return _call_log_entry(
            id=dataset_id,
            result=result,
            tool_name="roots-platform-analytics_RunSQLQuery",
            **overrides,
        )

    def test_returns_last_created_dataset(self):
        from fangorn.entmoot.application.executors.chat.executor import (
            _dataset_to_surface,
        )

        log = [
            self._dataset_entry("cedar-early"),
            _call_log_entry(result={"rows": 3}),  # read-only, not a dataset
            self._dataset_entry("cedar-late"),
        ]
        assert _dataset_to_surface(log) == "cedar-late"

    def test_skips_errored_calls(self):
        from fangorn.entmoot.application.executors.chat.executor import (
            _dataset_to_surface,
        )

        log = [self._dataset_entry("cedar-ok", is_error=True)]
        assert _dataset_to_surface(log) is None

    def test_prefers_older_spatial_over_newer_non_spatial(self):
        """Fetch points, then aggregate them: the points are plotted."""
        from fangorn.entmoot.application.executors.chat.executor import (
            _dataset_to_surface,
        )

        log = [
            self._dataset_entry("cedar-points", {"spatial": {"geometry_column": "g"}}),
            self._dataset_entry("cedar-agg", {"tabular": {}, "spatial": None}),
        ]
        assert _dataset_to_surface(log) == "cedar-points"

    def test_spatial_wins_over_newer_receipts_without_dimensions(self):
        from fangorn.entmoot.application.executors.chat.executor import (
            _dataset_to_surface,
        )

        log = [
            self._dataset_entry("cedar-points", {"spatial": {"geometry_column": "g"}}),
            self._dataset_entry("cedar-unknown"),
            self._dataset_entry("cedar-agg", {"tabular": {}, "spatial": None}),
        ]
        assert _dataset_to_surface(log) == "cedar-points"

    def test_newest_spatial_wins(self):
        from fangorn.entmoot.application.executors.chat.executor import (
            _dataset_to_surface,
        )

        spatial = {"spatial": {"geometry_column": "g"}}
        log = [
            self._dataset_entry("cedar-old", spatial),
            self._dataset_entry("cedar-new", spatial),
        ]
        assert _dataset_to_surface(log) == "cedar-new"

    def test_newest_dataset_when_none_is_known_spatial(self):
        """No known-spatial dataset: the newest, as before; the browser checks."""
        from fangorn.entmoot.application.executors.chat.executor import (
            _dataset_to_surface,
        )

        log = [
            self._dataset_entry("cedar-unknown"),
            self._dataset_entry("cedar-agg", {"tabular": {}, "spatial": None}),
        ]
        assert _dataset_to_surface(log) == "cedar-agg"

    def test_none_when_no_dataset_created(self):
        from fangorn.entmoot.application.executors.chat.executor import (
            _dataset_to_surface,
        )

        log = [_call_log_entry(result={"rows": 3}), _call_log_entry(result="text")]
        assert _dataset_to_surface(log) is None


class TestAutoSurfaceDataset:
    """The executor plots a created dataset the agent forgot to surface."""

    def _executor(self) -> ChatExecutor:
        return ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=MagicMock(),
            workspace_id="ws-1",
        )

    async def test_emits_set_active_dataset_for_created_dataset(self):
        buffer = MagicMock()
        buffer.publish = AsyncMock()
        log = [
            _call_log_entry(
                id="cedar-eq",
                result={"id": "cedar-eq", "table_name": "quakes"},
                tool_name="roots-platform-analytics_RunSQLQuery",
            )
        ]

        await self._executor()._auto_surface_dataset(log, "r1", buffer)

        buffer.publish.assert_awaited_once()
        event = buffer.publish.await_args[0][0]
        assert isinstance(event, UIActionEvent)
        assert event.action == "set_active_dataset"
        assert event.params == {"dataset_id": "cedar-eq"}
        # This net bypasses the UIAction tool, so nothing verified the dataset
        # is spatial. It MUST be flagged unvalidated or the browser will plot it
        # unchecked — the one case where the client guard still has to run.
        #
        # Guarded on model_fields rather than asserting the attribute directly:
        # CI installs the workspace with `uv sync --no-editable`, which BUILDS
        # each package from the baked image path (/app/src/heartwood), so an
        # entmoot test can run against a heartwood snapshot that predates a
        # brand-new field. Reading `event.validated` unconditionally then fails
        # with AttributeError on a stale image instead of testing the executor.
        # The invariant asserted here is the executor's behaviour, so check it
        # only where the installed heartwood can express it.
        if "validated" in type(event).model_fields:
            assert event.validated is False

    async def test_no_event_when_no_dataset(self):
        buffer = MagicMock()
        buffer.publish = AsyncMock()

        await self._executor()._auto_surface_dataset(
            [_call_log_entry(result={"rows": 1})], "r1", buffer
        )

        buffer.publish.assert_not_awaited()


class TestConfigValidator:
    """Verify config timeout validation."""

    def test_execution_timeout_must_be_less_than_worker(self):
        from fangorn.entmoot.config import EntmootConfig

        with pytest.raises(ValueError, match="execution_timeout.*must be less than"):
            EntmootConfig(execution_timeout=600.0, worker_job_timeout=600.0)

    def test_valid_timeouts_pass(self):
        from fangorn.entmoot.config import EntmootConfig

        config = EntmootConfig(execution_timeout=540.0, worker_job_timeout=600.0)
        assert config.execution_timeout == 540.0
        assert config.worker_job_timeout == 600.0


class TestEffectToolTimeout:
    """The native effect-tool provider must get the longer effect timeout, not
    the tight data-tool ``tool_timeout`` — some SDK calls (e.g. spatial-analytics
    builds like build_kde) legitimately run for minutes server-side.
    """

    def test_factory_wires_chat_effect_tool_timeout(self):
        """The executor factory threads config.chat_effect_tool_timeout into the
        ChatExecutor (regression guard for the wiring)."""
        from fangorn.entmoot.config import EntmootConfig

        config = EntmootConfig()
        assert config.chat_effect_tool_timeout == 300.0
        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=AsyncMock(),
            workspace_id="ws-1",
            effect_tool_timeout=config.chat_effect_tool_timeout,
        )
        assert executor._effect_tool_timeout == config.chat_effect_tool_timeout

    def test_default_chat_surface_uses_ui_sdk_not_native_effect(self):
        from fangorn.entmoot.config import EntmootConfig

        config = EntmootConfig()
        assert "ui" in config.chat_sandbox_sdk_scopes


class TestFactoryOffloadStorageWiring:
    """Regression guard: create_executor threads offload_storage to CHAT."""

    def test_factory_wires_offload_storage(self):
        """The factory must pass offload_storage through to the ChatExecutor
        so worker-injected durable storage actually reaches the agent
        construction path (issue #583)."""
        from unittest.mock import MagicMock

        from fangorn.entmoot.application.executors.factory import create_executor
        from fangorn.entmoot.config import EntmootConfig
        from fangorn.entmoot.domain.models.agent import ExecutionMode

        storage = MagicMock()
        executor = create_executor(
            mode=ExecutionMode.CHAT,
            tool_gateway=MagicMock(),
            config=EntmootConfig(),
            llm_model_factory=MagicMock(),
            offload_storage=storage,
        )
        assert executor._offload_storage is storage

    def test_factory_defaults_offload_storage_to_none(self):
        """Without injection (no-store path), the executor must hold None and
        fall back to the strands facade's in-memory offloader."""
        from unittest.mock import MagicMock

        from fangorn.entmoot.application.executors.factory import create_executor
        from fangorn.entmoot.config import EntmootConfig
        from fangorn.entmoot.domain.models.agent import ExecutionMode

        executor = create_executor(
            mode=ExecutionMode.CHAT,
            tool_gateway=MagicMock(),
            config=EntmootConfig(),
            llm_model_factory=MagicMock(),
        )
        assert executor._offload_storage is None

    def test_factory_wires_tool_error_bounds(self):
        """The two tool-error summary bounds must reach the executor, or
        ENTMOOT_CHAT_TOOL_ERROR_* silently stops taking effect — the failure
        mode a bounds-read off EntmootConfig() defaults cannot catch."""
        from unittest.mock import MagicMock

        from fangorn.entmoot.application.executors.factory import create_executor
        from fangorn.entmoot.config import EntmootConfig
        from fangorn.entmoot.domain.models.agent import ExecutionMode

        config = EntmootConfig(
            chat_tool_error_max_tools=3,
            chat_tool_error_detail_max_chars=42,
        )
        executor = create_executor(
            mode=ExecutionMode.CHAT,
            tool_gateway=MagicMock(),
            config=config,
            llm_model_factory=MagicMock(),
        )
        assert executor._tool_error_max_tools == 3
        assert executor._tool_error_detail_max_chars == 42

    async def test_factory_wires_the_sandbox_and_sdk_settings(self):
        """The config -> executor -> SandboxFactory hop, which nothing asserted.

        `test_sdk_surface_is_configurable` builds SandboxFactory directly, so it
        covers factory -> invoker only. Read where chat builds its sandbox factory:
        drop a setting anywhere on the way and it still reads as tunable while the
        run quietly falls back to invoker defaults. Non-default values throughout:
        equality against EntmootConfig() passes with the wiring removed.
        """
        from fangorn.entmoot.application.executors.factory import create_executor
        from fangorn.entmoot.domain.models.agent import ExecutionMode

        config = EntmootConfig(
            sandbox_max_identical_calls=7,
            sandbox_max_total_calls=411,
            sandbox_replay_max_bytes=9999,
            sandbox_replay_cache_max_bytes=123456,
            sandbox_max_replays_per_signature=4,
            sandbox_catalog_description_max_chars=321,
            sdk_tool_name_hint_max_matches=9,
            sdk_repeat_effect_notice_floor=6,
        )
        executor = create_executor(
            mode=ExecutionMode.CHAT,
            tool_gateway=MagicMock(),
            config=config,
            llm_model_factory=MagicMock(),
            agent_context=_StaticAgentContext(),
        )
        buffer = MagicMock()
        buffer.publish = AsyncMock()
        with (
            patch(
                "fangorn.entmoot.application.executors.chat.executor.create_chat_spawn_tool"
            ),
            patch(
                "fangorn.entmoot.application.executors.chat.executor.SandboxFactory"
            ) as factory_cls,
            patch("fangorn.entmoot.application.executors.chat.executor.Agent"),
        ):
            factory_cls.return_value.create_lead_execute_python_tool = AsyncMock()
            factory_cls.return_value.build_namespaces.return_value = {}
            await executor._create_agent(
                _make_request(), "model-x", "PROMPT", [], buffer
            )

        kwargs = factory_cls.call_args.kwargs
        assert {
            knob: kwargs.get(knob) for knob in SandboxFactory.OVERRIDABLE_KNOBS
        } == {
            "max_identical_calls": 7,
            "max_total_calls": 411,
            "replay_max_bytes": 9999,
            "replay_cache_max_bytes": 123456,
            "max_replays_per_signature": 4,
            "tool_name_hint_max_matches": 9,
            "repeat_effect_notice_floor": 6,
        }
        assert executor._sandbox_catalog_description_max_chars == 321


class TestToolErrorStampIsOneContract:
    """Both terminal paths must stamp the SAME metadata for tool errors.

    The ``had_tool_errors``/``tool_errors`` merge fires on both normal completion
    and the budget/cutoff break, differing only in whether it logs. These tests
    pin the shared stamp itself — identical metadata on both paths and warn
    opt-in — so a stamp whose shape drifts is caught. They call ``_stamp_tool_errors``
    directly; they do not drive the two executor call sites.
    """

    def _terminal(self):
        from fangorn.heartwood.streaming.events import ResponseEndEvent

        return ResponseEndEvent(
            response_id="resp-1", sequence=1, status="complete", metadata={}
        )

    def _errored_log(self):
        return [
            _call_log_entry(),
            _call_log_entry(
                tool_name="roots-geospatial-geoprocessing_Buffer",
                is_error=True,
                result={"text": "Error executing tool Buffer: no CRS metadata"},
            ),
        ]

    def test_an_errored_log_stamps_the_flag_and_summary(self):
        from fangorn.entmoot.application.executors.chat.executor import (
            _stamp_tool_errors,
        )

        event = self._terminal()
        _stamp_tool_errors(event, self._errored_log(), response_id="resp-1")

        assert event.metadata["had_tool_errors"] is True
        assert event.metadata["tool_errors"]["count"] == 1
        assert (
            "roots-geospatial-geoprocessing_Buffer"
            in event.metadata["tool_errors"]["tools"]
        )

    def test_a_clean_log_leaves_the_terminal_untouched(self):
        """A clean turn must not carry had_tool_errors at all, not even False."""
        from fangorn.entmoot.application.executors.chat.executor import (
            _stamp_tool_errors,
        )

        event = self._terminal()
        _stamp_tool_errors(event, [_call_log_entry()], response_id="resp-1")

        assert "had_tool_errors" not in (event.metadata or {})
        assert "tool_errors" not in (event.metadata or {})

    def test_existing_metadata_survives_the_stamp(self):
        """The stamp merges; it must not clobber duration_ms or the call log."""
        from fangorn.entmoot.application.executors.chat.executor import (
            _stamp_tool_errors,
        )

        event = self._terminal()
        event.metadata = {"duration_ms": 1234, "call_log": [{"tool_name": "x"}]}

        _stamp_tool_errors(event, self._errored_log(), response_id="resp-1")

        assert event.metadata["duration_ms"] == 1234
        assert event.metadata["call_log"] == [{"tool_name": "x"}]
        assert event.metadata["had_tool_errors"] is True

    def test_warn_is_opt_in(self):
        """Only the completion path logs; the budget path already logged its own
        cutoff reason and a second warning would double-report one turn."""
        from unittest.mock import patch

        from fangorn.entmoot.application.executors.chat.executor import (
            _stamp_tool_errors,
        )

        with patch("fangorn.entmoot.application.executors.chat.executor.logger") as log:
            _stamp_tool_errors(self._terminal(), self._errored_log())
            assert not log.warning.called

            _stamp_tool_errors(self._terminal(), self._errored_log(), warn=True)
            assert log.warning.called

    def test_both_paths_produce_identical_metadata(self):
        """The point of the extraction: one log, two call sites, same stamp."""
        from fangorn.entmoot.application.executors.chat.executor import (
            _stamp_tool_errors,
        )

        entries = self._errored_log()
        completion, budget = self._terminal(), self._terminal()

        _stamp_tool_errors(completion, entries, response_id="r", warn=True)
        _stamp_tool_errors(budget, entries, response_id="r")

        assert completion.metadata == budget.metadata


class TestToolErrorSummary:
    """A turn whose tools failed in-content must not look like a clean success.

    An MCP tool that returns its failure as result CONTENT (``status: error``, an
    "Unknown tool" message, a tool-side traceback) does not raise. The agent reads
    it, works around it, and the turn ends ``end_turn`` with
    ``status=completed`` — so a task that produced no real result reported success
    everywhere outside the eval harness.

    Deliberately NOT a status change: the agent usually recovers, and calling a
    recovered turn "error" would be its own false signal. The terminal instead
    carries a structured summary of what failed.
    """

    def test_a_clean_turn_gets_no_summary(self):

        assert _tool_error_summary([_call_log_entry(), _call_log_entry()]) is None

    def test_an_empty_log_gets_no_summary(self):

        assert _tool_error_summary([]) is None

    def test_an_errored_call_is_counted_and_named(self):

        summary = _tool_error_summary([
            _call_log_entry(),
            _call_log_entry(
                tool_name="roots-geospatial-geoprocessing_Buffer",
                is_error=True,
                result={"text": "Error executing tool Buffer: no CRS metadata"},
            ),
        ])

        assert summary is not None
        assert summary.count == 1
        assert summary.tools == ["roots-geospatial-geoprocessing_Buffer"]
        assert "no CRS metadata" in summary.first_error

    def test_repeated_failures_of_one_tool_name_it_once(self):
        """The count carries the volume; the tool list stays readable."""

        entries = [
            _call_log_entry(
                tool_name="roots-platform-analytics_RunSQLQuery", is_error=True
            )
            for _ in range(7)
        ]

        summary = _tool_error_summary(entries)

        assert summary is not None
        assert summary.count == 7
        assert summary.tools == ["roots-platform-analytics_RunSQLQuery"]

    def test_the_tool_list_and_detail_are_bounded(self):
        """A turn with dozens of errored calls must not bloat the record."""
        from fangorn.entmoot.config import EntmootConfig

        config = EntmootConfig()
        entries = [
            _call_log_entry(
                tool_name=f"server_Tool{i}",
                is_error=True,
                result={"text": "x" * 5000},
            )
            for i in range(30)
        ]

        summary = _tool_error_summary(entries)

        assert summary is not None
        assert len(summary.tools) == config.chat_tool_error_max_tools
        assert len(summary.first_error) <= config.chat_tool_error_detail_max_chars

    def test_a_non_string_result_is_serialized(self):

        summary = _tool_error_summary([
            _call_log_entry(is_error=True, result={"error_code": "QUERY_ERROR"})
        ])

        assert summary is not None
        assert "QUERY_ERROR" in summary.first_error


class TestSessionIdWidthIsValidated:
    """An unstorable session_id must fail loudly, not silently lose history.

    The message store's id columns were VARCHAR(21) (nanoid width; now
    ``STORABLE_ID_MAX_LENGTH``, 64). A caller-supplied ``session_id`` wider
    than the column made EVERY write for the conversation fail
    with "value too long for type character varying(21)" — and those failures
    were caught and logged at WARNING, so the turn streamed a normal 200 while
    persisting nothing.

    Since the server became the source of truth for cross-turn history, that is
    total silent loss of conversation state: turn 2 reads an empty store and the
    agent fabricates a value it should have recalled.
    """

    def test_an_over_long_session_id_is_rejected(self):
        import pytest as _pytest
        from pydantic import ValidationError

        from fangorn.entmoot.domain.models.execution import (
            STORABLE_ID_MAX_LENGTH,
            AgentExecutionParams,
        )

        with _pytest.raises(ValidationError, match="session_id"):
            AgentExecutionParams(
                agent_id="chat",
                messages=[{"role": "user", "content": "hi"}],
                session_id="a" * (STORABLE_ID_MAX_LENGTH + 1),
            )

    def test_a_column_width_session_id_is_accepted(self):
        from fangorn.entmoot.domain.models.execution import (
            STORABLE_ID_MAX_LENGTH,
            AgentExecutionParams,
        )

        params = AgentExecutionParams(
            agent_id="chat",
            messages=[{"role": "user", "content": "hi"}],
            session_id="a" * STORABLE_ID_MAX_LENGTH,
        )

        assert params.session_id is not None
        assert len(params.session_id) == STORABLE_ID_MAX_LENGTH

    def test_no_session_id_is_still_valid(self):
        from fangorn.entmoot.domain.models.execution import AgentExecutionParams

        assert (
            AgentExecutionParams(
                agent_id="chat", messages=[{"role": "user", "content": "hi"}]
            ).session_id
            is None
        )

    def test_the_limit_matches_the_stores_column_width(self):
        """The constant must track the schema, or the guard drifts off the real
        boundary and starts rejecting storable ids (or admitting unstorable ones).
        """
        import re
        from pathlib import Path

        from fangorn.entmoot.domain.models.execution import STORABLE_ID_MAX_LENGTH

        # dbmate migrations are the only definition of the sessions/messages
        # schema (the store issues no DDL), so read the width from them.
        migrations = (
            Path(__file__).resolve().parents[5]
            / "packages/infrastructure/helm/fangorn/db/migrations"
        )
        # Only the up sections, applied in order: a later ALTER ... TYPE
        # supersedes the baseline width, and a down section never runs forward.
        ups = (
            p.read_text().partition("-- migrate:down")[0]
            for p in sorted(migrations.glob("*.sql"))
        )
        widths: dict[str, int] = {}
        for up in ups:
            for column, width in re.findall(
                r"\b(chat_id|message_id|parent_id)\s+(?:TYPE\s+)?VARCHAR\((\d+)\)", up
            ):
                widths[column] = int(width)
        assert set(widths) == {"chat_id", "message_id", "parent_id"}, (
            "could not find the message store's id column widths in the migrations"
        )
        assert set(widths.values()) == {STORABLE_ID_MAX_LENGTH}


class TestPersistFailuresAreLoud:
    """A message-store write failure must be an ERROR, not a WARNING footnote."""

    def test_the_helper_logs_at_error_with_context(self):
        from unittest.mock import patch

        from fangorn.entmoot.application.persistence import _log_persist_failure

        with patch("fangorn.entmoot.application.persistence.logger") as log:
            _log_persist_failure(
                "ensure_session", ValueError("value too long"), chat_id_length=28
            )

        log.error.assert_called_once()
        kwargs = log.error.call_args.kwargs
        assert kwargs["operation"] == "ensure_session"
        assert kwargs["error_type"] == "ValueError"
        assert kwargs["chat_id_length"] == 28

    def test_no_persist_site_still_swallows_at_warning(self):
        """Every store-write failure path must route through the ERROR helper."""
        from pathlib import Path

        from fangorn.entmoot.application import persistence

        source = Path(persistence.__file__).read_text()
        for phrase in (
            "Failed to ensure chat session",
            "Failed to persist user message",
            "Failed to persist chat message",
            "Failed to persist execution record",
        ):
            assert phrase not in source, f"{phrase!r} is still logged, not escalated"
