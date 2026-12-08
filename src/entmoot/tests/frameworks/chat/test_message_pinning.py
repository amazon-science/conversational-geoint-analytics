"""Tests for user-message pinning (issue #583).

Covers the pinnability predicate, the pin stamp (shape + idempotency +
metadata preservation), compatibility with strands' own is_pinned reader,
the MessageAddedEvent hook, executor wiring, and — the acceptance criterion —
survival of pinned user messages through REAL strands reduction paths
(SlidingWindowConversationManager and SummarizingConversationManager), with
no mocking of the eviction logic under test.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from strands.agent.conversation_manager.compression.pin_message import is_pinned

from fangorn.entmoot.application.executors.chat.executor import ChatExecutor
from fangorn.entmoot.application.executors.chat.pinning import (
    UserMessagePinningHooks,
    is_plain_user_text,
    pin_message_dict,
    pin_user_messages,
)
from fangorn.entmoot.domain.models.agent import AgentDefinition
from fangorn.entmoot.domain.models.agent_context import AgentContext
from fangorn.entmoot.domain.models.llm import IModelRoutingSession
from fangorn.heartwood import RequestContext
from fangorn.heartwood.models import Message

# ---------------------------------------------------------------------------
# Message builders (Bedrock Converse format)
# ---------------------------------------------------------------------------


class _StaticAgentContext:
    """An agent context provider that always resolves the same context."""

    def __init__(self, context: AgentContext | None = None) -> None:
        self._context = context or AgentContext()

    async def effective(self, workspace_id: str) -> AgentContext:
        return self._context


def _user_text(text: str) -> dict:
    return {"role": "user", "content": [{"text": text}]}


def _assistant_text(text: str) -> dict:
    return {"role": "assistant", "content": [{"text": text}]}


def _tool_use(tool_id: str) -> dict:
    return {
        "role": "assistant",
        "content": [{"toolUse": {"toolUseId": tool_id, "name": "t", "input": {}}}],
    }


def _tool_result(tool_id: str) -> dict:
    """Bedrock carries tool results in user-role messages."""
    return {
        "role": "user",
        "content": [{"toolResult": {"toolUseId": tool_id, "content": [{"text": "r"}]}}],
    }


# ---------------------------------------------------------------------------
# Predicate
# ---------------------------------------------------------------------------


class TestIsPlainUserText:
    def test_plain_user_text_qualifies(self) -> None:
        assert is_plain_user_text(_user_text("run the corridor analysis"))

    def test_assistant_text_does_not_qualify(self) -> None:
        assert not is_plain_user_text(_assistant_text("working on it"))

    def test_tool_result_carrier_does_not_qualify(self) -> None:
        """Bedrock tool results ride in user-role messages — they are tool
        output, not the user's words, and must stay evictable."""
        assert not is_plain_user_text(_tool_result("t-1"))

    def test_mixed_text_and_tool_result_does_not_qualify(self) -> None:
        """A toolResult block disqualifies even when text is present: pinning
        the carrier would immortalize the attached tool payload (strands'
        is_pinned keeps tool pairs together)."""
        msg = {
            "role": "user",
            "content": [
                {"text": "framework note"},
                {"toolResult": {"toolUseId": "t-1", "content": []}},
            ],
        }
        assert not is_plain_user_text(msg)

    def test_multi_block_user_content_qualifies(self) -> None:
        """Text alongside non-tool blocks (e.g. an image) is still the user
        speaking."""
        msg = {
            "role": "user",
            "content": [{"image": {"format": "png"}}, {"text": "what is this?"}],
        }
        assert is_plain_user_text(msg)

    def test_user_without_text_does_not_qualify(self) -> None:
        msg = {"role": "user", "content": [{"image": {"format": "png"}}]}
        assert not is_plain_user_text(msg)

    def test_defensive_on_malformed_shapes(self) -> None:
        assert not is_plain_user_text({})
        assert not is_plain_user_text({"role": "user"})
        assert not is_plain_user_text({"role": "user", "content": "bare string"})
        assert not is_plain_user_text({"role": "user", "content": ["not-a-dict"]})


# ---------------------------------------------------------------------------
# Stamp
# ---------------------------------------------------------------------------


class TestPinMessageDict:
    def test_writes_strands_pin_shape(self) -> None:
        msg = _user_text("task")
        pin_message_dict(msg)
        assert msg["metadata"]["custom"]["pinned"] is True

    def test_idempotent(self) -> None:
        msg = _user_text("task")
        pin_message_dict(msg)
        pin_message_dict(msg)
        assert msg["metadata"]["custom"]["pinned"] is True

    def test_preserves_existing_metadata(self) -> None:
        """Other metadata producers must not be clobbered."""
        msg = _user_text("task")
        msg["metadata"] = {"custom": {"other": "value"}, "top": 1}
        pin_message_dict(msg)
        assert msg["metadata"]["custom"] == {"other": "value", "pinned": True}
        assert msg["metadata"]["top"] == 1


