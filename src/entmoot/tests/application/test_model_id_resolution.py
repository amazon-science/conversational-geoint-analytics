from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.application.executors.chat.executor import ChatExecutor
from fangorn.entmoot.domain.models.agent import AgentDefinition, ExecutionMode
from fangorn.entmoot.domain.models.agent_context import AgentContext
from fangorn.entmoot.domain.models.execution_request import AgentExecutionRequest
from fangorn.entmoot.domain.models.llm import IModelRoutingSession
from fangorn.heartwood import RequestContext
from fangorn.heartwood.streaming.events import ErrorEvent, ResponseEndEvent


class _StaticAgentContext:
    """An agent context provider that always resolves the same context."""

    def __init__(self, context: AgentContext | None = None) -> None:
        self._context = context or AgentContext()

    async def effective(self, workspace_id: str) -> AgentContext:
        return self._context


def _make_context():
    return RequestContext(
        workspace_id="ws-1",
        principal_id="user-1",
        auth_token="test-token",
        scopes=["workspace:read"],
    )


@pytest.mark.asyncio
async def test_chat_executor_returns_error_for_empty_messages():
    mock_tool_gateway = MagicMock()
    executor = ChatExecutor(
        agent_context=_StaticAgentContext(),
        tool_gateway=mock_tool_gateway,
        workspace_id="ws-1",
    )
    agent = AgentDefinition(
        id="chat",
        name="chat",
        description="Chat agent",
        system_prompt="You are a helpful assistant.",
        model_id="",
        execution_mode=ExecutionMode.CHAT,
    )
    request = AgentExecutionRequest(
        context=_make_context(),
        execution_id="exec-1",
        agent=agent,
        messages=[],
        execution_timeout=30.0,
        # A bound route is resolved before the empty-messages guard; supply a
        # session so resolution succeeds and the guard is what's under test.
        routing_session=MagicMock(spec=IModelRoutingSession),
    )
    mock_buffer = MagicMock()
    mock_buffer.publish = AsyncMock()
    await executor._execute(request, mock_buffer)
    assert mock_buffer.publish.call_count == 2
    calls = mock_buffer.publish.call_args_list
    error_event = calls[0][0][0]
    response_end_event = calls[1][0][0]
    assert isinstance(error_event, ErrorEvent)
    assert error_event.error_type == "InvalidRequest"
    assert error_event.message == "No messages provided"
    assert isinstance(response_end_event, ResponseEndEvent)
    assert response_end_event.status == "error"
    assert response_end_event.metadata.get("error") == "No messages provided"
