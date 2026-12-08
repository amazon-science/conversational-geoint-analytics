"""Tests for context overflow graceful degradation.

Validates that the ChatExecutor hands off to Strands' composed context-manager
facade ("agentic"/"auto") and that context degradation is observable via
logging.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from fangorn.entmoot.application.executors.chat.context_hooks import (
    ContextDegradationHooks,
    _classify,
    _content_text,
)
from fangorn.entmoot.application.executors.chat.executor import ChatExecutor
from fangorn.entmoot.domain.models.agent import AgentDefinition
from fangorn.entmoot.domain.models.agent_context import AgentContext
from fangorn.entmoot.domain.models.llm import IModelRoutingSession
from fangorn.entmoot.domain.models.skill import Skill, SkillOrigin
from fangorn.heartwood import RequestContext
from fangorn.heartwood.models import Message
from fangorn.heartwood.streaming.events import (
    ContentEvent,
    ResponseEndEvent,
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


def _sandbox_factory_stub() -> MagicMock:
    """sandbox_factory stub whose budget_exhausted() is a real False, so the
    executor's #611 hard-stop check doesn't break the stream on a truthy mock.
    ``snapshot_session_namespace`` is awaited in the executor's finally (#701)."""
    factory = MagicMock()
    factory.budget_exhausted.return_value = False
    factory.snapshot_session_namespace = AsyncMock()
    return factory


def _make_request():
    """Build an AgentExecutionRequest for testing."""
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
        routing_session=MagicMock(spec=IModelRoutingSession),
    )


@pytest.fixture
def mock_buffer():
    """Mock EventBuffer."""
    buffer = AsyncMock()
    buffer._published_events = []

    from fangorn.entmoot.application.buffer import EventBuffer as RealBuffer

    buffer.execute = RealBuffer.execute.__get__(buffer, type(buffer))

    async def _track_publish(event):
        buffer._published_events.append(event)

    buffer.publish = AsyncMock(side_effect=_track_publish)
    return buffer


def _fake_stream(*events):
    """Create a fake async generator that yields events."""

    async def stream(*_args, **_kwargs):
        for e in events:
            yield e

    return stream