class TestStrandsCompatibility:
    """The single most load-bearing assertion in this file: the shape we
    write must satisfy strands' own is_pinned — the exact reader every
    eviction path consults. If a strands upgrade changes the metadata
    contract, this fails in CI instead of silently un-pinning users."""

    def test_pinned_dict_satisfies_strands_is_pinned(self) -> None:
        messages = [_user_text("task"), _assistant_text("ok")]
        pin_message_dict(messages[0])
        assert is_pinned(messages, 0)
        assert not is_pinned(messages, 1)

    def test_pin_user_messages_satisfies_strands_is_pinned(self) -> None:
        messages = [
            _user_text("turn one"),
            _assistant_text("reply"),
            _user_text("turn two"),
        ]
        pin_user_messages(messages)
        assert is_pinned(messages, 0)
        assert not is_pinned(messages, 1)
        assert is_pinned(messages, 2)


# ---------------------------------------------------------------------------
# Batch pinning
# ---------------------------------------------------------------------------


class TestPinUserMessages:
    def test_pins_only_plain_user_text(self) -> None:
        messages = [
            _user_text("turn one"),
            _tool_use("t-1"),
            _tool_result("t-1"),
            _assistant_text("answer one"),
            _user_text("turn two"),
        ]
        count = pin_user_messages(messages)
        assert count == 2
        assert is_pinned(messages, 0)
        assert not is_pinned(messages, 1)  # toolUse (pair-adjacency: unpinned)
        assert not is_pinned(messages, 2)  # toolResult carrier
        assert not is_pinned(messages, 3)  # assistant
        assert is_pinned(messages, 4)

    def test_empty_list(self) -> None:
        assert pin_user_messages([]) == 0

    def test_idempotent_across_turn_rebuilds(self) -> None:
        """The transcript is resent and re-pinned every turn — repeat runs
        must be no-ops with stable counts."""
        messages = [_user_text("task"), _assistant_text("ok")]
        assert pin_user_messages(messages) == 1
        assert pin_user_messages(messages) == 1
        assert messages[0]["metadata"]["custom"]["pinned"] is True


# ---------------------------------------------------------------------------
# Survival through REAL strands reduction (the #583 acceptance criterion)
# ---------------------------------------------------------------------------


def _tool_heavy_conversation(pairs: int) -> list[dict]:
    """A realistic long turn: greeting, mid-conversation task, then a wall
    of tool-call/result pairs and a final user question. >2*pairs messages."""
    messages = [
        _user_text("hello, what data do we have?"),  # turn 1 (stale)
        _assistant_text("we have AIS data"),
        _user_text("run the 6-stage corridor analysis"),  # ACTIVE TASK
    ]
    for i in range(pairs):
        messages.append(_tool_use(f"t-{i}"))
        messages.append(_tool_result(f"t-{i}"))
    messages.append(_assistant_text("partial results so far"))
    messages.append(_user_text("looks good, keep going"))  # latest user turn
    return messages


class TestSurvivalThroughSlidingWindow:
    """Pinned user messages must survive SlidingWindowConversationManager
    trimming — run against the real strands implementation, no mocks."""

    def test_user_messages_survive_aggressive_trim(self) -> None:
        from strands.agent.conversation_manager import (
            SlidingWindowConversationManager,
        )

        messages = _tool_heavy_conversation(pairs=25)  # 58 messages
        pin_user_messages(messages)
        user_texts = [
            b["text"]
            for m in messages
            if is_plain_user_text(m)
            for b in m["content"]
            if "text" in b
        ]
        assert len(user_texts) == 3

        agent = MagicMock()
        agent.messages = messages
        # window_size=10 forces a deep trim well past the task message —
        # the exact geometry of the corridor-pipeline failure in #583.
        manager = SlidingWindowConversationManager(window_size=10)
        manager.reduce_context(agent)

        remaining_texts = [
            b["text"]
            for m in agent.messages
            for b in m.get("content", [])
            if isinstance(b, dict) and "text" in b
        ]
        # Every user message survived...
        for text in user_texts:
            assert text in remaining_texts, f"user message evicted: {text!r}"
        # ...and reduction actually happened (tool pairs were evicted).
        assert len(agent.messages) < 58

    def test_unpinned_baseline_loses_the_task(self) -> None:
        """Control experiment: WITHOUT pinning, the same trim evicts the
        active task — demonstrating both the bug and that the test above
        is measuring a real protection, not a vacuous pass."""
        from strands.agent.conversation_manager import (
            SlidingWindowConversationManager,
        )

        messages = _tool_heavy_conversation(pairs=25)
        agent = MagicMock()
        agent.messages = messages
        SlidingWindowConversationManager(window_size=10).reduce_context(agent)

        remaining_texts = [
            b["text"]
            for m in agent.messages
            for b in m.get("content", [])
            if isinstance(b, dict) and "text" in b
        ]
        assert "run the 6-stage corridor analysis" not in remaining_texts


