"""Tests that the SSE stream never drops events due to subscribe/read ordering.

The stream_events endpoint must guarantee that every stored event is delivered
exactly once, even when new events are published between the subscribe and the
buffer read. This exercises the subscribe-before-read pattern that prevents
the race condition where response_start could be lost.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from fangorn.heartwood import RequestContext
from fangorn.heartwood.streaming.events import (
    ContentEvent,
    ResponseEndEvent,
    ResponseStartEvent,
)
from fangorn.heartwood.streaming.serialization import serialize_event


@pytest.fixture(autouse=True)
def set_test_env(monkeypatch):
    monkeypatch.setenv("ENTMOOT_XYLEM_URL", "http://test-xylem:8000")
    monkeypatch.setenv("ENTMOOT_WARDEN_URL", "http://test-warden:8010")
    monkeypatch.setenv("ENTMOOT_POSTGRES_DSN", "postgresql://test:test@localhost/test")


EXECUTION_ID = "exec-race-test"
RESPONSE_ID = "resp-race-test"

REQUEST_HEADERS = {
    "Authorization": "Bearer test-jwt-token",
    "X-Fangorn-Workspace": "test-workspace",
}


def _make_response_start(seq: int = 1) -> ResponseStartEvent:
    return ResponseStartEvent(
        response_id=RESPONSE_ID,
        request_id="req-1",
        chat_id="chat-1",
        task="chat",
        model_id="test-model",
        sequence=seq,
    )


def _make_content(seq: int, text: str = "hello") -> ContentEvent:
    return ContentEvent(
        response_id=RESPONSE_ID,
        content=text,
        sequence=seq,
    )


def _make_response_end(seq: int) -> ResponseEndEvent:
    return ResponseEndEvent(
        response_id=RESPONSE_ID,
        status="completed",
        metadata={},
        sequence=seq,
    )


def _lifecycle_dict(status: str = "running") -> dict:
    return {
        "status": status,
        "workspace_id": "test-workspace",
        "response_id": RESPONSE_ID,
        "execution_type": "agent",
        "user_id": "user-123",
    }


@pytest.fixture
def mock_warden():
    warden = MagicMock()
    warden.authorize = AsyncMock(
        return_value=MagicMock(
            authorized=True,
            principal=RequestContext(
                principal_id="user-123",
                principal_type="user",
                workspace_id="test-workspace",
                execution_id=EXECUTION_ID,
                auth_token="test-jwt-token",
            ),
        )
    )
    warden.get_workspace_for_token = AsyncMock(
        return_value=RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="test-workspace",
            execution_id=EXECUTION_ID,
            auth_token="test-jwt-token",
        )
    )
    warden.close = AsyncMock()
    return warden


@pytest.fixture
def app(mock_warden):
    with patch("fangorn.entmoot.api.main.PostgresAgentStore") as mock_store_cls:
        with patch("fangorn.entmoot.api.main.WardenClient") as mock_warden_cls:
            with patch("fangorn.entmoot.api.main.ClientPool") as mock_pool_cls:
                with patch("fangorn.entmoot.api.main.XylemClient") as mock_xylem_cls:
                    store = MagicMock()
                    store.initialize = AsyncMock()
                    store.close = AsyncMock()
                    store.get = AsyncMock(return_value=None)
                    store.list_agents = AsyncMock(return_value=[])
                    mock_store_cls.return_value = store
                    mock_warden_cls.return_value = mock_warden
                    pool = MagicMock()
                    pool.initialize = AsyncMock()
                    pool.close = AsyncMock()
                    pool.is_initialized = True
                    mock_pool_cls.return_value = pool
                    mock_xylem = MagicMock(close=AsyncMock())
                    mock_xylem.search_tools = AsyncMock(return_value=[])
                    mock_xylem_cls.return_value = mock_xylem

                    from fangorn.entmoot.api.main import create_app

                    test_app = create_app()
                    test_app.state.agent_store = store
                    test_app.state.warden = mock_warden
                    test_app.state.warden_client = mock_warden
                    test_app.state.client_pool = pool
                    test_app.state.xylem_client = mock_xylem
                    mock_valkey = AsyncMock()
                    mock_valkey.zadd = AsyncMock()
                    mock_valkey.zrangebyscore = AsyncMock(return_value=[])
                    mock_valkey.expire = AsyncMock()
                    mock_valkey.zremrangebyrank = AsyncMock()
                    mock_valkey.publish = AsyncMock()
                    mock_valkey.exists = AsyncMock(return_value=0)
                    mock_valkey.delete = AsyncMock()
                    test_app.state.valkey_client = mock_valkey
                    yield test_app


class TestStreamEventOrdering:
    """Verify subscribe-before-read prevents the event-drop race."""

    @pytest.mark.asyncio
    async def test_event_published_during_subscribe_read_gap_is_not_lost(self, app):
        """Simulates response_start being published after subscribe but before
        the buffer re-read picks it up — verifying dedup handles the overlap."""
        response_start = _make_response_start(seq=1)
        content = _make_content(seq=2)
        response_end = _make_response_end(seq=3)

        all_events_serialized = [
            serialize_event(response_start),
            serialize_event(content),
            serialize_event(response_end),
        ]

        call_count = {"zrangebyscore": 0}

        async def mock_zrangebyscore(key, min_score, max_score, **kwargs):
            call_count["zrangebyscore"] += 1
            if call_count["zrangebyscore"] == 1:
                # First read (after subscribe): returns all events.
                return all_events_serialized
            # Second read picks up the same events (overlap with pubsub).
            return all_events_serialized

        mock_valkey = AsyncMock()
        mock_valkey.hgetall = AsyncMock(return_value=_lifecycle_dict("running"))
        mock_valkey.zrangebyscore = mock_zrangebyscore
        mock_valkey.expire = AsyncMock()
        mock_valkey.zremrangebyrank = AsyncMock()
        mock_valkey.publish = AsyncMock()

        mock_pubsub = AsyncMock()
        mock_pubsub.unsubscribe = AsyncMock()
        mock_pubsub.aclose = AsyncMock()
        mock_valkey.subscribe = AsyncMock(return_value=mock_pubsub)

        app.state.valkey_client = mock_valkey

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                f"/api/v1/executions/{EXECUTION_ID}/events?format=sse",
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 200
        events = _parse_sse_body(response.text)
        types = [e["type"] for e in events]

        assert "response_start" in types, f"response_start dropped! Got: {types}"
        assert "content" in types
        assert "response_end" in types
        assert len(events) == 3, f"Expected 3 events, got {len(events)}: {types}"

    @pytest.mark.asyncio
    async def test_pubsub_events_deduped_against_buffer(self, app):
        """Events that appear in both the buffer and pubsub are yielded once."""
        response_start = _make_response_start(seq=1)
        content = _make_content(seq=2)
        response_end = _make_response_end(seq=3)

        buffer_events = [
            serialize_event(response_start),
            serialize_event(content),
        ]

        async def mock_zrangebyscore(key, min_score, max_score, **kwargs):
            return buffer_events

        mock_valkey = AsyncMock()
        mock_valkey.hgetall = AsyncMock(return_value=_lifecycle_dict("running"))
        mock_valkey.zrangebyscore = mock_zrangebyscore
        mock_valkey.expire = AsyncMock()
        mock_valkey.zremrangebyrank = AsyncMock()

        # Pubsub delivers content (seq=2, already in buffer) and response_end (seq=3, new).
        # ValkeyClient.subscribe consumes the confirmation; live messages are
        # consumed via get_message(timeout=...) — the idle-aware read that keeps
        # the subscription alive across heartbeat timeouts.
        mock_pubsub = AsyncMock()
        mock_pubsub.get_message = AsyncMock(
            side_effect=[
                {"type": "message", "data": serialize_event(content)},
                {"type": "message", "data": serialize_event(response_end)},
            ]
        )
        mock_pubsub.unsubscribe = AsyncMock()
        mock_pubsub.aclose = AsyncMock()
        mock_valkey.subscribe = AsyncMock(return_value=mock_pubsub)

        app.state.valkey_client = mock_valkey

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                f"/api/v1/executions/{EXECUTION_ID}/events?format=sse",
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 200
        events = _parse_sse_body(response.text)
        types = [e["type"] for e in events]

        assert types == ["response_start", "content", "response_end"]
        assert len(events) == 3, f"Duplicate events! Got {len(events)}: {types}"

    @pytest.mark.asyncio
    async def test_race_window_event_delivered_via_pubsub(self, app):
        """Event published between subscribe and buffer read arrives via pubsub
        and is not dropped — the key scenario this fix addresses."""
        response_start = _make_response_start(seq=1)
        content = _make_content(seq=2)
        response_end = _make_response_end(seq=3)

        # Buffer is empty on read (worker hasn't stored yet)
        async def mock_zrangebyscore(key, min_score, max_score, **kwargs):
            return []

        mock_valkey = AsyncMock()
        mock_valkey.hgetall = AsyncMock(return_value=_lifecycle_dict("running"))
        mock_valkey.zrangebyscore = mock_zrangebyscore
        mock_valkey.expire = AsyncMock()
        mock_valkey.zremrangebyrank = AsyncMock()

        # All events arrive via pubsub (worker published after subscribe)
        mock_pubsub = AsyncMock()
        mock_pubsub.get_message = AsyncMock(
            side_effect=[
                {"type": "message", "data": serialize_event(response_start)},
                {"type": "message", "data": serialize_event(content)},
                {"type": "message", "data": serialize_event(response_end)},
            ]
        )
        mock_pubsub.unsubscribe = AsyncMock()
        mock_pubsub.aclose = AsyncMock()
        mock_valkey.subscribe = AsyncMock(return_value=mock_pubsub)

        app.state.valkey_client = mock_valkey

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                f"/api/v1/executions/{EXECUTION_ID}/events?format=sse",
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 200
        events = _parse_sse_body(response.text)
        types = [e["type"] for e in events]

        assert types == ["response_start", "content", "response_end"]


def _parse_sse_body(body: str) -> list[dict]:
    """Parse SSE text into event dicts."""
    events = []
    current_data = []
    for line in body.split("\n"):
        if line.startswith("data: "):
            current_data.append(line[6:])
        elif line == "" and current_data:
            try:
                events.append(json.loads("".join(current_data)))
            except json.JSONDecodeError:
                pass
            current_data = []
    if current_data:
        try:
            events.append(json.loads("".join(current_data)))
        except json.JSONDecodeError:
            pass
    return events
