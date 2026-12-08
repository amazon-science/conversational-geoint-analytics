"""Tests for Entmoot models."""

from fangorn.entmoot.domain.models.execution import (
    AgentExecutionParams,
)
from fangorn.heartwood.enums import MessageRole
from fangorn.heartwood.models import Message


class TestMessage:
    """Tests for Message model (from Heartwood)."""

    def test_create_user_message(self):
        """Test creating a user message."""
        msg = Message(role=MessageRole.USER, content="Hello")
        assert msg.role == MessageRole.USER
        assert msg.content == "Hello"
        assert msg.tool_call_id is None
        assert msg.tool_calls is None

    def test_create_assistant_message_with_tool_calls(self):
        """Test creating assistant message with tool calls."""
        msg = Message(
            role=MessageRole.ASSISTANT,
            content="Let me search for that.",
            tool_calls=[
                {"id": "tc1", "name": "SearchTools", "arguments": {"query": "test"}}
            ],
        )
        assert msg.role == MessageRole.ASSISTANT
        assert msg.tool_calls is not None
        assert len(msg.tool_calls) == 1

    def test_create_tool_message(self):
        """Test creating a tool result message."""
        msg = Message(
            role=MessageRole.TOOL,
            content={"result": "found 5 items"},
            tool_call_id="tc1",
            name="SearchTools",
        )
        assert msg.role == MessageRole.TOOL
        assert msg.tool_call_id == "tc1"


class TestAgentExecutionParams:
    """Tests for agent execution submission params."""

    def test_agent_execution_params_use_agent_id_for_model_selection(self):
        params = AgentExecutionParams(
            agent_id="chat",
            messages=[{"role": "user", "content": "Hello"}],
        )

        payload = params.model_dump()
        assert payload["agent_id"] == "chat"
        assert "model_id" not in payload
