"""Tests for EventBuffer.initialize() — centralized start-event publishing."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from fangorn.entmoot.application.buffer import EventBuffer
from fangorn.entmoot.domain.models.agent import AgentDefinition, ExecutionMode
from fangorn.entmoot.domain.models.execution_request import (
    AgentExecutionRequest,
    ScriptExecutionRequest,
)
from fangorn.entmoot.domain.models.llm import LLMProvider, ModelRef
from fangorn.heartwood import RequestContext
from fangorn.heartwood.models import Message
from fangorn.heartwood.streaming.events import (
    ResponseEndEvent,
    ResponseStartEvent,
    UserMessageEvent,
)


def _make_context() -> RequestContext:
    return RequestContext(
        workspace_id="ws-1",
        principal_id="user-1",
        auth_token="test-token",
    )


def _make_agent(**overrides) -> AgentDefinition:
    defaults = {
        "id": "test-agent",
        "name": "Test Agent",
        "description": "A test agent",
        "system_prompt": "You are a test.",
        "model_id": "test-model",
        "execution_mode": ExecutionMode.CHAT,
    }
    defaults.update(overrides)
    return AgentDefinition(**defaults)


def _make_buffer() -> tuple[EventBuffer, list]:
    published = []
    store = AsyncMock()
    store.zadd = AsyncMock()
    store.expire = AsyncMock()
    store.zremrangebyrank = AsyncMock()
    store.publish = AsyncMock()

    buffer = EventBuffer(store=store)

    original_publish = buffer.publish

    async def track_publish(event):
        published.append(event)
        await original_publish(event)

    buffer.publish = track_publish
    return buffer, published


class TestAgentRequestInitialize:
    @pytest.mark.asyncio
    async def test_publishes_user_message_and_response_start(self):
        buffer, published = _make_buffer()
        request = AgentExecutionRequest(
            context=_make_context(),
            execution_id="exec-1",
            session_id="chat-1",
            agent=_make_agent(),
            messages=[Message.user("Hello", message_id="msg-1")],
        )

        await buffer.initialize(request)

        assert len(published) == 2
        assert isinstance(published[0], UserMessageEvent)
        assert isinstance(published[1], ResponseStartEvent)

    @pytest.mark.asyncio
    async def test_user_message_has_correct_fields(self):
        buffer, published = _make_buffer()
        request = AgentExecutionRequest(
            context=_make_context(),
            execution_id="exec-1",
            session_id="chat-1",
            agent=_make_agent(model_id="us.anthropic.claude-sonnet-4-6"),
            messages=[
                Message.user("Hello", message_id="msg-1", parent_id="prev-resp-1")
            ],
        )

        await buffer.initialize(request)

        user_event = published[0]
        assert user_event.response_id == "msg-1"
        assert user_event.chat_id == "chat-1"
        assert user_event.parent_id == "prev-resp-1"
        assert user_event.parts == [{"part_kind": "text", "content": "Hello"}]
        assert user_event.model_name == "us.anthropic.claude-sonnet-4-6"
        assert user_event.sequence == 1

    @pytest.mark.asyncio
    async def test_response_start_links_to_user_message(self):
        buffer, published = _make_buffer()
        request = AgentExecutionRequest(
            context=_make_context(),
            execution_id="exec-1",
            session_id="chat-1",
            agent=_make_agent(),
            messages=[Message.user("Hello", message_id="msg-1")],
        )

        await buffer.initialize(request)

        start_event = published[1]
        assert start_event.response_id == "exec-1"
        assert start_event.request_id == "msg-1"
        assert start_event.chat_id == "chat-1"
        assert start_event.task == "chat"
        assert start_event.sequence == 2

    @pytest.mark.asyncio
    async def test_user_message_not_emitted_to_clients(self):
        buffer, published = _make_buffer()
        request = AgentExecutionRequest(
            context=_make_context(),
            execution_id="exec-1",
            session_id="chat-1",
            agent=_make_agent(),
            messages=[Message.user("Hello", message_id="msg-1")],
        )

        await buffer.initialize(request)

        assert published[0].emit is False
        assert published[1].emit is True

    @pytest.mark.asyncio
    async def test_uses_execution_id_as_chat_id_when_no_session(self):
        buffer, published = _make_buffer()
        request = AgentExecutionRequest(
            context=_make_context(),
            execution_id="exec-1",
            agent=_make_agent(),
            messages=[Message.user("Hello", message_id="msg-1")],
        )

        await buffer.initialize(request)

        assert published[0].chat_id == "exec-1"
        assert published[1].chat_id == "exec-1"

    @pytest.mark.asyncio
    async def test_agent_without_messages_publishes_only_start(self):
        buffer, published = _make_buffer()
        request = AgentExecutionRequest(
            context=_make_context(),
            execution_id="exec-1",
            agent=_make_agent(),
            messages=[],
        )

        await buffer.initialize(request)

        assert len(published) == 1
        assert isinstance(published[0], ResponseStartEvent)
        assert published[0].task == "chat"

    @pytest.mark.asyncio
    async def test_sequences_are_monotonic(self):
        buffer, published = _make_buffer()
        request = AgentExecutionRequest(
            context=_make_context(),
            execution_id="exec-1",
            agent=_make_agent(),
            messages=[Message.user("Hello", message_id="msg-1")],
        )

        await buffer.initialize(request)
        assert published[0].sequence < published[1].sequence

    @pytest.mark.asyncio
    async def test_terminal_event_stamps_the_model_that_won_fallback(self):
        store = AsyncMock()
        persistence = AsyncMock()
        buffer = EventBuffer(store=store, persistence=persistence)
        primary = ModelRef(
            provider=LLMProvider.BEDROCK_RUNTIME,
            model_id="primary-model",
            region="us-east-1",
        )
        fallback = ModelRef(
            provider=LLMProvider.BEDROCK_RUNTIME,
            model_id="fallback-model",
            region="us-east-1",
        )
        routing_session = SimpleNamespace(
            candidates=[primary, fallback],
            attempted=[],
            bound_ref=None,
        )
        request = AgentExecutionRequest(
            context=_make_context(),
            execution_id="exec-1",
            session_id="chat-1",
            agent=_make_agent(model_id=""),
            messages=[Message.user("Hello", message_id="msg-1")],
            model_candidates=[primary, fallback],
            routing_session=routing_session,
        )

        published: list = []
        original_publish = buffer.publish

        async def _track(event):
            published.append(event)
            await original_publish(event)

        buffer.publish = _track

        await buffer.initialize(request)

        # agent.model_id="" is the normal policy-routed path, so initialize
        # attributes the start events to candidates[0] (the primary). Assert
        # that here — the reset_mock() below drops these events, and without
        # this a regression advertising an empty model on every policy-routed
        # turn would fail nothing (the terminal assertion covers only fallback).
        user_message = published[0]
        response_start = published[1]
        assert isinstance(user_message, UserMessageEvent)
        assert isinstance(response_start, ResponseStartEvent)
        assert user_message.model_name == "primary-model"
        assert response_start.model_id == "primary-model"

        persistence.reset_mock()
        routing_session.bound_ref = fallback
        await buffer.publish(
            ResponseEndEvent(
                response_id="exec-1",
                status="completed",
                metadata={"final_content": "Fallback answered"},
            )
        )

        terminal = persistence.await_args.args[0]
        assert terminal.metadata["model_id"] == "fallback-model"


def _make_script():
    from fangorn.entmoot.domain.models.script import Script

    return Script(
        id="script-1",
        workspace_id="ws-1",
        name="Test Script",
        code="print('hi')",
        sdk_scopes=["data"],
    )


class TestScriptRequestInitialize:
    @pytest.mark.asyncio
    async def test_publishes_only_response_start(self):
        buffer, published = _make_buffer()
        request = ScriptExecutionRequest(
            context=_make_context(),
            execution_id="exec-script-1",
            script=_make_script(),
        )

        await buffer.initialize(request)

        assert len(published) == 1
        assert isinstance(published[0], ResponseStartEvent)
        assert published[0].task == "script"
        assert published[0].response_id == "exec-script-1"
