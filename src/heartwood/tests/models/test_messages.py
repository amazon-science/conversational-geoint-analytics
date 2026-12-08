"""Tests for heartwood message models."""

import pytest

from fangorn.heartwood.enums import MessageRole
from fangorn.heartwood.models import Message


@pytest.fixture
def user_message():
    """Provide a user message."""
    return Message.user("Hello, how are you?")


@pytest.fixture
def assistant_message():
    """Provide an assistant message."""
    return Message.assistant("I'm doing well, thanks!")


class TestMessageCreation:
    """Tests for Message factory methods."""

    def test_user_message_has_correct_role(self, user_message):
        assert user_message.role == MessageRole.USER

    def test_user_message_has_correct_content(self, user_message):
        assert user_message.content == "Hello, how are you?"

    def test_assistant_message_has_correct_role(self, assistant_message):
        assert assistant_message.role == MessageRole.ASSISTANT

    def test_assistant_message_has_correct_content(self, assistant_message):
        assert assistant_message.content == "I'm doing well, thanks!"

    def test_system_message(self):
        msg = Message.system("You are a helpful assistant.")
        assert msg.role == MessageRole.SYSTEM
        assert msg.content == "You are a helpful assistant."

    def test_tool_message(self):
        msg = Message.tool(
            content="result data",
            name="my_tool",
            tool_call_id="tc_123",
        )
        assert msg.role == MessageRole.TOOL
        assert msg.content == "result data"
        assert msg.name == "my_tool"
        assert msg.tool_call_id == "tc_123"

    def test_tool_message_with_dict_content(self):
        msg = Message.tool(
            content={"key": "value"},
            name="my_tool",
            tool_call_id="tc_456",
        )
        assert msg.content == {"key": "value"}

    def test_message_default_fields(self, user_message):
        assert user_message.message_id is None
        assert user_message.name is None
        assert user_message.tool_call_id is None
        assert user_message.tool_calls is None
        assert user_message.metadata == {}
        assert user_message.timestamp is not None

    def test_message_with_metadata(self):
        msg = Message.user("test", metadata={"source": "api"})
        assert msg.metadata == {"source": "api"}

    def test_message_with_message_id(self):
        msg = Message.user("test", message_id="msg-123")
        assert msg.message_id == "msg-123"

    def test_message_with_tool_calls(self):
        tool_calls = [{"id": "tc1", "name": "search", "arguments": {}}]
        msg = Message.assistant("Let me search.", tool_calls=tool_calls)
        assert msg.tool_calls == tool_calls
