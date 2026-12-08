"""Regression tests for SSE heartbeat idle handling.

The bug: both SSE endpoints wrapped the pubsub listener's ``__anext__()`` in
``asyncio.wait_for`` to implement the idle heartbeat. On the first timeout,
``wait_for`` CANCELLED the pending ``__anext__``, which permanently terminated
the async generator — the very next read raised StopAsyncIteration and the
stream silently died. Any 15-second gap in agent events guaranteed a dropped
stream, with no error and no terminal event.

The fix consumes via ``pubsub.get_message(timeout=...)``, which returns None
on idle without cancelling anything. These tests pin that behavior: a stream
must survive MULTIPLE consecutive idle heartbeat intervals and still deliver
the events that follow.
"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from fangorn.heartwood import RequestContext
from fangorn.heartwood.streaming.events import (
    ContentEvent,
    ResponseEndEvent,
    ResponseStartEvent,
    ScheduledExecutionCompletedEvent,
)
from fangorn.heartwood.streaming.serialization import serialize_event


@pytest.fixture(autouse=True)
def set_test_env(monkeypatch):
    monkeypatch.setenv("ENTMOOT_XYLEM_URL", "http://test-xylem:8000")
    monkeypatch.setenv("ENTMOOT_WARDEN_URL", "http://test-warden:8010")
    monkeypatch.setenv("ENTMOOT_POSTGRES_DSN", "postgresql://test:test@localhost/test")


EXECUTION_ID = "exec-heartbeat-test"
RESPONSE_ID = "resp-heartbeat-test"
WORKSPACE_ID = "test-workspace"

REQUEST_HEADERS = {
    "Authorization": "Bearer test-jwt-token",
    "X-Fangorn-Workspace": WORKSPACE_ID,
}


def _lifecycle_dict(status: str = "running") -> dict:
    return {
        "status": status,
        "workspace_id": WORKSPACE_ID,
        "response_id": RESPONSE_ID,
        "execution_type": "agent",
        "user_id": "user-123",
    }


@pytest.fixture
def mock_warden():
    context = RequestContext(
        principal_id="user-123",
        principal_type="user",
        workspace_id=WORKSPACE_ID,
        execution_id=EXECUTION_ID,
        auth_token="test-jwt-token",
    )
    warden = MagicMock()
    warden.authorize = AsyncMock(
        return_value=MagicMock(authorized=True, principal=context)
    )
    warden.get_workspace_for_token = AsyncMock(return_value=context)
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
                    yield test_app


def _make_valkey(pubsub, buffer_events=None, lifecycle_status="running"):
    """Valkey mock: lifecycle hash, event buffer, and the given pubsub."""
    mock_valkey = AsyncMock()
    mock_valkey.hgetall = AsyncMock(return_value=_lifecycle_dict(lifecycle_status))
    mock_valkey.zrangebyscore = AsyncMock(return_value=buffer_events or [])
    mock_valkey.expire = AsyncMock()
    mock_valkey.zremrangebyrank = AsyncMock()
    mock_valkey.publish = AsyncMock()
    mock_valkey.subscribe = AsyncMock(return_value=pubsub)
    return mock_valkey


def _make_pubsub(get_message_results):
    """Pubsub mock: live reads via get_message() — None models an idle
    heartbeat interval. (The confirmation is consumed by ValkeyClient.)"""
    pubsub = AsyncMock()
    pubsub.get_message = AsyncMock(side_effect=get_message_results)
    pubsub.unsubscribe = AsyncMock()
    pubsub.aclose = AsyncMock()
    return pubsub


class TestExecutionStreamHeartbeat:
    """GET /executions/{id}/events must survive idle heartbeat intervals."""

    @pytest.mark.asyncio
    async def test_stream_survives_two_consecutive_idle_intervals(self, app):
        """THE regression: two idle timeouts (two heartbeats), then events.

        Under the wait_for bug the first idle interval killed the pubsub
        generator, so the events after the gap were never delivered and the
        stream ended with no terminal event.
        """
        start = ResponseStartEvent(
            response_id=RESPONSE_ID,
            request_id="req-1",
            chat_id="chat-1",
            task="chat",
            model_id="test-model",
            sequence=1,
        )
        content = ContentEvent(response_id=RESPONSE_ID, content="late", sequence=2)
        end = ResponseEndEvent(
            response_id=RESPONSE_ID, status="completed", metadata={}, sequence=3
        )

        pubsub = _make_pubsub([
            {"type": "message", "data": serialize_event(start)},
            None,  # idle interval → heartbeat 1
            None,  # idle interval → heartbeat 2
            {"type": "message", "data": serialize_event(content)},
            {"type": "message", "data": serialize_event(end)},
        ])
        app.state.valkey_client = _make_valkey(pubsub)

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                f"/api/v1/executions/{EXECUTION_ID}/events?format=sse",
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 200
        events = _parse_sse_events(response.text)
        types = [e["type"] for e in events]
        assert types == ["response_start", "content", "response_end"], (
            f"Events after the idle gap were dropped — stream died on "
            f"heartbeat. Got: {types}"
        )
        # Both idle intervals produced keepalive comments on the wire.
        assert _count_heartbeat_comments(response.text) == 2
        # The subscription itself was never torn down mid-stream: all five
        # reads reached get_message (the dead-generator bug stopped at two).
        assert pubsub.get_message.await_count == 5

    @pytest.mark.asyncio
    async def test_heartbeat_echoes_last_processing_status(self, app):
        """Idle heartbeats carry the most recent status message so a wire
        tail shows what the agent is still working on."""
        from fangorn.heartwood.streaming.events import StatusEvent

        start = ResponseStartEvent(
            response_id=RESPONSE_ID,
            request_id="req-1",
            chat_id="chat-1",
            task="chat",
            model_id="test-model",
            sequence=1,
        )
        status = StatusEvent(
            response_id=RESPONSE_ID,
            status="running",
            message="Generating artifact",
            sequence=2,
        )
        end = ResponseEndEvent(
            response_id=RESPONSE_ID, status="completed", metadata={}, sequence=3
        )

        pubsub = _make_pubsub([
            {"type": "message", "data": serialize_event(start)},
            {"type": "message", "data": serialize_event(status)},
            None,  # idle → heartbeat should echo the status message
            {"type": "message", "data": serialize_event(end)},
        ])
        app.state.valkey_client = _make_valkey(pubsub)

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                f"/api/v1/executions/{EXECUTION_ID}/events?format=sse",
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 200
        heartbeats = [
            line for line in response.text.split("\n") if line.startswith(": heartbeat")
        ]
        assert heartbeats == [": heartbeat Generating artifact"]

    @pytest.mark.asyncio
    async def test_sustained_silence_ends_stream_with_warning(self, app):
        """Idle intervals accumulate toward the overall silence budget; once
        exceeded the stream ends instead of heartbeating forever."""
        # Every read is idle. worker_job_timeout is shrunk to two heartbeat
        # intervals so the silence budget is exhausted quickly.
        pubsub = _make_pubsub([None] * 50)
        app.state.valkey_client = _make_valkey(pubsub)
        app.state.config = _tiny_timeout_config()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                f"/api/v1/executions/{EXECUTION_ID}/events?format=sse",
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 200
        # No data events — only heartbeats until the silence budget ran out.
        assert _parse_sse_events(response.text) == []
        assert 0 < pubsub.get_message.await_count <= 3
        # Stream was cleaned up.
        pubsub.aclose.assert_awaited()


class TestWorkspaceStreamHeartbeat:
    """GET /workspace/{id}/events must survive idle heartbeat intervals.

    The workspace stream is infinite (ends only on client disconnect), so the
    generator is consumed directly rather than through the HTTP transport —
    closing it models the disconnect.
    """

    @pytest.mark.asyncio
    async def test_stream_survives_idle_intervals_and_delivers_late_event(self):
        late = ScheduledExecutionCompletedEvent(
            response_id="activity-1",
            execution_type="script",
            source_id="script-1",
            status="completed",
            duration_ms=1500,
            workspace_id="ws-1",
            sequence=1,
        )

        # Idle reads consume real wall-clock time (the mock sleeps for the
        # requested timeout), so with a tiny HEARTBEAT_INTERVAL the two None
        # reads each lapse a full heartbeat deadline.
        pubsub = _make_timed_pubsub([
            None,  # idle interval → heartbeat 1
            None,  # idle interval → heartbeat 2
            {"type": "message", "data": serialize_event(late)},
        ])

        body = await _run_workspace_stream(
            pubsub,
            types=None,
            stop_when=lambda b: "scheduled_execution_completed" in b,
        )

        types = [e["type"] for e in _parse_sse_events(body + "\n")]
        assert "scheduled_execution_completed" in types, (
            f"Event after idle gap dropped — workspace stream died on "
            f"heartbeat. Got: {types}"
        )
        assert _count_heartbeat_comments(body) == 2
        # All three reads reached the (still-alive) subscription.
        assert pubsub.get_message.await_count == 3
        # Disconnect cleaned up the subscription.
        pubsub.aclose.assert_awaited()

    @pytest.mark.asyncio
    async def test_busy_filtered_channel_still_heartbeats(self):
        """A channel busy with frames the type filter discards must still
        heartbeat on the wall-clock cadence.

        The starvation bug: heartbeats fired only when get_message returned
        None (an idle read). On a busy shared workspace every read returns a
        frame, the filter then discards it (zero bytes sent), and the
        connection dies at the proxy/client read timeout despite the stream
        being healthy. Caught by CI: concurrent tests kept the channel busy
        and the integration probe got httpx.ReadTimeout — no bytes at all.
        """
        noise = ScheduledExecutionCompletedEvent(
            response_id="activity-noise",
            execution_type="script",
            source_id="script-noise",
            status="completed",
            duration_ms=1500,
            workspace_id="ws-1",
            sequence=1,
        )
        # A steady drip of frames, each arriving well within the heartbeat
        # interval — the channel is never idle. Sequences differ so dedup
        # doesn't short-circuit before the type filter.
        busy_frames = [
            {
                "type": "message",
                "data": serialize_event(noise.model_copy(update={"sequence": i})),
            }
            for i in range(1, 40)
        ]
        pubsub = _make_timed_pubsub(busy_frames, busy_read_fraction=0.4)

        body = await _run_workspace_stream(
            pubsub,
            types="stream-resilience-probe",  # filters out every frame
            stop_when=lambda b: _count_heartbeat_comments(b) >= 2,
        )

        assert _count_heartbeat_comments(body) >= 2, (
            f"Busy-but-filtered channel starved the heartbeat — connection "
            f"would die at the read timeout. Body: {body!r}"
        )
        # The filter dropped every data frame; only keepalives were sent.
        assert _parse_sse_events(body + "\n") == []
        pubsub.aclose.assert_awaited()


def _make_timed_pubsub(results, busy_read_fraction=1.0):
    """Pubsub mock whose reads consume wall-clock time like a real socket.

    None results sleep for the full requested timeout (a genuinely idle
    interval); frame results sleep for busy_read_fraction x the timeout
    before returning (a busy channel delivering within the window). Once
    results are exhausted, reads behave as idle. Uses a tiny
    HEARTBEAT_INTERVAL via the workspace-route patch in
    _run_workspace_stream so tests stay fast.
    """
    queue = list(results)

    async def get_message(*, ignore_subscribe_messages=True, timeout=0.0):
        if not queue:
            await asyncio.sleep(timeout)
            return None
        item = queue.pop(0)
        if item is None:
            await asyncio.sleep(timeout)
            return None
        await asyncio.sleep(timeout * busy_read_fraction)
        return item

    pubsub = AsyncMock()
    pubsub.get_message = AsyncMock(side_effect=get_message)
    pubsub.unsubscribe = AsyncMock()
    pubsub.aclose = AsyncMock()
    return pubsub


async def _run_workspace_stream(pubsub, types, stop_when, interval=0.05):
    """Drive stream_workspace_events with a tiny heartbeat interval and
    collect the body until stop_when(body) is true (models disconnect)."""
    from fangorn.entmoot.api.routes import workspace as workspace_route

    deps = MagicMock()
    deps.valkey_client = _make_valkey(pubsub)
    context = RequestContext(
        principal_id="user-123",
        principal_type="user",
        workspace_id=WORKSPACE_ID,
        execution_id=EXECUTION_ID,
        auth_token="test-jwt-token",
    )

    with patch.object(workspace_route, "HEARTBEAT_INTERVAL", interval):
        response = await workspace_route.stream_workspace_events(
            workspace_id=WORKSPACE_ID,
            after=0,
            types=types,
            context=context,
            deps=deps,
        )

        body = ""
        stream = response.body_iterator
        try:
            async with asyncio.timeout(10):
                async for chunk in stream:
                    body += chunk if isinstance(chunk, str) else chunk.decode()
                    if stop_when(body):
                        break
        finally:
            await stream.aclose()
    return body


def _tiny_timeout_config():
    """Config whose silence budget is two heartbeat intervals."""
    from fangorn.entmoot.config import EntmootConfig

    config = EntmootConfig()
    # Bypass validation — only worker_job_timeout matters for the stream.
    object.__setattr__(config, "worker_job_timeout", 30.0)
    return config


def _parse_sse_events(body: str) -> list[dict]:
    """Parse SSE text into event dicts (ignores comment lines)."""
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


def _count_heartbeat_comments(body: str) -> int:
    return sum(1 for line in body.split("\n") if line.startswith(": heartbeat"))
