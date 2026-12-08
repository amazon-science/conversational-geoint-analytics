"""Session store protocol for session and message persistence."""

from typing import Protocol

from fangorn.entmoot.domain.models.chat import ChatSession, Message


class ISessionStore(Protocol):
    """Protocol for chat session and message persistence."""

    async def initialize(self) -> None:
        """Initialize the store (create pool, verify schema)."""
        ...

    async def close(self) -> None:
        """Close connections."""
        ...

    async def ensure_session(
        self, chat_id: str, user_id: str, workspace_id: str, title: str = "New Chat"
    ) -> None:
        """Ensure a chat session exists, creating it if needed."""
        ...

    async def create_chat(self, session: ChatSession) -> ChatSession:
        """Create a new chat session."""
        ...

    async def get_chat(
        self, chat_id: str, *, user_id: str, workspace_id: str
    ) -> ChatSession | None:
        """Get a chat session its owner holds in this workspace, or None."""
        ...

    async def claim_chat(
        self, chat_id: str, *, user_id: str, workspace_id: str, title: str
    ) -> bool:
        """Claim ``chat_id`` for the caller if no session has it; whether it's theirs."""
        ...

    async def list_chats(
        self,
        user_id: str,
        workspace_id: str | None = None,
        status: str = "active",
        limit: int = 50,
        offset: int = 0,
    ) -> list[ChatSession]:
        """List chat sessions for a user, optionally filtered by workspace."""
        ...

    async def update_chat(
        self, chat_id: str, updates: dict, *, user_id: str, workspace_id: str
    ) -> ChatSession | None:
        """Update fields (title, status, metadata) of a chat its owner holds."""
        ...

    async def delete_chat(
        self, chat_id: str, *, user_id: str, workspace_id: str
    ) -> bool:
        """Soft-delete (status='deleted') a chat its owner holds."""
        ...

    async def create_message(self, message: Message) -> Message:
        """Create a message with its parts."""
        ...

    async def save_message(self, message: Message) -> Message:
        """Update a message and replace its parts (for response completion)."""
        ...

    async def get_session_messages(
        self, chat_id: str, sort_order: str = "asc"
    ) -> list[Message]:
        """Get all messages for a chat session."""
        ...

    async def get_scoped_request_message(
        self,
        message_id: str,
        *,
        chat_id: str,
        user_id: str,
        workspace_id: str,
    ) -> Message | None:
        """Fetch a request message with ownership validated through its session."""
        ...

    async def get_conversation_path(
        self, chat_id: str, message_id: str
    ) -> list[Message]:
        """Get the conversation path from root to a specific message."""
        ...