class TestConversationManagerConfiguration:
    """Verify ChatExecutor wires context management correctly."""

    @pytest.mark.asyncio
    async def test_default_uses_agentic_context_manager(self):
        """By default (context_manager='agentic', the 4-way A/B winner) the
        executor delegates to Strands' model-driven strategy — it passes
        context_manager='agentic' and does NOT build its own explicit
        conversation manager."""
        mock_gateway = AsyncMock()
        mock_gateway.search_tools = AsyncMock(return_value=[])

        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=mock_gateway,
            workspace_id="ws-1",
        )

        request = _make_request()

        with patch(
            "fangorn.entmoot.application.executors.chat.executor.Agent"
        ) as MockAgent:
            mock_agent_instance = MagicMock()
            mock_agent_instance.tool_registry = MagicMock()
            mock_agent_instance.tool_registry.registry = {}
            mock_agent_instance.tool_registry.dynamic_tools = {}
            mock_agent_instance.tool_registry.register_tool = MagicMock()
            MockAgent.return_value = mock_agent_instance

            await executor._create_agent(
                request=request,
                model_selector="test-model",
                system_prompt="test",
                messages=[],
                buffer=AsyncMock(),
            )

            captured_kwargs = MockAgent.call_args.kwargs

        # agentic path: no explicit conversation_manager, context_manager="agentic"
        assert captured_kwargs.get("context_manager") == "agentic"
        assert "conversation_manager" not in captured_kwargs
        hooks = captured_kwargs["hooks"]
        assert any(isinstance(h, ContextDegradationHooks) for h in hooks)

    @pytest.mark.asyncio
    async def test_auto_mode_passes_facade_without_conversation_manager(self):
        """context_manager='auto' delegates to Strands' composed strategy — it
        passes context_manager='auto' and builds no explicit conversation
        manager (Strands supplies Summarizing + Offloader)."""
        mock_gateway = AsyncMock()
        mock_gateway.search_tools = AsyncMock(return_value=[])

        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=mock_gateway,
            workspace_id="ws-1",
            context_manager="auto",
        )

        request = _make_request()

        with patch(
            "fangorn.entmoot.application.executors.chat.executor.Agent"
        ) as MockAgent:
            mock_agent_instance = MagicMock()
            mock_agent_instance.tool_registry = MagicMock()
            mock_agent_instance.tool_registry.registry = {}
            mock_agent_instance.tool_registry.dynamic_tools = {}
            mock_agent_instance.tool_registry.register_tool = MagicMock()
            MockAgent.return_value = mock_agent_instance

            await executor._create_agent(
                request=request,
                model_selector="test-model",
                system_prompt="test",
                messages=[],
                buffer=AsyncMock(),
            )

            captured_kwargs = MockAgent.call_args.kwargs

        assert captured_kwargs.get("context_manager") == "auto"
        assert "conversation_manager" not in captured_kwargs

    @pytest.mark.asyncio
    async def test_debug_mode_includes_model_io_hooks(self):
        """When debug=True, ModelIOLoggingHooks is appended alongside degradation hook."""
        from fangorn.entmoot.application.executors.chat.hooks import ModelIOLoggingHooks

        mock_gateway = AsyncMock()
        mock_gateway.search_tools = AsyncMock(return_value=[])

        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=mock_gateway,
            workspace_id="ws-1",
            debug=True,
        )

        request = _make_request()

        with patch(
            "fangorn.entmoot.application.executors.chat.executor.Agent"
        ) as MockAgent:
            mock_agent_instance = MagicMock()
            mock_agent_instance.tool_registry = MagicMock()
            mock_agent_instance.tool_registry.registry = {}
            mock_agent_instance.tool_registry.dynamic_tools = {}
            mock_agent_instance.tool_registry.register_tool = MagicMock()
            MockAgent.return_value = mock_agent_instance

            await executor._create_agent(
                request=request,
                model_selector="test-model",
                system_prompt="test",
                messages=[],
                buffer=AsyncMock(),
            )

            hooks = MockAgent.call_args.kwargs["hooks"]

        assert any(isinstance(h, ContextDegradationHooks) for h in hooks)
        assert any(isinstance(h, ModelIOLoggingHooks) for h in hooks)

    @pytest.mark.asyncio
    async def test_no_model_io_hooks_when_debug_false(self):
        """When debug=False, only ContextDegradationHooks is present."""
        from fangorn.entmoot.application.executors.chat.hooks import ModelIOLoggingHooks

        mock_gateway = AsyncMock()
        mock_gateway.search_tools = AsyncMock(return_value=[])

        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=mock_gateway,
            workspace_id="ws-1",
            debug=False,
        )

        request = _make_request()

        with patch(
            "fangorn.entmoot.application.executors.chat.executor.Agent"
        ) as MockAgent:
            mock_agent_instance = MagicMock()
            mock_agent_instance.tool_registry = MagicMock()
            mock_agent_instance.tool_registry.registry = {}
            mock_agent_instance.tool_registry.dynamic_tools = {}
            mock_agent_instance.tool_registry.register_tool = MagicMock()
            MockAgent.return_value = mock_agent_instance

            await executor._create_agent(
                request=request,
                model_selector="test-model",
                system_prompt="test",
                messages=[],
                buffer=AsyncMock(),
            )

            hooks = MockAgent.call_args.kwargs["hooks"]

        assert any(isinstance(h, ContextDegradationHooks) for h in hooks)
        assert not any(isinstance(h, ModelIOLoggingHooks) for h in hooks)


