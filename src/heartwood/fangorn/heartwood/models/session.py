"""Session domain models."""

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from fangorn.heartwood.enums import SessionStatus

from .client import ClientInfo
from .messages import Message


class Session(BaseModel):
    """A user session containing conversation history.

    Note: Dataset management is handled by xylem's workspace system,
    not by sessions. Sessions track conversation state only.
    """

    session_id: str = Field(description="Unique session identifier")
    client_info: ClientInfo = Field(description="Information about the client/user")
    status: SessionStatus = Field(
        default=SessionStatus.ACTIVE, description="Current session status"
    )
    messages: list[Message] = Field(
        default_factory=list, description="Conversation message history"
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict, description="Additional session metadata"
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Timestamp when session was created",
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Timestamp when session was last updated",
    )
    last_activity_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Timestamp of last activity in session",
    )

    def add_message(self, message: Message) -> None:
        """Add a message to the session."""
        self.messages.append(message)
        self.last_activity_at = datetime.now(UTC)
        self.updated_at = datetime.now(UTC)
