import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from fangorn.heartwood import RequestContext


@pytest.fixture(autouse=True)
def set_test_env(monkeypatch):
    monkeypatch.setenv("ENTMOOT_XYLEM_URL", "http://test-xylem:8000")
    monkeypatch.setenv("ENTMOOT_WARDEN_URL", "http://test-warden:8010")
    monkeypatch.setenv("ENTMOOT_POSTGRES_DSN", "postgresql://test:test@localhost/test")


@pytest.fixture
def mock_store():
    from fangorn.entmoot.domain.models.agent import (
        AgentDefinition,
        ExecutionMode,
        ToolGroup,
    )

    mock_agent = AgentDefinition(
        id="test-agent",
        name="Test Agent",
        description="Test agent",
        system_prompt="Test",
        execution_mode=ExecutionMode.CHAT,
        model_id="test-model",
        max_iterations=10,
        tool_groups=[
            ToolGroup(name="xylem-workspace", description="Core workspace tools"),
        ],
        metadata={},
    )

    async def mock_get(agent_id: str):
        if agent_id == "test-agent":
            return mock_agent
        return None

    store = MagicMock()
    store.initialize = AsyncMock()
    store.close = AsyncMock()
    store.get = mock_get
    store.list_agents = AsyncMock(return_value=[])
    store.create_execution = AsyncMock()
    store.update_execution = AsyncMock()
    store.log_execution = AsyncMock()
    return store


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
                execution_id="exec-test-123",
                auth_token="test-jwt-token",
            ),
        )
    )
    warden.get_workspace_for_token = AsyncMock(
        return_value=RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="test-workspace",
            execution_id="exec-test-123",
            auth_token="test-jwt-token",
        )
    )
    warden.close = AsyncMock()
    return warden


@pytest.fixture
def mock_xylem_client():
    client = MagicMock()
    client.search_tools = AsyncMock(return_value=[])
    client.invoke_tool = AsyncMock(return_value={"is_error": False, "result": []})
    client.close = AsyncMock()
    return client


@pytest.fixture
def mock_client_pool():
    pool = MagicMock()
    pool.initialize = AsyncMock()
    pool.close = AsyncMock()
    pool.http_client = MagicMock()
    pool.is_initialized = True
    return pool


@pytest.fixture
def app(
    mock_store,
    mock_warden,
    mock_xylem_client,
    mock_client_pool,
):
    with patch("fangorn.entmoot.api.main.PostgresAgentStore") as mock_store_cls:
        with patch("fangorn.entmoot.api.main.WardenClient") as mock_warden_cls:
            with patch("fangorn.entmoot.api.main.ClientPool") as mock_pool_cls:
                with patch("fangorn.entmoot.api.main.XylemClient") as mock_xylem_cls:
                    mock_store_cls.return_value = mock_store
                    mock_warden_cls.return_value = mock_warden
                    mock_pool_cls.return_value = mock_client_pool
                    mock_xylem_cls.return_value = mock_xylem_client

                    from fangorn.entmoot.api.main import create_app

                    test_app = create_app()
                    test_app.state.agent_store = mock_store
                    test_app.state.warden = mock_warden
                    test_app.state.warden_client = mock_warden
                    test_app.state.client_pool = mock_client_pool
                    test_app.state.xylem_client = mock_xylem_client
                    mock_valkey = AsyncMock()
                    mock_valkey.zadd = AsyncMock()
                    mock_valkey.zrangebyscore = AsyncMock(return_value=[])
                    mock_valkey.expire = AsyncMock()
                    mock_valkey.zremrangebyrank = AsyncMock()
                    mock_valkey.publish = AsyncMock()
                    mock_valkey.exists = AsyncMock(return_value=0)
                    mock_valkey.delete = AsyncMock()
                    test_app.state.valkey_client = mock_valkey
                    return test_app


@pytest.fixture
async def test_client(app):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


REQUEST_HEADERS = {
    "Authorization": "Bearer test-jwt-token",
    "X-Fangorn-Workspace": "test-workspace",
}


class TestExpiredExecutionEvents:
    @pytest.mark.asyncio
    async def test_expired_events_returns_empty_array_not_404(self, app):
        async def mock_hgetall(key):
            if key == "exec:exec-test-123":
                return {
                    "status": "completed",
                    "workspace_id": "test-workspace",
                    "response_id": "resp-test-123",
                    "execution_type": "agent",
                    "user_id": "user-123",
                }
            return {}

        app.state.valkey_client.hgetall = mock_hgetall

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                "/api/v1/executions/exec-test-123/events?format=json",
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 200, (
            f"Response: {response.status_code} - {response.text}"
        )
        assert response.json() == []

    @pytest.mark.asyncio
    async def test_sse_terminal_empty_buffer_closes_immediately(self, app):
        """A terminal build whose event buffer has expired must close the SSE
        stream right away — not subscribe and hang on pubsub for the full
        silence timeout (which showed "Waiting for events…" forever in the UI).
        """

        async def mock_hgetall(key):
            if key == "exec:exec-test-123":
                return {
                    "status": "completed",  # terminal
                    "workspace_id": "test-workspace",
                    "response_id": "resp-test-123",
                    "execution_type": "agent",
                    "user_id": "user-123",
                }
            return {}

        app.state.valkey_client.hgetall = mock_hgetall
        # Empty buffer (already the default), and a subscribe that would block
        # forever if we ever waited on it — the test asserts we never do.
        pubsub = AsyncMock()

        async def _never_yields():
            # Emit only the subscribe confirmation, then block indefinitely.
            yield {"type": "subscribe", "channel": b"c", "data": 1}
            ev = asyncio.Event()
            await ev.wait()  # would hang the stream if reached

        pubsub.listen = lambda: _never_yields()
        pubsub.unsubscribe = AsyncMock()
        pubsub.aclose = AsyncMock()
        app.state.valkey_client.subscribe = AsyncMock(return_value=pubsub)

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # If the fix regresses, this read blocks until the silence timeout
            # and the test-level timeout trips instead of returning promptly.
            resp = await asyncio.wait_for(
                client.get(
                    "/api/v1/executions/exec-test-123/events?format=sse",
                    headers=REQUEST_HEADERS,
                ),
                timeout=10.0,
            )

        assert resp.status_code == 200
        # Terminal + empty buffer → no events, stream closed cleanly.
        assert "response_end" not in resp.text or resp.text.strip() == ""