class TestContextDegradationHooks:
    """Verify the observability hook logs on degradation."""

    def test_logs_when_messages_trimmed(self):
        """Hook emits WARNING when conversation_manager has removed messages."""
        hook = ContextDegradationHooks()

        mock_agent = MagicMock()
        mock_agent.conversation_manager = MagicMock()
        mock_agent.conversation_manager.removed_message_count = 5
        mock_agent.messages = [{"role": "user", "content": [{"text": "hi"}]}] * 10

        event = MagicMock()
        event.agent = mock_agent
        event.projected_input_tokens = 120000

        with patch(
            "fangorn.entmoot.application.executors.chat.context_hooks.logger"
        ) as mock_logger:
            hook._on_before_model_call(event)

        mock_logger.warning.assert_called_once()
        call_args = mock_logger.warning.call_args[0][0]
        assert "[ContextDegradation]" in call_args
        assert "5 messages trimmed" in call_args

        mock_logger.info.assert_called_once()
        info_args = mock_logger.info.call_args[0][0]
        assert "120000" in info_args

    def test_no_log_when_no_trimming(self):
        """Hook stays silent when no messages have been removed."""
        hook = ContextDegradationHooks()

        mock_agent = MagicMock()
        mock_agent.conversation_manager = MagicMock()
        mock_agent.conversation_manager.removed_message_count = 0
        mock_agent.messages = [{"role": "user", "content": [{"text": "hi"}]}] * 3

        event = MagicMock()
        event.agent = mock_agent
        event.projected_input_tokens = 5000

        with patch(
            "fangorn.entmoot.application.executors.chat.context_hooks.logger"
        ) as mock_logger:
            hook._on_before_model_call(event)

        mock_logger.warning.assert_not_called()

    def test_tracks_delta_across_calls(self):
        """Hook reports incremental delta, not total each time."""
        hook = ContextDegradationHooks()

        mock_agent = MagicMock()
        mock_agent.conversation_manager = MagicMock()
        mock_agent.messages = [{"role": "user", "content": [{"text": "hi"}]}] * 5

        event = MagicMock()
        event.agent = mock_agent
        event.projected_input_tokens = None

        with patch(
            "fangorn.entmoot.application.executors.chat.context_hooks.logger"
        ) as mock_logger:
            # First trim: 3 messages removed
            mock_agent.conversation_manager.removed_message_count = 3
            hook._on_before_model_call(event)
            assert "3 messages trimmed" in mock_logger.warning.call_args[0][0]

            mock_logger.reset_mock()

            # Second trim: 2 more removed (total 5)
            mock_agent.conversation_manager.removed_message_count = 5
            hook._on_before_model_call(event)
            assert "2 messages trimmed" in mock_logger.warning.call_args[0][0]

    def test_getattr_guards_missing_attributes(self):
        """Hook handles missing attributes gracefully via getattr."""
        hook = ContextDegradationHooks()

        mock_agent = MagicMock()
        mock_agent.conversation_manager = MagicMock(spec=[])

        event = MagicMock(spec=[])
        event.agent = mock_agent

        with patch(
            "fangorn.entmoot.application.executors.chat.context_hooks.logger"
        ) as mock_logger:
            hook._on_before_model_call(event)

        mock_logger.warning.assert_not_called()


class TestShortSessionUnaffected:
    """Verify normal sessions work identically with conversation manager."""

    @pytest.mark.asyncio
    async def test_short_session_completes_normally(self, mock_buffer):
        """A 2-message session completes without triggering degradation."""
        mock_gateway = AsyncMock()
        mock_gateway.search_tools = AsyncMock(return_value=[])

        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=mock_gateway,
            workspace_id="ws-1",
        )

        request = _make_request()
        events = [
            ContentEvent(response_id="resp-xyz", sequence=1, content="Hello!"),
            ResponseEndEvent(
                response_id="resp-xyz", sequence=2, status="completed", metadata={}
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
                    _sandbox_factory_stub(),
                    lambda: None,
                ),
            ),
        ):
            await executor.run(request, mock_buffer)

        end_events = [
            e for e in mock_buffer._published_events if isinstance(e, ResponseEndEvent)
        ]
        assert len(end_events) == 1
        assert end_events[0].status == "completed"


