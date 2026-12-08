"""Chat domain models.

Defines ChatSession, Message, and MessagePart models for the
user-facing chat agent. These are first-class domain objects in
entmoot, not proxied through fangorn-api.
"""

from datetime import UTC, datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field

from fangorn.entmoot.utils import nanoid
from fangorn.heartwood.models import BoundingBox

_MAX_TITLE_LENGTH = 50


class MessagePartKind(str, Enum):
    """Discriminator for message part types."""

    TEXT = "text"
    IMAGE = "image"
    DOCUMENT = "document"
    TOOL_CALL = "tool-call"
    TOOL_RETURN = "tool-return"
    REASONING = "reasoning"
    CITATION = "citation"
    ERROR = "error"


class MessagePart(BaseModel):
    """Base message part with common fields."""

    part_kind: MessagePartKind
    content: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class TextPart(MessagePart):
    """Plain text content."""

    part_kind: MessagePartKind = MessagePartKind.TEXT
    content: str = ""


class ToolCallPart(MessagePart):
    """Tool invocation."""

    part_kind: MessagePartKind = MessagePartKind.TOOL_CALL
    tool_name: str = ""
    tool_args: dict[str, Any] = Field(default_factory=dict)
    tool_id: str = Field(default_factory=nanoid)


class ToolReturnPart(MessagePart):
    """Tool result."""

    part_kind: MessagePartKind = MessagePartKind.TOOL_RETURN
    tool_name: str = ""
    tool_id: str = ""
    result: Any = None


class ReasoningPart(MessagePart):
    """Reasoning/thinking content."""

    part_kind: MessagePartKind = MessagePartKind.REASONING
    content: str = ""
    signature: str | None = None
    redacted_content: bytes = Field(default=b"")


class DocumentPart(MessagePart):
    """Document reference."""

    part_kind: MessagePartKind = MessagePartKind.DOCUMENT
    file_id: str = ""
    mime_type: str = ""
    pointer: str = ""
    title: str | None = None


class CitationPart(MessagePart):
    """Source citation."""

    part_kind: MessagePartKind = MessagePartKind.CITATION
    document_id: str = ""
    text: str = ""
    page: int | None = None
    section: str | None = None
    citation_id: str | None = None
    reference_number: int | None = None
    document_title: str | None = None
    document_pointer: str | None = None
    dataset_id: str | None = None
    block_id: str | None = None
    bbox: BoundingBox | None = None


class ErrorPart(MessagePart):
    """Error information."""

    part_kind: MessagePartKind = MessagePartKind.ERROR
    error_type: str = "Error"
    error_message: str = ""
    error_details: dict[str, Any] | None = None
    # Machine-readable code from the originating FangornError (heartwood
    # ``ErrorCode``). Persisted so a reload can tell an unrecoverable session
    # from a retryable turn failure, exactly as the live ErrorEvent does —
    # without it the client falls back to generic "try again" copy on refresh.
    error_code: str | None = None


PartType = (
    TextPart
    | ToolCallPart
    | ToolReturnPart
    | ReasoningPart
    | DocumentPart
    | CitationPart
    | ErrorPart
)


class Message(BaseModel):
    """A message in a chat session."""

    message_id: str = Field(default_factory=nanoid)
    chat_id: str = ""
    parent_id: str | None = None
    kind: Literal["request", "response"] = "request"
    parts: list[PartType] = Field(default_factory=list)
    status: str = "complete"
    model_name: str = ""
    usage: dict[str, int] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ChatSession(BaseModel):
    """A chat session scoped to a workspace."""

    chat_id: str = Field(default_factory=nanoid)
    user_id: str = ""
    workspace_id: str = ""
    title: str = "New Chat"
    status: str = "active"
    metadata: dict[str, Any] = Field(default_factory=dict)
    usage: dict[str, Any] = Field(default_factory=dict)
    messages: list[Message] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


def chat_title(text: str) -> str:
    """A chat's title from the text of its first message, cut to fit a list row."""
    text = text.strip()
    if not text:
        return "New Chat"
    if len(text) > _MAX_TITLE_LENGTH:
        return text[:_MAX_TITLE_LENGTH] + "..."
    return text
