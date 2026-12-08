"""Message domain models."""

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from fangorn.heartwood.enums import MessageRole


class Message(BaseModel):
    """A message in a conversation."""

    role: MessageRole = Field(
        description="Message role (user, assistant, system, tool)"
    )
    content: str | dict[str, Any] = Field(
        description="Message content (text or structured data)"
    )
    message_id: str | None = Field(
        default=None, description="Optional unique message identifier"
    )
    parent_id: str | None = Field(
        default=None, description="Parent message ID for conversation tree linkage"
    )
    name: str | None = Field(
        default=None, description="Optional name (for tool messages)"
    )
    tool_call_id: str | None = Field(
        default=None, description="Tool call ID for tool response messages"
    )
    tool_calls: list[dict[str, Any]] | None = Field(
        default=None, description="Tool calls made by assistant"
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict, description="Additional message metadata"
    )
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(UTC), description="Message timestamp"
    )

    @classmethod
    def user(cls, content: str, **kwargs: Any) -> "Message":
        """Create a user message."""
        return cls(role=MessageRole.USER, content=content, **kwargs)

    @classmethod
    def assistant(cls, content: str, **kwargs: Any) -> "Message":
        """Create an assistant message."""
        return cls(role=MessageRole.ASSISTANT, content=content, **kwargs)

    @classmethod
    def system(cls, content: str, **kwargs: Any) -> "Message":
        """Create a system message."""
        return cls(role=MessageRole.SYSTEM, content=content, **kwargs)

    @classmethod
    def tool(
        cls, content: str | dict[str, Any], name: str, tool_call_id: str, **kwargs: Any
    ) -> "Message":
        """Create a tool response message."""
        return cls(
            role=MessageRole.TOOL,
            content=content,
            name=name,
            tool_call_id=tool_call_id,
            **kwargs,
        )