class TestSurvivalThroughSummarizer:
    """Pinned user messages must be excluded from the summarized span by the
    reactive SummarizingConversationManager (the agentic-mode safety net).
    Real partitioning logic; only the LLM summary generation is stubbed."""

    def test_user_messages_excluded_from_summarized_span(self) -> None:
        from strands.agent.conversation_manager import (
            SummarizingConversationManager,
        )

        messages = _tool_heavy_conversation(pairs=25)
        pin_user_messages(messages)

        agent = MagicMock()
        agent.messages = messages

        manager = SummarizingConversationManager(
            summary_ratio=0.5, preserve_recent_messages=5
        )
        summary_message = {"role": "user", "content": [{"text": "SUMMARY"}]}
        with patch.object(manager, "_generate_summary", return_value=summary_message):
            manager.reduce_context(agent)

        remaining_texts = [
            b["text"]
            for m in agent.messages
            for b in m.get("content", [])
            if isinstance(b, dict) and "text" in b
        ]
        # All three user messages survive verbatim, alongside the summary.
        assert "hello, what data do we have?" in remaining_texts
        assert "run the 6-stage corridor analysis" in remaining_texts
        assert "looks good, keep going" in remaining_texts
        assert "SUMMARY" in remaining_texts


# ---------------------------------------------------------------------------
# Runtime hook (current-turn message, appended inside strands)
# ---------------------------------------------------------------------------


class TestUserMessagePinningHooks:
    @staticmethod
    def _fire(message: dict) -> None:
        hook = UserMessagePinningHooks()
        registry = MagicMock()
        hook.register_hooks(registry)
        # Extract the registered callback and invoke it with a fake event.
        callback = registry.add_callback.call_args[0][1]
        event = MagicMock()
        event.message = message
        callback(event)

    def test_registers_for_message_added(self) -> None:
        from strands.hooks.events import MessageAddedEvent

        hook = UserMessagePinningHooks()
        registry = MagicMock()
        hook.register_hooks(registry)
        assert registry.add_callback.call_args[0][0] is MessageAddedEvent

    def test_pins_appended_user_text(self) -> None:
        msg = _user_text("current turn task")
        self._fire(msg)
        assert msg["metadata"]["custom"]["pinned"] is True

    def test_ignores_assistant_and_tool_results(self) -> None:
        assistant = _assistant_text("thinking...")
        tool_result = _tool_result("t-9")
        self._fire(assistant)
        self._fire(tool_result)
        assert "metadata" not in assistant
        assert "metadata" not in tool_result


# ---------------------------------------------------------------------------
# Executor wiring
# ---------------------------------------------------------------------------


def _make_request(messages: list[Message]) -> object:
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
        messages=messages,
        routing_session=MagicMock(spec=IModelRoutingSession),
    )


class TestExecutorWiring:
    @pytest.mark.asyncio
    async def test_pinning_hook_registered_on_agent(self) -> None:
        """_create_agent must include UserMessagePinningHooks so the
        current-turn message (appended inside strands) gets pinned."""
        mock_gateway = AsyncMock()
        mock_gateway.search_tools = AsyncMock(return_value=[])
        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=mock_gateway,
            workspace_id="ws-1",
        )
        request = _make_request([Message.user("Hello")])

        with patch(
            "fangorn.entmoot.application.executors.chat.executor.Agent"
        ) as MockAgent:
            instance = MagicMock()
            instance.tool_registry = MagicMock()
            instance.tool_registry.registry = {}
            instance.tool_registry.dynamic_tools = {}
            instance.tool_registry.register_tool = MagicMock()
            MockAgent.return_value = instance

            await executor._create_agent(
                request=request,
                model_selector="test-model",
                system_prompt="test",
                messages=[],
                buffer=AsyncMock(),
            )
            hooks = MockAgent.call_args.kwargs["hooks"]

        assert any(isinstance(h, UserMessagePinningHooks) for h in hooks)

    @pytest.mark.asyncio
    async def test_history_reaches_agent_pinned(self) -> None:
        """_execute must pin the converted history before agent construction:
        capture the messages list _create_agent receives and assert the
        history user message carries the pin while tool carriers don't."""
        mock_gateway = AsyncMock()
        mock_gateway.search_tools = AsyncMock(return_value=[])
        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=mock_gateway,
            workspace_id="ws-1",
        )
        # Three-message transcript: history user turn + assistant reply,
        # then the current-turn message (stripped by _execute; pinned by the
        # hook at append time instead).
        request = _make_request([
            Message.user("history task"),
            Message.assistant("done"),
            Message.user("current turn"),
        ])

        captured: dict = {}

        async def fake_create_agent(
            request, model_selector, system_prompt, messages, buffer
        ):
            captured["messages"] = messages
            raise RuntimeError("stop after capture")

        with patch.object(executor, "_create_agent", side_effect=fake_create_agent):
            buffer = AsyncMock()
            buffer.execute = AsyncMock()
            # Call _execute directly; the RuntimeError is caught by the
            # executor's error handling, which publishes an ErrorEvent.
            await executor._execute(request, buffer)

        history = captured["messages"]
        user_messages = [m for m in history if is_plain_user_text(m)]
        assert user_messages, "expected the history user turn in the converted list"
        assert all(is_pinned(history, history.index(m)) for m in user_messages)
