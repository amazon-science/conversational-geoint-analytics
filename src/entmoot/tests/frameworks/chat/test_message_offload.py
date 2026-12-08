"""Tests for oversized-user-message offloading (issue #583).

Covers the threshold gate, stub content/determinism, byte-exact storage,
turn-rebuild idempotency, fail-open behavior, pin compatibility, and the
executor gating (storage presence, context-manager mode, current-turn text).
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.entmoot.application.executors.chat.executor import ChatExecutor
from fangorn.entmoot.application.executors.chat.message_offload import (
    offload_oversized_user_messages,
)
from fangorn.entmoot.application.executors.chat.pinning import is_plain_user_text
from fangorn.entmoot.domain.models.agent import AgentDefinition
from fangorn.entmoot.domain.models.agent_context import AgentContext
from fangorn.entmoot.domain.models.llm import IModelRoutingSession
from fangorn.entmoot.infrastructure.clients.bedrock_transcript import (
    messages_to_bedrock,
)
from fangorn.heartwood import RequestContext
from fangorn.heartwood.models import Message


# A payload comfortably above any threshold used in these tests
# (~2500 tokens by either estimator).
class _StaticAgentContext:
    """An agent context provider that always resolves the same context."""

    def __init__(self, context: AgentContext | None = None) -> None:
        self._context = context or AgentContext()

    async def effective(self, workspace_id: str) -> AgentContext:
        return self._context


_BIG_TEXT = "find the anomalous vessels in this data: " + "row,data,value\n" * 800
_SMALL_TEXT = "run the corridor analysis"


class _FakeStorage:
    """Session-view fake: content-addressed refs, records stored payloads."""

    def __init__(self) -> None:
        self.stored: dict[str, bytes] = {}

    async def store(
        self, key: str, content: bytes, content_type: str = "text/plain"
    ) -> str:
        ref = f"pg:chat-abc:{hash(content) & 0xFFFFFFFF:08x}"
        self.stored[ref] = content
        return ref

    async def retrieve(self, reference: str) -> tuple[bytes, str]:
        return self.stored[reference], "text/plain"


# ---------------------------------------------------------------------------
# Threshold gate
# ---------------------------------------------------------------------------


class TestThreshold:
    @pytest.mark.asyncio
    async def test_small_message_untouched(self) -> None:
        storage = _FakeStorage()
        messages = [Message.user(_SMALL_TEXT)]
        result, count = await offload_oversized_user_messages(messages, storage, 500)
        assert count == 0
        assert result[0] is messages[0]  # same object, not a copy
        assert storage.stored == {}

    @pytest.mark.asyncio
    async def test_large_message_offloaded(self) -> None:
        storage = _FakeStorage()
        result, count = await offload_oversized_user_messages(
            [Message.user(_BIG_TEXT)], storage, 500
        )
        assert count == 1
        assert len(storage.stored) == 1
        assert _BIG_TEXT not in result[0].content

    @pytest.mark.asyncio
    async def test_threshold_is_strict(self) -> None:
        """A message estimated exactly at the threshold stays inline."""
        storage = _FakeStorage()
        text = "word " * 100
        from fangorn.entmoot.infrastructure.observability.toolconfig import (
            estimate_tokens,
        )

        exact = estimate_tokens(text)
        result, count = await offload_oversized_user_messages(
            [Message.user(text)], storage, exact
        )
        assert count == 0
        assert result[0].content == text

    @pytest.mark.asyncio
    async def test_non_user_and_non_string_untouched(self) -> None:
        storage = _FakeStorage()
        assistant = Message.assistant(_BIG_TEXT)
        structured = Message.user(_SMALL_TEXT).model_copy(
            update={"content": {"key": "x" * 50_000}}
        )
        result, count = await offload_oversized_user_messages(
            [assistant, structured], storage, 500
        )
        assert count == 0
        assert result == [assistant, structured]


# ---------------------------------------------------------------------------
# Stub contract
# ---------------------------------------------------------------------------


class TestStub:
    @pytest.mark.asyncio
    async def test_stub_contains_reference_and_previews(self) -> None:
        storage = _FakeStorage()
        result, _ = await offload_oversized_user_messages(
            [Message.user(_BIG_TEXT)], storage, 500
        )
        stub = result[0].content
        ref = next(iter(storage.stored))
        assert ref in stub
        assert "retrieve_offloaded_content" in stub
        assert "pattern" in stub  # steers the model toward grep-style access
        # Head preview: the opening of the message (where intent lives).
        assert stub.count("find the anomalous vessels") >= 1
        # Tail preview marker present.
        assert "--- end of message ---" in stub

    @pytest.mark.asyncio
    async def test_stub_is_deterministic(self) -> None:
        """Same input must produce an identical stub on every turn rebuild."""
        s1, s2 = _FakeStorage(), _FakeStorage()
        r1, _ = await offload_oversized_user_messages(
            [Message.user(_BIG_TEXT)], s1, 500
        )
        r2, _ = await offload_oversized_user_messages(
            [Message.user(_BIG_TEXT)], s2, 500
        )
        assert r1[0].content == r2[0].content

    @pytest.mark.asyncio
    async def test_stub_is_bounded(self) -> None:
        """The stub must be far smaller than the original (head 1000 + tail
        500 tokens + boilerplate)."""
        from fangorn.entmoot.infrastructure.observability.toolconfig import (
            estimate_tokens,
        )

        storage = _FakeStorage()
        huge = "data " * 50_000  # ~50k tokens
        result, _ = await offload_oversized_user_messages(
            [Message.user(huge)], storage, 4_000
        )
        assert estimate_tokens(result[0].content) < 2_500


# ---------------------------------------------------------------------------
# Losslessness and idempotency
# ---------------------------------------------------------------------------


class TestLosslessness:
    @pytest.mark.asyncio
    async def test_stored_bytes_are_exact_original(self) -> None:
        storage = _FakeStorage()
        text = "unicode paste 日本語 🚀 " + "row value\n" * 2_000
        _, count = await offload_oversized_user_messages(
            [Message.user(text)], storage, 500
        )
        assert count == 1
        stored = next(iter(storage.stored.values()))
        assert stored.decode("utf-8") == text

    @pytest.mark.asyncio
    async def test_idempotent_across_turn_rebuilds(self) -> None:
        """Resending the transcript re-offloads to the same ref with the
        same stub — one stored payload, stable conversation."""
        storage = _FakeStorage()
        r1, _ = await offload_oversized_user_messages(
            [Message.user(_BIG_TEXT)], storage, 500
        )
        r2, _ = await offload_oversized_user_messages(
            [Message.user(_BIG_TEXT)], storage, 500
        )
        assert len(storage.stored) == 1
        assert r1[0].content == r2[0].content

    @pytest.mark.asyncio
    async def test_request_messages_not_mutated(self) -> None:
        storage = _FakeStorage()
        original = Message.user(_BIG_TEXT)
        await offload_oversized_user_messages([original], storage, 500)
        assert original.content == _BIG_TEXT


# ---------------------------------------------------------------------------
# Failure handling
# ---------------------------------------------------------------------------


class TestFailOpen:
    @pytest.mark.asyncio
    async def test_storage_failure_keeps_message_inline(self) -> None:
        storage = MagicMock()
        storage.store = AsyncMock(side_effect=ConnectionError("db down"))
        original = Message.user(_BIG_TEXT)
        result, count = await offload_oversized_user_messages([original], storage, 500)
        assert count == 0
        assert result[0].content == _BIG_TEXT


# ---------------------------------------------------------------------------
# Pin compatibility
# ---------------------------------------------------------------------------


class TestPinCompatibility:
    @pytest.mark.asyncio
    async def test_stub_converts_to_pinnable_bedrock_message(self) -> None:
        """The stub must remain plain user text after conversion so the
        step-2 pinning path protects it."""
        storage = _FakeStorage()
        result, _ = await offload_oversized_user_messages(
            [Message.user(_BIG_TEXT)], storage, 500
        )
        bedrock = messages_to_bedrock(result)
        assert len(bedrock) == 1
        assert is_plain_user_text(bedrock[0])


# ---------------------------------------------------------------------------
# Executor gating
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


def _make_offload_storage(fake: _FakeStorage) -> MagicMock:
    storage = MagicMock()
    storage.for_session = MagicMock(return_value=fake)
    return storage


class TestExecutorGating:
    """Verify _execute applies offloading only when storage + facade align.

    Captures what reaches _create_agent (history) and the adapter (current
    turn) by patching both; a raised sentinel stops execution after capture.
    """

    @staticmethod
    def _executor(**kwargs) -> ChatExecutor:
        gateway = AsyncMock()
        gateway.search_tools = AsyncMock(return_value=[])
        return ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=gateway,
            workspace_id="ws-1",
            user_message_offload_tokens=500,
            **kwargs,
        )

    async def _run_and_capture(self, executor: ChatExecutor, request) -> dict:
        captured: dict = {}

        async def fake_create_agent(
            request, model_selector, system_prompt, messages, buffer
        ):
            captured["history"] = messages
            raise RuntimeError("stop after capture")

        with patch.object(executor, "_create_agent", side_effect=fake_create_agent):
            await executor._execute(request, AsyncMock())
        return captured

    @pytest.mark.asyncio
    async def test_agentic_with_storage_offloads_history(self) -> None:
        fake = _FakeStorage()
        executor = self._executor(offload_storage=_make_offload_storage(fake))
        request = _make_request([
            Message.user(_BIG_TEXT),
            Message.assistant("ok"),
            Message.user("go"),
        ])

        captured = await self._run_and_capture(executor, request)

        assert len(fake.stored) == 1
        history_texts = [
            b["text"]
            for m in captured["history"]
            for b in m.get("content", [])
            if "text" in b
        ]
        assert not any(_BIG_TEXT in t for t in history_texts)
        assert any("retrieve_offloaded_content" in t for t in history_texts)

    @pytest.mark.asyncio
    async def test_no_storage_keeps_message_inline(self) -> None:
        executor = self._executor()  # offload_storage=None
        request = _make_request([Message.user(_BIG_TEXT), Message.user("go")])

        captured = await self._run_and_capture(executor, request)

        history_texts = [
            b["text"]
            for m in captured["history"]
            for b in m.get("content", [])
            if "text" in b
        ]
        assert any(_BIG_TEXT in t for t in history_texts)

    @pytest.mark.asyncio
    async def test_current_turn_jumbo_becomes_stub_user_text(self) -> None:
        """The text handed to the adapter for the current turn must be the
        stub, not the original paste."""
        fake = _FakeStorage()
        executor = self._executor(offload_storage=_make_offload_storage(fake))
        request = _make_request([Message.user(_BIG_TEXT)])

        captured: dict = {}

        async def fake_create_agent(
            request, model_selector, system_prompt, messages, buffer
        ):
            captured["history"] = messages
            return MagicMock(), MagicMock(), lambda: None

        def fake_stream(agent, user_text, session_id, response_id):
            captured["user_text"] = user_text
            raise RuntimeError("stop after capture")

        with (
            patch.object(executor, "_create_agent", side_effect=fake_create_agent),
            patch(
                "fangorn.entmoot.application.executors.strands_adapter.stream_agent_response",
                side_effect=fake_stream,
            ),
        ):
            await executor._execute(request, AsyncMock())

        assert "user_text" in captured
        assert _BIG_TEXT not in captured["user_text"]
        assert "retrieve_offloaded_content" in captured["user_text"]


# ---------------------------------------------------------------------------
# Factory wiring
# ---------------------------------------------------------------------------


class TestFactoryWiring:
    def test_factory_wires_offload_threshold(self) -> None:
        from fangorn.entmoot.application.executors.factory import create_executor
        from fangorn.entmoot.config import EntmootConfig
        from fangorn.entmoot.domain.models.agent import ExecutionMode

        config = EntmootConfig()
        executor = create_executor(
            mode=ExecutionMode.CHAT,
            tool_gateway=MagicMock(),
            config=config,
            llm_model_factory=MagicMock(),
        )
        assert (
            executor._user_message_offload_tokens
            == config.chat_user_message_offload_tokens
        )