class TestOffloaderWiring:
    """Verify ChatExecutor backs the ContextOffloader with durable storage.

    When an IOffloadStorage is injected, the executor must pass its OWN
    ContextOffloader (bound to a session-scoped storage view) in ``plugins``
    so the strands facade does NOT auto-compose an InMemoryStorage one —
    strands only appends its default offloader when no ContextOffloader is
    present in the plugins list (isinstance check in _resolve_context_manager).

    The thresholds must mirror the facade's own (agentic=8000, auto=1500,
    preview=750): we change WHERE payloads are stored, never WHEN.
    """

    @staticmethod
    def _make_offload_storage() -> MagicMock:
        """Fake PostgresOffloadStorage: for_session returns a recognizable view.

        The view must satisfy the strands Storage protocol structurally
        (async store/retrieve) for ContextOffloader to accept it.
        """
        storage = MagicMock()

        def _for_session(session_id: str):
            view = MagicMock()
            view.session_id = session_id
            view.store = AsyncMock(return_value=f"pg:{session_id}:deadbeef")
            view.retrieve = AsyncMock(return_value=(b"payload", "text/plain"))
            return view

        storage.for_session = MagicMock(side_effect=_for_session)
        return storage

    async def _create_agent_and_capture(
        self, executor: ChatExecutor, request=None
    ) -> dict:
        """Run _create_agent with a mocked Agent; return captured kwargs."""
        request = request or _make_request()
        with patch(
            "fangorn.entmoot.application.executors.chat.executor.Agent"
        ) as MockAgent:
            mock_agent_instance = MagicMock()
            mock_agent_instance.tool_registry = MagicMock()
            mock_agent_instance.tool_registry.registry = {}
            mock_agent_instance.tool_registry.dynamic_tools = {}
            mock_agent_instance.tool_registry.register_tool = MagicMock()
            MockAgent.return_value = mock_agent_instance

            await executor._create_agent(
                request=request,
                model_selector="test-model",
                system_prompt="test",
                messages=[],
                buffer=AsyncMock(),
            )
            return MockAgent.call_args.kwargs

    @staticmethod
    def _find_offloaders(captured_kwargs: dict) -> list:
        from strands.vended_plugins.context_offloader import ContextOffloader

        plugins = captured_kwargs.get("plugins") or []
        return [p for p in plugins if isinstance(p, ContextOffloader)]

    @pytest.mark.asyncio
    async def test_agentic_with_storage_wires_durable_offloader(self):
        """agentic + storage: exactly one ContextOffloader in plugins, bound
        to a session view for the request's session_id, with the agentic
        thresholds (8000/750)."""
        mock_gateway = AsyncMock()
        mock_gateway.search_tools = AsyncMock(return_value=[])
        storage = self._make_offload_storage()

        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=mock_gateway,
            workspace_id="ws-1",
            offload_storage=storage,
        )

        captured = await self._create_agent_and_capture(executor)

        # Facade string still passed: strands composes the conversation
        # manager; only the offloader is pre-empted.
        assert captured.get("context_manager") == "agentic"

        offloaders = self._find_offloaders(captured)
        assert len(offloaders) == 1
        offloader = offloaders[0]
        # Session binding: _make_request sets session_id="chat-abc".
        storage.for_session.assert_called_once_with("chat-abc")
        assert offloader._storage.session_id == "chat-abc"
        # Thresholds mirror the strands agentic facade, NOT the plugin's own
        # defaults (2500/1000) — drift here would change offload behavior.
        assert offloader._max_result_tokens == 8_000
        assert offloader._preview_tokens == 750

    @pytest.mark.asyncio
    async def test_auto_with_storage_uses_auto_thresholds(self):
        """auto + storage: same wiring, auto thresholds (1500/750)."""
        mock_gateway = AsyncMock()
        mock_gateway.search_tools = AsyncMock(return_value=[])
        storage = self._make_offload_storage()

        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=mock_gateway,
            workspace_id="ws-1",
            context_manager="auto",
            offload_storage=storage,
        )

        captured = await self._create_agent_and_capture(executor)

        assert captured.get("context_manager") == "auto"
        offloaders = self._find_offloaders(captured)
        assert len(offloaders) == 1
        assert offloaders[0]._max_result_tokens == 1_500
        assert offloaders[0]._preview_tokens == 750

    @pytest.mark.asyncio
    async def test_agentic_without_storage_leaves_facade_default(self):
        """No storage injected: no offloader in plugins — the facade composes
        its in-memory one (unchanged pre-#583 behavior, no-store path)."""
        mock_gateway = AsyncMock()
        mock_gateway.search_tools = AsyncMock(return_value=[])

        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=mock_gateway,
            workspace_id="ws-1",
        )

        captured = await self._create_agent_and_capture(executor)

        assert captured.get("context_manager") == "agentic"
        assert self._find_offloaders(captured) == []

    @pytest.mark.asyncio
    async def test_sessionless_request_binds_to_execution_id(self):
        """session_id=None: the view binds to execution_id so sessionless
        jobs still get durable offloading (refs scoped by execution)."""
        mock_gateway = AsyncMock()
        mock_gateway.search_tools = AsyncMock(return_value=[])
        storage = self._make_offload_storage()

        executor = ChatExecutor(
            agent_context=_StaticAgentContext(),
            tool_gateway=mock_gateway,
            workspace_id="ws-1",
            offload_storage=storage,
        )

        request = _make_request()
        request = request.model_copy(update={"session_id": None})

        await self._create_agent_and_capture(executor, request=request)

        # Falls back to request.execution_id ("resp-xyz" in _make_request).
        storage.for_session.assert_called_once_with("resp-xyz")

    @pytest.mark.asyncio
    async def test_skills_plugin_preserved_alongside_offloader(self):
        """The offloader is APPENDED to plugins — it must not displace the
        skills plugin that carries on-demand playbooks."""
        mock_gateway = AsyncMock()
        mock_gateway.search_tools = AsyncMock(return_value=[])
        storage = self._make_offload_storage()
        probe = _stored(name="probe", description="d", instructions="i")

        executor = ChatExecutor(
            agent_context=_StaticAgentContext(AgentContext(skills=(probe,))),
            tool_gateway=mock_gateway,
            workspace_id="ws-1",
            offload_storage=storage,
        )

        captured = await self._create_agent_and_capture(executor)

        plugins = captured.get("plugins") or []
        offloaders = self._find_offloaders(captured)
        # Skills plugin (whatever build_chat_skills_plugin produced) + offloader.
        assert len(offloaders) == 1
        assert len(plugins) >= 2


