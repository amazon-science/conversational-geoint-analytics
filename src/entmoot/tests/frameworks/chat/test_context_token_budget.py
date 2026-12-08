"""Multi-turn per-result offloading token-budget regression test.

This test guards the executor-composed ``ContextOffloader``: across a multi-turn
transcript, each individually oversized tool result (one that alone exceeds
``_OFFLOAD_MAX_RESULT_TOKENS_AGENTIC``) must be offloaded to durable storage and
replaced with a preview, keeping the serialized transcript under the model
context-window budget.

Scope: this fences *per-result* offloading only. Every fixture result here is
far larger than the per-result cap, so the crossing is driven by per-result
offloading, not accumulation.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from strands.types.tools import ToolResult
from strands.vended_plugins.context_offloader import ContextOffloader

from fangorn.entmoot.application.executors.chat.context_hooks import _content_text
from fangorn.entmoot.application.executors.chat.executor import ChatExecutor
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.agent import AgentDefinition
from fangorn.entmoot.domain.models.agent_context import AgentContext
from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
    messages_to_bedrock,
)
from fangorn.entmoot.infrastructure.observability.toolconfig import estimate_tokens
from fangorn.heartwood import RequestContext
from fangorn.heartwood.models import Message


class _StaticAgentContext:
    """An agent context provider that always resolves the same context."""

    def __init__(self, context: AgentContext | None = None) -> None:
        self._context = context or AgentContext()

    async def effective(self, workspace_id: str) -> AgentContext:
        return self._context


_TURNS = 12
_INPUT_BUDGET_WINDOW_FRACTION = 0.6
_LARGE_RESULT_ROWS = 3_600


def _input_token_budget() -> int:
    """The accumulated-input token budget, derived from config.

    Returns:
        The maximum input tokens an accumulated chat transcript may occupy,
        computed from :attr:`EntmootConfig.model_context_window` rather than a
        literal so it tracks the deployed model.
    """
    return int(EntmootConfig().model_context_window * _INPUT_BUDGET_WINDOW_FRACTION)


def _large_esri_result(turn: int) -> str:
    """A large ESRI/OGC feature-service result, as retained in the transcript.

    Args:
        turn: The turn index, embedded so each result is distinct (a real
            transcript never repeats a payload the offloader could dedupe).

    Returns:
        A GeoJSON-shaped string big enough that retaining it across turns is
        what drives context pressure.
    """
    rows = ",".join(
        f'{{"id":{turn}_{i},"lon":-73.9{i:03d},"lat":40.7{i:03d},"mag":{i % 9}}}'
        for i in range(_LARGE_RESULT_ROWS)
    )
    return f'{{"type":"FeatureCollection","source":"roots-geospatial-esri-1","features":[{rows}]}}'


def _tool_call_id(turn: int) -> str:
    """Stable, unique tool-call ID for a turn (also the offloader's block key)."""
    return f"toolu_esri_{turn:02d}"


def _turn_messages(turn: int, result: str) -> list[Message]:
    """One conversation turn: user ask, execute_python tool call, tool result.

    Args:
        turn: The turn index (used for stable, unique tool-call IDs).
        result: The tool-result payload to attach for this turn.

    Returns:
        The user / assistant-tool-call / tool-result messages for the turn.
    """
    tool_call_id = _tool_call_id(turn)
    return [
        Message.user(f"Turn {turn}: map the latest roots-geospatial-esri-1 features."),
        Message.assistant(
            content="",
            tool_calls=[
                {
                    "id": tool_call_id,
                    "name": "execute_python",
                    "arguments": {
                        "code": (
                            "src = data.sources.search('roots-geospatial-esri-1')[0]\n"
                            "fc = src(where='1=1').summarize()\n"
                            "print(fc)"
                        )
                    },
                }
            ],
        ),
        Message.tool(content=result, name="execute_python", tool_call_id=tool_call_id),
    ]


def _transcript(results: list[str]) -> list[Message]:
    """Build the full N-turn transcript from a per-turn list of tool results.

    Args:
        results: The tool-result payload for each turn, in order. Its length
            defines the number of turns.

    Returns:
        The heartwood ``Message`` transcript for all turns.
    """
    messages: list[Message] = []
    for turn, result in enumerate(results):
        messages.extend(_turn_messages(turn, result))
    return messages


def _serialized_input_tokens(messages: list[Message]) -> int:
    """Total input tokens for a transcript via the REAL provider path.

    Args:
        messages: The application transcript to serialize and measure.

    Returns:
        Estimated total input tokens the serialized transcript would occupy.
    """
    bedrock_messages = messages_to_bedrock(messages)
    return sum(estimate_tokens(_content_text(m["content"])) for m in bedrock_messages)


class _FakeOffloadStorage:
    """In-memory ``IOffloadStorage`` (strands ``Storage``-compatible) fake."""

    def __init__(self) -> None:
        self.stored: dict[str, bytes] = {}

    def for_session(self, session_id: str) -> "_FakeOffloadStorage":
        return self

    async def store(
        self, key: str, content: bytes, content_type: str = "text/plain"
    ) -> str:
        ref = f"pg:chat-abc:{key}:{hash(content) & 0xFFFFFFFF:08x}"
        self.stored[ref] = content
        return ref

    async def retrieve(self, reference: str) -> tuple[bytes, str]:
        return self.stored[reference], "text/plain"


def _make_request() -> Any:
    """An ``AgentExecutionRequest`` for driving ``_create_agent``."""
    from fangorn.entmoot.domain.models.execution_request import AgentExecutionRequest

    return AgentExecutionRequest(
        context=RequestContext(
            principal_id="user-1",
            workspace_id="ws-1",
            auth_token="test-token",
            execution_id="exec-1",
        ),
        execution_id="resp-xyz",
        session_id="chat-abc",
        agent=AgentDefinition(
            id="chat",
            name="chat",
            description="Chat agent",
            system_prompt="Test system prompt",
            model_id="test-model",
            tool_groups=[],
        ),
        messages=[Message.user("Hello")],
    )


async def _executor_composed_offloader(
    storage: _FakeOffloadStorage,
) -> ContextOffloader:
    """The ContextOffloader the chat executor actually composes.

    Args:
        storage: The injected offload storage the executor composes over.

    Returns:
        The single ``ContextOffloader`` instance from the composed plugins.
    """
    gateway = AsyncMock()
    gateway.search_tools = AsyncMock(return_value=[])
    executor = ChatExecutor(
        agent_context=_StaticAgentContext(),
        tool_gateway=gateway,
        workspace_id="ws-1",
        offload_storage=storage,
    )

    with patch(
        "fangorn.entmoot.application.executors.chat.executor.Agent"
    ) as mock_agent:
        instance = MagicMock()
        instance.tool_registry = MagicMock()
        instance.tool_registry.registry = {}
        instance.tool_registry.dynamic_tools = {}
        instance.tool_registry.register_tool = MagicMock()
        mock_agent.return_value = instance

        await executor._create_agent(
            request=_make_request(),
            model_selector="test-model",
            system_prompt="test",
            messages=[],
            buffer=AsyncMock(),
        )
        plugins = mock_agent.call_args.kwargs.get("plugins") or []

    offloaders = [p for p in plugins if isinstance(p, ContextOffloader)]
    assert len(offloaders) == 1, (
        "expected the executor to compose exactly one ContextOffloader when "
        f"offload storage is injected, got {len(offloaders)}"
    )
    return offloaders[0]


class _FakeMetrics:
    """Minimal ``event_loop_metrics`` stand-in the offloader reads for eviction."""

    cycle_count = 0


class _FakeModel:
    """Model whose ``count_tokens`` is the offloader's own gate."""

    async def count_tokens(
        self,
        messages: list[dict[str, Any]],
        tool_specs: Any = None,
        system_prompt: Any = None,
        system_prompt_content: Any = None,
    ) -> int:
        return sum(estimate_tokens(_content_text(m.get("content"))) for m in messages)


class _FakeAgent:
    """The subset of a strands ``Agent`` the offloader hook touches."""

    def __init__(self) -> None:
        self.model = _FakeModel()
        self.event_loop_metrics = _FakeMetrics()


class _AfterToolCall:
    """Structural ``AfterToolCallEvent`` carrying only the fields the hook reads."""

    def __init__(self, agent: _FakeAgent, tool_use: dict, result: ToolResult) -> None:
        self.agent = agent
        self.tool_use = tool_use
        self.result = result
        self.selected_tool = None
        self.cancel_message: str | None = None


async def _run_offloader(offloader: ContextOffloader, turn: int, raw: str) -> str:
    """Run the offloader's real hook on one tool result; return what stays.

    Args:
        offloader: The executor-composed offloader under test.
        turn: The turn index (its tool-use id).
        raw: The raw tool-result payload for this turn.

    Returns:
        The in-context text remaining after the offloader's
        ``_handle_tool_result`` hook: a preview + retrieval reference if it
        offloaded, or the original payload if it left it inline.
    """
    result = ToolResult(
        toolUseId=_tool_call_id(turn),
        status="success",
        content=[{"text": raw}],
    )
    event = _AfterToolCall(
        agent=_FakeAgent(),
        tool_use={"toolUseId": _tool_call_id(turn), "name": "execute_python"},
        result=result,
    )
    await offloader._handle_tool_result(event)
    return "\n".join(
        block["text"] for block in event.result["content"] if "text" in block
    )


async def _bounded_results(
    offloader: ContextOffloader, results: list[str]
) -> list[str]:
    """Push each raw tool result through the executor-composed offloader.

    Args:
        offloader: The executor-composed offloader under test.
        results: The raw per-turn tool-result payloads.

    Returns:
        The in-context text for each turn after the offloader has run.
    """
    return [
        await _run_offloader(offloader, turn, raw) for turn, raw in enumerate(results)
    ]


class TestAccumulatedContextTokenBudget:
    """One fixture of individually oversized results, measured raw vs.
    offloaded, must cross the config budget on per-result offloading alone."""

    def test_uncapped_transcript_exceeds_budget_red_proof(self) -> None:
        """The raw (offloader-detached) transcript must blow the budget."""
        budget = _input_token_budget()
        raw_results = [_large_esri_result(t) for t in range(_TURNS)]
        uncapped_tokens = _serialized_input_tokens(_transcript(raw_results))
        assert uncapped_tokens > budget, (
            f"Uncapped {_TURNS}-turn transcript was expected to exceed the "
            f"{budget:,}-token budget (the regression this test guards), but it "
            f"measured {uncapped_tokens:,}. The fixture no longer reproduces the "
            f"overflow, so a real regression could slip through."
        )

    @pytest.mark.asyncio
    async def test_real_offloader_brings_transcript_under_budget(self) -> None:
        """The guard: the identical fixture, once passed through the
        executor-composed ``ContextOffloader``, must fall under the budget.
        """

        budget = _input_token_budget()
        raw_results = [_large_esri_result(t) for t in range(_TURNS)]

        # Same fixture, both sides of the crossing.
        uncapped_tokens = _serialized_input_tokens(_transcript(raw_results))
        offloader = await _executor_composed_offloader(_FakeOffloadStorage())
        bounded_results = await _bounded_results(offloader, raw_results)
        bounded_tokens = _serialized_input_tokens(_transcript(bounded_results))

        assert uncapped_tokens > budget, (
            f"Precondition: the raw fixture must exceed the {budget:,}-token "
            f"budget, but measured {uncapped_tokens:,}."
        )
        assert bounded_tokens < budget, (
            f"The executor-composed ContextOffloader failed to bring the "
            f"{_TURNS}-turn transcript under the {budget:,}-token budget: it "
            f"measured {bounded_tokens:,} after offloading (raw was "
            f"{uncapped_tokens:,}). The offloader is detached, misconfigured, or "
            f"no longer bounding tool-result accumulation."
        )

    @pytest.mark.asyncio
    async def test_guard_goes_red_when_offloader_stops_bounding(self) -> None:
        """Meta-guard: the crossing test above must be load-bearing."""
        budget = _input_token_budget()
        raw_results = [_large_esri_result(t) for t in range(_TURNS)]

        with patch(
            "fangorn.entmoot.application.executors.chat.executor"
            "._OFFLOAD_MAX_RESULT_TOKENS_AGENTIC",
            10_000_000,
        ):
            offloader = await _executor_composed_offloader(_FakeOffloadStorage())
            bounded_results = await _bounded_results(offloader, raw_results)

        bounded_tokens = _serialized_input_tokens(_transcript(bounded_results))
        assert bounded_tokens > budget, (
            "A disabled offloader was expected to leave the transcript over the "
            f"{budget:,}-token budget (proving the crossing guard is load-"
            f"bearing), but it measured {bounded_tokens:,}."
        )

    @pytest.mark.asyncio
    async def test_offloader_stored_every_oversized_result(self) -> None:
        """Every oversized result was actually persisted and replaced."""

        storage = _FakeOffloadStorage()
        offloader = await _executor_composed_offloader(storage)

        raw = _large_esri_result(0)
        bounded_text = await _run_offloader(offloader, 0, raw)

        assert len(storage.stored) == 1
        stored_bytes = next(iter(storage.stored.values()))
        assert stored_bytes.decode("utf-8") == raw  # byte-exact round-trip
        assert estimate_tokens(bounded_text) < estimate_tokens(raw)
        assert "retrieve_offloaded_content" in bounded_text

    def test_budget_is_derived_from_config_not_hardcoded(self) -> None:
        """The budget tracks the model context window from config."""
        base = _input_token_budget()
        assert base == int(
            EntmootConfig().model_context_window * _INPUT_BUDGET_WINDOW_FRACTION
        )

        widened = EntmootConfig(model_context_window=400_000)
        widened_budget = int(
            widened.model_context_window * _INPUT_BUDGET_WINDOW_FRACTION
        )
        assert widened_budget > base


class TestImageBlocksInTheEstimate:
    def test_image_bytes_count_as_a_marker_not_their_repr(self):
        """A ui.snapshot() JPEG must not inflate the token estimate 100x."""
        jpeg = b"\xff\xd8\xff" + b"\x00" * 100_000
        content = [
            {
                "toolResult": {
                    "toolUseId": "t1",
                    "status": "success",
                    "content": [
                        {"text": "attached"},
                        {"image": {"format": "jpeg", "source": {"bytes": jpeg}}},
                    ],
                }
            }
        ]

        text = _content_text(content)

        assert "<100003 bytes>" in text
        assert len(text) < 500
