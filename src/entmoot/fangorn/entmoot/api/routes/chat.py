"""Chat REST endpoints.

Provides CRUD for chat sessions. A viewer chats, so every route needs ``read``.
A chat is its owner's in the caller's workspace: every route acts on the
caller's own chats, and another user's chat id answers 404, as a missing one
does.
"""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from fangorn.entmoot.domain.models.chat import ChatSession
from fangorn.entmoot.infrastructure.persistence.session_store import (
    PostgresSessionStore,
)
from fangorn.heartwood import RequestContext
from fangorn.warden.client import get_request_context
from fangorn.warden.client.fastapi import require_scope

router = APIRouter(
    prefix="/chat", tags=["chat"], dependencies=[Depends(require_scope("read"))]
)


class CreateChatRequest(BaseModel):
    """Request to create a new chat session."""

    title: str = "New Chat"
    metadata: dict[str, Any] = Field(default_factory=dict)


class UpdateChatRequest(BaseModel):
    """Request to update a chat session."""

    title: str | None = None
    status: str | None = None
    metadata: dict[str, Any] | None = None


class ChatListResponse(BaseModel):
    """Paginated list of chat sessions."""

    chats: list[ChatSession]
    total: int


def _get_session_store(request: Request) -> PostgresSessionStore:
    store = getattr(request.app.state, "session_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="Chat store unavailable")
    return store


@router.post("", status_code=201)
async def create_chat(
    body: CreateChatRequest,
    request: Request,
    context: RequestContext = Depends(get_request_context),
) -> ChatSession:
    """Create a new chat session in the caller's workspace."""
    store = _get_session_store(request)

    session = ChatSession(
        user_id=context.principal_id,
        workspace_id=context.workspace_id,
        title=body.title,
        metadata=body.metadata,
    )
    return await store.create_chat(session)


@router.get("")
async def list_chats(
    request: Request,
    context: RequestContext = Depends(get_request_context),
    status: str = "active",
    limit: int = 50,
    offset: int = 0,
) -> ChatListResponse:
    """List the caller's chat sessions in the caller's workspace."""
    store = _get_session_store(request)

    chats = await store.list_chats(
        user_id=context.principal_id,
        workspace_id=context.workspace_id,
        status=status,
        limit=limit,
        offset=offset,
    )
    return ChatListResponse(chats=chats, total=len(chats))


@router.get("/{chat_id}")
async def get_chat(
    chat_id: str,
    request: Request,
    with_messages: bool = True,
    context: RequestContext = Depends(get_request_context),
) -> ChatSession:
    """Get one of the caller's chat sessions with optional message history."""
    store = _get_session_store(request)
    session = await store.get_chat(
        chat_id, user_id=context.principal_id, workspace_id=context.workspace_id
    )
    if not session:
        raise HTTPException(status_code=404, detail="Chat not found")

    if with_messages:
        session.messages = await store.get_session_messages(chat_id)

    return session


@router.put("/{chat_id}")
async def update_chat(
    chat_id: str,
    body: UpdateChatRequest,
    request: Request,
    context: RequestContext = Depends(get_request_context),
) -> ChatSession:
    """Update one of the caller's chat sessions."""
    store = _get_session_store(request)
    updates = body.model_dump(exclude_none=True)
    session = await store.update_chat(
        chat_id,
        updates,
        user_id=context.principal_id,
        workspace_id=context.workspace_id,
    )
    if not session:
        raise HTTPException(status_code=404, detail="Chat not found")
    return session


@router.delete("/{chat_id}", status_code=204)
async def delete_chat(
    chat_id: str,
    request: Request,
    context: RequestContext = Depends(get_request_context),
) -> None:
    """Soft-delete one of the caller's chat sessions."""
    store = _get_session_store(request)
    deleted = await store.delete_chat(
        chat_id, user_id=context.principal_id, workspace_id=context.workspace_id
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="Chat not found")