class _Msg:
    """Minimal attribute-style Strands message (role + content)."""

    def __init__(self, role, content):
        self.role = role
        self.content = content


class TestClassify:
    """`_classify` buckets a message by role AND by tool-block shape, under both
    hyphen (`toolUse`) and underscore (`tool_use`) keys, dict- or attr-style —
    the composition breakdown mis-attributes tokens if any branch regresses."""

    def test_user_text(self):
        assert _classify(_Msg("user", "hi")) == "user"
        assert _classify({"role": "user", "content": "hi"}) == "user"

    def test_assistant_text(self):
        assert _classify(_Msg("assistant", "answer")) == "assistant_text"
        assert _classify({"role": "assistant", "content": "answer"}) == "assistant_text"

    def test_tool_use_block_camel_case(self):
        msg = _Msg("assistant", [{"toolUse": {"name": "x", "input": {}}}])
        assert _classify(msg) == "assistant_tool_use"

    def test_tool_use_block_snake_case(self):
        msg = {"role": "assistant", "content": [{"tool_use": {"name": "x"}}]}
        assert _classify(msg) == "assistant_tool_use"

    def test_tool_result_block_camel_case(self):
        # A tool_result rides on a role="user" message, but the block shape wins.
        msg = _Msg("user", [{"toolResult": {"content": []}}])
        assert _classify(msg) == "tool_result"

    def test_tool_result_block_snake_case(self):
        msg = {"role": "user", "content": [{"tool_result": {"content": []}}]}
        assert _classify(msg) == "tool_result"

    def test_tool_result_wins_over_role(self):
        # Even on an assistant message, a toolResult block classifies as result.
        msg = _Msg("assistant", [{"toolResult": {"content": []}}])
        assert _classify(msg) == "tool_result"

    def test_unknown_role_labelled(self):
        assert _classify(_Msg("system", "x")) == "other:system"
        assert _classify(_Msg(None, None)) == "other:None"

    def test_plain_text_block_is_not_a_tool(self):
        # A text-only block list on an assistant is assistant_text, not tool_use.
        msg = _Msg("assistant", [{"text": "just words"}])
        assert _classify(msg) == "assistant_text"


