"""The chat routes act on the caller's own chats in the caller's workspace.

The routes pass the authenticated principal and workspace to the store, never a
workspace from the body or query, and answer 404 when the store finds no chat
the caller owns. The store's SQL predicate is pinned by
``tests/infrastructure/test_session_store.py::TestOwnerScopedQueries``.

Known gap: that the database applies that predicate (another user's chat id
reads, renames and deletes as missing against real rows) is only exercised
end to end by
``packages/tests/integration/components/entmoot/test_chat_and_run_ownership.py``.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from fangorn.entmoot.api.routes.chat import router
from fangorn.entmoot.domain.models.chat import ChatSession
from fangorn.heartwood import RequestContext
from fangorn.warden.client import get_request_context

WORKSPACE = "ws-caller"
CALLER = "user-caller"


class _RecordingStore:
    """A session store that records each call and owns nothing."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def _record(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((name, args, kwargs))

    async def create_chat(self, session: ChatSession) -> ChatSession:
        self._record("create_chat", session)
        return session

    async def list_chats(self, **kwargs: Any) -> list[ChatSession]:
        self._record("list_chats", **kwargs)
        return []

    async def get_chat(self, chat_id: str, **kwargs: Any) -> ChatSession | None:
        self._record("get_chat", chat_id, **kwargs)
        return None

    async def update_chat(
        self, chat_id: str, updates: dict[str, Any], **kwargs: Any
    ) -> ChatSession | None:
        self._record("update_chat", chat_id, updates, **kwargs)
        return None

    async def delete_chat(self, chat_id: str, **kwargs: Any) -> bool:
        self._record("delete_chat", chat_id, **kwargs)
        return False


@pytest.fixture
def store() -> _RecordingStore:
    return _RecordingStore()


@pytest.fixture
def client(store: _RecordingStore) -> AsyncClient:
    context = RequestContext(
        principal_id=CALLER,
        workspace_id=WORKSPACE,
        auth_token="token",
        scopes=["read", "write", "execute"],
    )
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.session_store = store
    app.dependency_overrides[get_request_context] = lambda: context

    @app.middleware("http")
    async def authenticate(request, call_next):  # type: ignore[no-untyped-def]
        request.state.auth_context = context
        return await call_next(request)

    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


class TestAChatLivesInTheCallersWorkspace:
    @pytest.mark.asyncio
    async def test_create_ignores_a_workspace_in_the_body(
        self, client: AsyncClient, store: _RecordingStore
    ) -> None:
        async with client:
            response = await client.post(
                "/api/v1/chat", json={"title": "Mine", "workspace_id": "ws-other"}
            )

        assert response.status_code == 201, response.text
        assert response.json()["workspace_id"] == WORKSPACE
        ((name, (session,), _),) = store.calls
        assert name == "create_chat"
        assert (session.user_id, session.workspace_id) == (CALLER, WORKSPACE)

    @pytest.mark.asyncio
    async def test_list_ignores_a_workspace_in_the_query(
        self, client: AsyncClient, store: _RecordingStore
    ) -> None:
        async with client:
            response = await client.get(
                "/api/v1/chat", params={"workspace_id": "ws-other"}
            )

        assert response.status_code == 200, response.text
        ((name, _, kwargs),) = store.calls
        assert name == "list_chats"
        assert (kwargs["user_id"], kwargs["workspace_id"]) == (CALLER, WORKSPACE)


class TestAnotherUsersChatIsNotFound:
    @pytest.mark.parametrize(
        ("method", "body", "store_call"),
        [
            ("GET", None, "get_chat"),
            ("PUT", {"title": "Renamed"}, "update_chat"),
            ("DELETE", None, "delete_chat"),
        ],
    )
    @pytest.mark.asyncio
    async def test_the_store_is_asked_for_the_callers_chat_and_none_is_404(
        self,
        client: AsyncClient,
        store: _RecordingStore,
        method: str,
        body: dict[str, Any] | None,
        store_call: str,
    ) -> None:
        async with client:
            response = await client.request(
                method, "/api/v1/chat/someone-elses-chat", json=body
            )

        assert response.status_code == 404, response.text
        ((name, args, kwargs),) = store.calls
        assert (name, args[0]) == (store_call, "someone-elses-chat")
        assert (kwargs["user_id"], kwargs["workspace_id"]) == (CALLER, WORKSPACE)
