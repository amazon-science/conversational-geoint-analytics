"""Tests for scoped regenerate-request validation at submit time (#614).

Validates ``_validate_regenerate_request`` in the execute route: the
referenced message must belong to the submitted chat, the current workspace
and principal, be a request message, and match the submitted terminal user
content — all before the job is enqueued. Also covers the session store's
scoped lookup SQL (ownership joined through the session).
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from fangorn.entmoot.api.dependencies import AppDependencies
from fangorn.entmoot.api.routes.execute import _validate_regenerate_request
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.chat import Message, TextPart
from fangorn.entmoot.domain.models.execution import AgentExecutionParams, MessageInput
from fangorn.entmoot.infrastructure.persistence.session_store import (
    PostgresSessionStore,
)
from fangorn.heartwood import RequestContext


def _make_context(
    workspace_id: str = "ws-1", principal_id: str = "user-1"
) -> RequestContext:
    return RequestContext(
        workspace_id=workspace_id,
        principal_id=principal_id,
        auth_token="test-token",
        scopes=["workspace:read"],
    )


def _make_deps(session_store: object | None) -> AppDependencies:
    return AppDependencies(
        config=EntmootConfig(),
        agent_store=None,
        xylem_client=MagicMock(),
        warden_client=MagicMock(),
        valkey_client=None,
        session_store=session_store,
    )


def _make_params(
    content: str = "What moved near the port?",
    session_id: str | None = "chat-1",
    regenerate_request_id: str = "req-1",
) -> AgentExecutionParams:
    return AgentExecutionParams(
        agent_id="chat",
        messages=[MessageInput(role="user", content=content)],
        session_id=session_id,
        regenerate_request_id=regenerate_request_id,
    )


def _stored_request(content: str = "What moved near the port?") -> Message:
    return Message(
        message_id="req-1",
        chat_id="chat-1",
        parent_id=None,
        kind="request",
        parts=[TextPart(content=content)],
        status="complete",
    )


class TestValidateRegenerateRequest:
    @pytest.mark.asyncio
    async def test_valid_request_returns_id(self) -> None:
        store = AsyncMock()
        store.get_scoped_request_message = AsyncMock(return_value=_stored_request())

        result = await _validate_regenerate_request(
            _make_params(), _make_context(), _make_deps(store)
        )

        assert result == "req-1"
        store.get_scoped_request_message.assert_awaited_once_with(
            "req-1",
            chat_id="chat-1",
            user_id="user-1",
            workspace_id="ws-1",
        )

    @pytest.mark.asyncio
    async def test_missing_session_id_rejected(self) -> None:
        store = AsyncMock()
        with pytest.raises(HTTPException) as exc:
            await _validate_regenerate_request(
                _make_params(session_id=None), _make_context(), _make_deps(store)
            )
        assert exc.value.status_code == 422
        store.get_scoped_request_message.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unavailable_store_rejected(self) -> None:
        with pytest.raises(HTTPException) as exc:
            await _validate_regenerate_request(
                _make_params(), _make_context(), _make_deps(None)
            )
        assert exc.value.status_code == 503

    @pytest.mark.asyncio
    async def test_unowned_or_cross_scope_message_rejected(self) -> None:
        """The scoped lookup returning None (wrong chat/workspace/user or a
        response message) is a 422 — the job is never enqueued."""
        store = AsyncMock()
        store.get_scoped_request_message = AsyncMock(return_value=None)

        with pytest.raises(HTTPException) as exc:
            await _validate_regenerate_request(
                _make_params(), _make_context(), _make_deps(store)
            )
        assert exc.value.status_code == 422
        assert "does not reference" in exc.value.detail

    @pytest.mark.asyncio
    async def test_content_mismatch_rejected(self) -> None:
        store = AsyncMock()
        store.get_scoped_request_message = AsyncMock(
            return_value=_stored_request(content="something else entirely")
        )

        with pytest.raises(HTTPException) as exc:
            await _validate_regenerate_request(
                _make_params(), _make_context(), _make_deps(store)
            )
        assert exc.value.status_code == 422
        assert "does not match" in exc.value.detail

    @pytest.mark.asyncio
    async def test_whitespace_tolerant_content_match(self) -> None:
        store = AsyncMock()
        store.get_scoped_request_message = AsyncMock(
            return_value=_stored_request(content="  What moved near the port?\n")
        )

        result = await _validate_regenerate_request(
            _make_params(), _make_context(), _make_deps(store)
        )
        assert result == "req-1"


class _FakeAcquireContext:
    def __init__(self, conn: AsyncMock) -> None:
        self._conn = conn

    async def __aenter__(self) -> AsyncMock:
        return self._conn

    async def __aexit__(self, *args: object) -> None:
        pass


class TestGetScopedRequestMessageSQL:
    """The store lookup joins ownership through the session row."""

    @staticmethod
    def _make_store(fetchrow_result: object) -> tuple[PostgresSessionStore, AsyncMock]:
        conn = AsyncMock()
        conn.fetchrow = AsyncMock(return_value=fetchrow_result)
        pool = MagicMock()
        pool.acquire.return_value = _FakeAcquireContext(conn)
        return PostgresSessionStore(pool=pool), conn

    @pytest.mark.asyncio
    async def test_query_scopes_by_chat_user_workspace_and_kind(self) -> None:
        store, conn = self._make_store(None)

        result = await store.get_scoped_request_message(
            "req-1", chat_id="chat-1", user_id="user-1", workspace_id="ws-1"
        )

        assert result is None
        sql = conn.fetchrow.call_args[0][0]
        assert "INNER JOIN sessions" in sql
        assert "m.kind = 'request'" in sql
        assert "s.user_id" in sql
        assert "s.workspace_id" in sql
        assert "s.status != 'deleted'" in sql
        args = conn.fetchrow.call_args[0][1:]
        assert args == ("req-1", "chat-1", "user-1", "ws-1")

    @pytest.mark.asyncio
    async def test_maps_row_to_message(self) -> None:
        row = MagicMock()
        row.__getitem__ = lambda _, k: {
            "message_id": "req-1",
            "chat_id": "chat-1",
            "parent_id": None,
            "kind": "request",
            "status": "complete",
            "model_name": "",
            "usage": {},
            "metadata": {},
            "parts": [{"part_kind": "text", "content": "hi", "metadata": {}}],
            "timestamp": datetime(2026, 7, 1, tzinfo=UTC),
        }[k]
        store, _conn = self._make_store(row)

        result = await store.get_scoped_request_message(
            "req-1", chat_id="chat-1", user_id="user-1", workspace_id="ws-1"
        )

        assert result is not None
        assert result.message_id == "req-1"
        assert result.kind == "request"
        assert result.parts[0].content == "hi"