class TestContentText:
    """`_content_text` flattens str vs typed-block-list content for token
    estimation — text blocks pass through, non-text blocks serialize to JSON so
    tool args/results count as the real tokens they are."""

    def test_plain_string_passthrough(self):
        assert _content_text("hello world") == "hello world"

    def test_text_block_list_joined(self):
        out = _content_text([{"text": "a"}, {"text": "b"}])
        assert out == "a\nb"

    def test_tool_block_serialized_to_json(self):
        out = _content_text([{"toolUse": {"name": "sql", "input": {"q": 1}}}])
        # Serialized (not dropped): the tool args are real prompt tokens.
        assert "toolUse" in out and "sql" in out

    def test_mixed_text_and_tool_blocks(self):
        out = _content_text([{"text": "note"}, {"toolResult": {"content": []}}])
        assert "note" in out
        assert "toolResult" in out

    def test_non_string_non_list_serialized(self):
        # A dict content (not the typed-block list) still yields JSON, not a throw.
        out = _content_text({"role": "user"})
        assert "role" in out

    def test_multi_key_text_block_serialized_not_unwrapped(self):
        # Only a SINGLE-key {"text": ...} block unwraps; a text block carrying
        # extra keys is serialized whole (its other keys are real tokens too).
        out = _content_text([{"text": "hi", "cache": True}])
        assert "cache" in out


def test_input_warn_threshold_derives_from_model_window():
    """The default warn threshold is the configured fraction of the model window.

    Re-derives it from the same config fields the code reads, so a wrong factor
    or a read of the wrong field fails here instead of passing silently.
    """
    from fangorn.entmoot.config import EntmootConfig

    config = EntmootConfig()
    hooks = ContextDegradationHooks()
    assert hooks._input_warn_tokens == int(
        config.model_context_window * config.context_input_warn_window_fraction
    )


def test_oversized_projected_input_warns_once(monkeypatch):
    """#771: a near-limit projected input emits exactly one WARN, so the
    oversized turn is greppable before it can collapse."""
    import fangorn.entmoot.application.executors.chat.context_hooks as ch

    hooks = ContextDegradationHooks(input_warn_tokens=100)
    agent = MagicMock()
    agent.messages = [1, 2, 3]
    agent.conversation_manager = MagicMock(removed_message_count=0)
    event = MagicMock(agent=agent, projected_input_tokens=250)

    warnings: list[str] = []
    monkeypatch.setattr(ch.logger, "warning", lambda msg, *a, **k: warnings.append(msg))

    hooks._on_before_model_call(event)
    hooks._on_before_model_call(event)  # already warned — must not repeat

    peak = [w for w in warnings if "oversized-turn collapse" in w]
    assert len(peak) == 1


def test_below_threshold_projected_input_does_not_warn(monkeypatch):
    """The normal-turn direction: projected input under the threshold does not
    warn, so a regression that fired on every model call is caught too."""
    import fangorn.entmoot.application.executors.chat.context_hooks as ch

    hooks = ContextDegradationHooks(input_warn_tokens=100)
    agent = MagicMock()
    agent.messages = [1, 2, 3]
    agent.conversation_manager = MagicMock(removed_message_count=0)
    event = MagicMock(agent=agent, projected_input_tokens=99)

    warnings: list[str] = []
    monkeypatch.setattr(ch.logger, "warning", lambda msg, *a, **k: warnings.append(msg))

    hooks._on_before_model_call(event)

    assert not [w for w in warnings if "oversized-turn collapse" in w]
