"""Tests for Entmoot API endpoints."""

import base64
import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from fangorn.entmoot.application.executors.chat.prompts_util import (
    render_chat_system_prompt,
)
from fangorn.entmoot.application.system_prompt import SystemPromptService
from fangorn.entmoot.domain.models.system_prompt import SystemPromptOverride
from fangorn.heartwood import RequestContext


@pytest.fixture(autouse=True)
def set_test_env(monkeypatch):
    """Set required environment variables for tests."""
    monkeypatch.setenv("ENTMOOT_XYLEM_URL", "http://test-xylem:8000")
    monkeypatch.setenv("ENTMOOT_WARDEN_URL", "http://test-warden:8010")
    monkeypatch.setenv("ENTMOOT_POSTGRES_DSN", "postgresql://test:test@localhost/test")


@pytest.fixture
def mock_store():
    """Create a mock agent store."""
    from fangorn.entmoot.domain.models.agent import (
        AgentDefinition,
        ExecutionMode,
        ToolGroup,
    )

    # Create a mock agent definition for testing
    mock_agent = AgentDefinition(
        id="geospatial",
        name="Geospatial Analyst",
        description="A geospatial analysis agent",
        system_prompt="You are a geospatial analysis assistant.",
        execution_mode=ExecutionMode.CHAT,
        model_id="test-model",
        max_iterations=10,
        tool_groups=[
            ToolGroup(name="xylem-workspace", description="Core workspace tools"),
        ],
        metadata={"template": "geospatial"},
    )

    # Return agent only for known IDs
    async def mock_get(agent_id: str, **_kwargs):
        if agent_id == "geospatial":
            return mock_agent
        return None

    store = MagicMock()
    store.initialize = AsyncMock()
    store.close = AsyncMock()
    store.get = mock_get
    store.list_agents = AsyncMock(return_value=[])  # Empty list for list test
    store.create_execution = AsyncMock()
    store.update_execution = AsyncMock()
    store.log_execution = AsyncMock()
    return store


@pytest.fixture
def mock_warden():
    """Create a mock Warden client."""
    warden = MagicMock()
    # Mock authorize method for RequestContext extraction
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
            scopes=["read", "write", "execute"],
        )
    )
    warden.check_resource_permission = AsyncMock(
        return_value=MagicMock(authorized=True)
    )
    warden.close = AsyncMock()
    return warden


@pytest.fixture
def mock_xylem_client():
    """Create a mock Xylem client."""
    client = MagicMock()
    client.search_tools = AsyncMock(return_value=[])
    client.invoke_tool = AsyncMock(return_value={"is_error": False, "result": []})
    client.close = AsyncMock()
    return client


@pytest.fixture
def mock_client_pool():
    """Create a mock client pool."""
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
    """Create test application with mocked dependencies."""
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
                    # Manually set state for routes that check it
                    test_app.state.agent_store = mock_store
                    test_app.state.session_store = MagicMock(
                        claim_chat=AsyncMock(return_value=True)
                    )
                    test_app.state.warden = mock_warden
                    test_app.state.warden_client = mock_warden
                    test_app.state.client_pool = mock_client_pool
                    test_app.state.xylem_client = mock_xylem_client
                    from fangorn.entmoot.domain.models.llm import (
                        LLMProvider,
                        LLMSettings,
                        ModelGovernancePolicy,
                        ModelPolicyAction,
                        ModelRef,
                    )

                    llm_settings_store = AsyncMock()
                    llm_settings_store.get.return_value = LLMSettings(
                        primary=ModelRef(
                            provider=LLMProvider.BEDROCK_RUNTIME,
                            model_id="test-model",
                            region="us-east-1",
                        ),
                        model_policy=ModelGovernancePolicy(
                            default_action=ModelPolicyAction.ALLOW
                        ),
                        revision=1,
                    )
                    test_app.state.llm_settings_store = llm_settings_store
                    test_app.state.system_prompt_service = SystemPromptService(
                        AsyncMock(get=AsyncMock(return_value=None)), max_chars=100_000
                    )
                    mock_valkey = AsyncMock()
                    _valkey_store: dict[str, dict] = {}

                    async def _zadd(key, mapping, **_kw):
                        if key not in _valkey_store:
                            _valkey_store[key] = {}
                        _valkey_store[key].update(mapping)
                        return len(mapping)

                    async def _zrangebyscore(key, _min, _max, **_kw):
                        return list(_valkey_store.get(key, {}).keys())

                    mock_valkey.zadd = _zadd
                    mock_valkey.zrangebyscore = _zrangebyscore
                    mock_valkey.expire = AsyncMock()
                    mock_valkey.zremrangebyrank = AsyncMock()
                    mock_valkey.publish = AsyncMock()
                    mock_valkey.exists = AsyncMock(return_value=0)
                    mock_valkey.delete = AsyncMock()
                    mock_valkey.hgetall = AsyncMock(return_value={})
                    mock_valkey.scan_hashes = AsyncMock(return_value=[])
                    test_app.state.valkey_client = mock_valkey
                    return test_app


@pytest.fixture
async def test_client(app):
    """Create async test client."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


# Headers for tests - now includes workspace header
AUTH_HEADER = {"Authorization": "Bearer test-jwt-token"}
REQUEST_HEADERS = {
    "Authorization": "Bearer test-jwt-token",
    "X-Fangorn-Workspace": "test-workspace",
}


class TestHealthEndpoint:
    """Tests for /health endpoint."""

    @pytest.mark.asyncio
    async def test_health_returns_healthy(self, test_client):
        """Test health endpoint returns healthy status."""
        response = await test_client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert data["service"] == "entmoot"


class TestAgentsEndpoint:
    """Tests for /api/v1/agents CRUD endpoints."""

    @pytest.mark.asyncio
    async def test_list_agents_lists_builtin_chat(self, test_client):
        """With an empty store, the builtin `chat` agent is still listed.

        Builtins are framework config rather than stored data, so they must
        be discoverable via GET /agents — that's how a caller finds the
        zero-setup `chat` agent without guessing the magic string.
        """
        response = await test_client.get(
            "/api/v1/agents",
            headers=REQUEST_HEADERS,
        )
        assert response.status_code == 200
        data = response.json()
        ids = [a["id"] for a in data["items"]]
        assert "chat" in ids
        assert data["has_more"] is False
        assert data["next_cursor"] is None

    @pytest.mark.asyncio
    async def test_get_agent_returns_builtin_chat(self, test_client):
        """GET /agents/chat resolves the builtin without consulting the store.

        list -> get -> execute must agree on what `chat` is. The store has no
        row for builtins, so get_agent has to resolve them in-process the same
        way submit_execution does.
        """
        response = await test_client.get(
            "/api/v1/agents/chat",
            headers=REQUEST_HEADERS,
        )
        assert response.status_code == 200
        data = response.json()
        assert data["id"] == "chat"

    @pytest.mark.asyncio
    async def test_list_agents_without_auth_returns_401(self, test_client):
        """Test listing agents without auth returns 401."""
        response = await test_client.get("/api/v1/agents")
        assert response.status_code == 401


class TestHistoryEndpoint:
    """Tests for /executions endpoints."""

    @pytest.mark.asyncio
    async def test_list_executions_returns_empty(self, app, mock_store):
        """Test listing executions returns empty paginated response."""
        mock_store.list_executions = AsyncMock(return_value=[])

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                "/api/v1/executions",
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 200
        data = response.json()
        assert data["items"] == []
        assert data["has_more"] is False
        assert data["next_cursor"] is None

    @pytest.mark.asyncio
    async def test_list_executions_with_filters(self, app, mock_store):
        """Test listing executions with filters."""
        mock_store.list_executions = AsyncMock(return_value=[])

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                "/api/v1/executions",
                params={
                    "status": "completed",
                    "limit": 50,
                },
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 200
        data = response.json()
        assert data["items"] == []
        assert data["has_more"] is False
        # Verify filters were passed to store
        mock_store.list_executions.assert_called_once()
        call_kwargs = mock_store.list_executions.call_args[1]
        assert call_kwargs["status"] == "completed"
        assert call_kwargs["limit"] == 51  # Requested page plus has-more row
        assert call_kwargs["offset"] == 0
        assert call_kwargs["visible_to"] == "user-123"

    @pytest.mark.asyncio
    async def test_list_executions_pages_beyond_first_thousand(self, app, mock_store):
        """The cursor is applied by Postgres rather than a 1,000-row preload."""
        from datetime import UTC, datetime, timedelta

        from fangorn.entmoot.domain.models.agent import ExecutionRecord, ExecutionStatus

        now = datetime.now(UTC)
        records = [
            ExecutionRecord(
                id=f"exec-{number}",
                user_id="user-123",
                workspace_id="test-workspace",
                started_at=now - timedelta(seconds=number),
                status=ExecutionStatus.COMPLETED,
                input_messages=[],
            )
            for number in (1500, 1501, 1502)
        ]
        mock_store.list_executions = AsyncMock(return_value=records)
        app.state.valkey_client.scan_hashes = AsyncMock(return_value=[])
        cursor = base64.urlsafe_b64encode(b"1500").decode()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                "/api/v1/executions",
                params={"cursor": cursor, "limit": 2},
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 200
        data = response.json()
        assert [record["id"] for record in data["items"]] == [
            "exec-1500",
            "exec-1501",
        ]
        assert data["has_more"] is True
        call_kwargs = mock_store.list_executions.call_args.kwargs
        assert call_kwargs["offset"] == 1500
        assert call_kwargs["limit"] == 3

    @pytest.mark.asyncio
    async def test_list_executions_merges_nonterminal_valkey_overlay(
        self, app, mock_store
    ):
        """Current Valkey state overrides a stale Postgres row exactly once."""
        from datetime import UTC, datetime, timedelta

        from fangorn.entmoot.domain.models.agent import ExecutionRecord, ExecutionStatus

        now = datetime.now(UTC)
        mock_store.list_executions = AsyncMock(
            return_value=[
                ExecutionRecord(
                    id="durable",
                    user_id="user-123",
                    workspace_id="test-workspace",
                    started_at=now - timedelta(minutes=1),
                    status=ExecutionStatus.COMPLETED,
                    input_messages=[],
                )
            ]
        )
        app.state.valkey_client.scan_hashes = AsyncMock(
            return_value=[
                (
                    "exec:live",
                    {
                        "execution_id": "live",
                        "user_id": "user-123",
                        "workspace_id": "test-workspace",
                        "started_at": now.isoformat(),
                        "status": "running",
                    },
                )
            ]
        )

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                "/api/v1/executions",
                params={"limit": 2},
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 200
        assert [record["id"] for record in response.json()["items"]] == [
            "live",
            "durable",
        ]
        call_kwargs = mock_store.list_executions.call_args.kwargs
        assert call_kwargs["exclude_ids"] == ("live",)

    @pytest.mark.asyncio
    async def test_list_executions_without_auth_returns_401(self, app):
        """Test listing executions without Authorization header returns 401."""
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                "/api/v1/executions",
                headers={"X-Fangorn-Workspace": "test-workspace"},
            )

        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_get_execution_returns_record(self, app, mock_store):
        """Test getting a specific execution returns the record."""
        from datetime import UTC, datetime

        from fangorn.entmoot.domain.models.agent import ExecutionRecord, ExecutionStatus

        execution = ExecutionRecord(
            id="exec-123",
            user_id="user-123",
            workspace_id="test-workspace",
            started_at=datetime.now(UTC),
            status=ExecutionStatus.COMPLETED,
            input_messages=[{"role": "user", "content": "Hello"}],
        )
        mock_store.get_execution = AsyncMock(return_value=execution)

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                "/api/v1/executions/exec-123",
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == "exec-123"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("script_id", "expected"), [(None, 404), ("script-1", 200)]
    )
    async def test_a_colleagues_turn_is_not_found_but_their_script_run_is_shared(
        self, app, mock_store, script_id, expected
    ):
        """A turn carries its chat; a script run is the workspace's history."""
        from datetime import UTC, datetime

        from fangorn.entmoot.domain.models.agent import ExecutionRecord, ExecutionStatus

        mock_store.get_execution = AsyncMock(
            return_value=ExecutionRecord(
                id="exec-colleague",
                user_id="user-colleague",
                workspace_id="test-workspace",
                script_id=script_id,
                started_at=datetime.now(UTC),
                status=ExecutionStatus.COMPLETED,
                input_messages=[{"role": "user", "content": "Private question"}],
            )
        )

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                "/api/v1/executions/exec-colleague", headers=REQUEST_HEADERS
            )

        assert response.status_code == expected, response.text

    @pytest.mark.asyncio
    async def test_get_execution_prefers_live_valkey_state(self, app, mock_store):
        """A running overlay replaces the initial durable queued state."""
        from datetime import UTC, datetime

        from fangorn.entmoot.domain.models.agent import ExecutionRecord, ExecutionStatus

        started_at = datetime.now(UTC)
        mock_store.get_execution = AsyncMock(
            return_value=ExecutionRecord(
                id="exec-live",
                user_id="user-123",
                workspace_id="test-workspace",
                started_at=started_at,
                status=ExecutionStatus.QUEUED,
                input_messages=[],
            )
        )
        app.state.valkey_client.hgetall = AsyncMock(
            return_value={
                "execution_id": "exec-live",
                "user_id": "user-123",
                "workspace_id": "test-workspace",
                "started_at": started_at.isoformat(),
                "status": "running",
            }
        )

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                "/api/v1/executions/exec-live",
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 200
        assert response.json()["status"] == "running"
        mock_store.get_execution.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_get_execution_uses_postgres_for_terminal_detail(
        self, app, mock_store
    ):
        """A terminal Valkey hash cannot replace richer durable history."""
        from datetime import UTC, datetime

        from fangorn.entmoot.domain.models.agent import ExecutionRecord, ExecutionStatus

        started_at = datetime.now(UTC)
        mock_store.get_execution = AsyncMock(
            return_value=ExecutionRecord(
                id="exec-done",
                user_id="user-123",
                workspace_id="test-workspace",
                started_at=started_at,
                status=ExecutionStatus.COMPLETED,
                input_messages=[],
                output_message={"content": "durable result"},
            )
        )
        app.state.valkey_client.hgetall = AsyncMock(
            return_value={
                "execution_id": "exec-done",
                "user_id": "user-123",
                "workspace_id": "test-workspace",
                "started_at": started_at.isoformat(),
                "status": "completed",
            }
        )

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                "/api/v1/executions/exec-done",
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 200
        assert response.json()["output_message"] == {"content": "durable result"}
        mock_store.get_execution.assert_awaited_once_with("exec-done")

    @pytest.mark.asyncio
    async def test_get_execution_rejects_wrong_workspace_valkey_state(
        self, app, mock_store
    ):
        """A live hash from another workspace is never disclosed."""
        mock_store.get_execution = AsyncMock(return_value=None)
        app.state.valkey_client.hgetall = AsyncMock(
            return_value={
                "execution_id": "exec-other",
                "user_id": "user-456",
                "workspace_id": "other-workspace",
                "status": "running",
            }
        )

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                "/api/v1/executions/exec-other",
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 404
        mock_store.get_execution.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_get_execution_ignores_malformed_valkey_state(self, app, mock_store):
        """A corrupt live hash does not hide valid durable history."""
        from datetime import UTC, datetime

        from fangorn.entmoot.domain.models.agent import ExecutionRecord, ExecutionStatus

        mock_store.get_execution = AsyncMock(
            return_value=ExecutionRecord(
                id="exec-durable",
                user_id="user-123",
                workspace_id="test-workspace",
                started_at=datetime.now(UTC),
                status=ExecutionStatus.COMPLETED,
                input_messages=[],
                output_message={"content": "persisted"},
            )
        )
        app.state.valkey_client.hgetall = AsyncMock(
            return_value={
                "execution_id": "exec-durable",
                "user_id": "user-123",
                "workspace_id": "test-workspace",
                "status": "not-a-status",
            }
        )

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                "/api/v1/executions/exec-durable",
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 200
        assert response.json()["output_message"] == {"content": "persisted"}
        mock_store.get_execution.assert_awaited_once_with("exec-durable")

    @pytest.mark.asyncio
    async def test_get_execution_not_found_returns_404(self, app, mock_store):
        """Test getting a non-existent execution returns 404."""
        mock_store.get_execution = AsyncMock(return_value=None)

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                "/api/v1/executions/nonexistent",
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_get_execution_wrong_workspace_returns_404(self, app, mock_store):
        """Test getting an execution from different workspace returns 404."""
        from datetime import UTC, datetime

        from fangorn.entmoot.domain.models.agent import ExecutionRecord, ExecutionStatus

        execution = ExecutionRecord(
            id="exec-123",
            user_id="user-123",
            workspace_id="other-workspace",
            started_at=datetime.now(UTC),
            status=ExecutionStatus.COMPLETED,
            input_messages=[{"role": "user", "content": "Hello"}],
        )
        mock_store.get_execution = AsyncMock(return_value=execution)

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                "/api/v1/executions/exec-123",
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 404


class TestScriptSubmissionPersistence:
    @pytest.mark.asyncio
    async def test_queued_record_and_lifecycle_include_script_id(self, app, mock_store):
        app.state.agent_store = mock_store
        app.state.valkey_client = AsyncMock()
        captured: dict = {}

        async def _capture(*_args, **kwargs):
            captured.update(kwargs)

        with patch(
            "fangorn.entmoot.api.routes.execute.ExecutionLifecycle.create_and_enqueue",
            new=_capture,
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                response = await client.post(
                    "/api/v1/executions",
                    json={
                        "params": {
                            "type": "script",
                            "script_id": "script-42",
                        }
                    },
                    headers=REQUEST_HEADERS,
                )

        assert response.status_code == 202, response.text
        assert captured["script_id"] == "script-42"
        record = mock_store.create_execution.await_args.args[0]
        assert record.script_id == "script-42"


class TestSessionIdThreading:
    """A chat submission's session_id must reach both the exec lifecycle hash
    (Valkey — the client's resume path matches running executions to the open
    chat by it) and the initial ExecutionRecord."""

    @pytest.mark.asyncio
    async def test_agent_submission_threads_session_id(self, app, mock_store):
        app.state.agent_store = mock_store
        app.state.valkey_client = AsyncMock()

        captured: dict = {}

        async def _capture(*_args, **kwargs):
            captured.update(kwargs)

        with patch(
            "fangorn.entmoot.api.routes.execute.ExecutionLifecycle.create_and_enqueue",
            new=_capture,
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                response = await client.post(
                    "/api/v1/executions",
                    json={
                        "params": {
                            "type": "agent",
                            "agent_id": "chat",
                            "session_id": "chat-42",
                            "messages": [
                                {"role": "user", "content": "hello"},
                            ],
                        }
                    },
                    headers=REQUEST_HEADERS,
                )

        assert response.status_code == 202, response.text
        assert captured["session_id"] == "chat-42"

        record = mock_store.create_execution.call_args[0][0]
        assert record.session_id == "chat-42"

    @pytest.mark.asyncio
    async def test_submission_without_session_id_threads_none(self, app, mock_store):
        app.state.agent_store = mock_store
        app.state.valkey_client = AsyncMock()

        captured: dict = {}

        async def _capture(*_args, **kwargs):
            captured.update(kwargs)

        with patch(
            "fangorn.entmoot.api.routes.execute.ExecutionLifecycle.create_and_enqueue",
            new=_capture,
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                response = await client.post(
                    "/api/v1/executions",
                    json={
                        "params": {
                            "type": "agent",
                            "agent_id": "chat",
                            "messages": [
                                {"role": "user", "content": "hello"},
                            ],
                        }
                    },
                    headers=REQUEST_HEADERS,
                )

        assert response.status_code == 202, response.text
        assert captured["session_id"] is None


def _override_base_prompt(app, template: str) -> None:
    override = SystemPromptOverride(
        agent_id="chat",
        template=template,
        based_on_sha256=None,
        revision=1,
        updated_at=datetime(2026, 10, 24, tzinfo=UTC),
    )
    app.state.system_prompt_service = SystemPromptService(
        AsyncMock(get=AsyncMock(return_value=override)), max_chars=100_000
    )


_CHAT_SUBMISSION = {
    "params": {
        "type": "agent",
        "agent_id": "chat",
        "messages": [{"role": "user", "content": "hello"}],
    }
}


class TestWhoMaySubmitAnExecution:
    """A chat turn needs ``read``, so a viewer chats; running a script is
    running code, so it needs ``execute``, which a viewer's token lacks."""

    @pytest.fixture
    def viewer(self, app, mock_store, mock_warden):
        app.state.agent_store = mock_store
        app.state.valkey_client = AsyncMock()
        mock_warden.get_workspace_for_token.return_value = RequestContext(
            principal_id="viewer-1",
            principal_type="execution",
            workspace_id="test-workspace",
            auth_token="test-jwt-token",
            scopes=["user", "read"],
        )
        return app

    @pytest.mark.asyncio
    async def test_a_viewer_chats(self, viewer):
        with patch(
            "fangorn.entmoot.api.routes.execute.ExecutionLifecycle.create_and_enqueue"
        ) as enqueue:
            async with AsyncClient(
                transport=ASGITransport(app=viewer), base_url="http://test"
            ) as client:
                response = await client.post(
                    "/api/v1/executions",
                    json=_CHAT_SUBMISSION,
                    headers=REQUEST_HEADERS,
                )

        assert response.status_code == 202, response.text
        enqueue.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_viewer_cannot_run_a_script(self, viewer):
        with patch(
            "fangorn.entmoot.api.routes.execute.ExecutionLifecycle.create_and_enqueue"
        ) as enqueue:
            async with AsyncClient(
                transport=ASGITransport(app=viewer), base_url="http://test"
            ) as client:
                response = await client.post(
                    "/api/v1/executions",
                    json={"params": {"type": "script", "script_id": "script-42"}},
                    headers=REQUEST_HEADERS,
                )

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "Missing required scope: execute"
        enqueue.assert_not_called()


class TestRunningAScriptNeedsItsGrant:
    """POST /executions asks for the script's grant, as scripts.invoke does."""

    @pytest.mark.asyncio
    async def test_no_execute_grant_runs_nothing(self, app, mock_store, mock_warden):
        app.state.agent_store = mock_store
        app.state.valkey_client = AsyncMock()
        mock_warden.check_resource_permission.return_value = MagicMock(authorized=False)

        with patch(
            "fangorn.entmoot.api.routes.execute.ExecutionLifecycle.create_and_enqueue"
        ) as enqueue:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post(
                    "/api/v1/executions",
                    json={"params": {"type": "script", "script_id": "script-42"}},
                    headers=REQUEST_HEADERS,
                )

        assert response.status_code == 403, response.text
        assert response.json()["detail"] == "No execute grant for script script-42"
        enqueue.assert_not_called()
        asked = mock_warden.check_resource_permission.await_args.kwargs
        assert (asked["resource_type"], asked["resource_id"], asked["action"]) == (
            "script",
            "script-42",
            "execute",
        )


class TestAChatTurnIsTheChatOwners:
    """A turn on another user's chat would read its history and sandbox state."""

    @pytest.mark.asyncio
    async def test_a_colleagues_chat_id_is_refused(self, app, mock_store):
        app.state.agent_store = mock_store
        app.state.valkey_client = AsyncMock()
        app.state.session_store.claim_chat.return_value = False

        with patch(
            "fangorn.entmoot.api.routes.execute.ExecutionLifecycle.create_and_enqueue"
        ) as enqueue:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post(
                    "/api/v1/executions",
                    json={
                        "params": {
                            **_CHAT_SUBMISSION["params"],
                            "session_id": "chat-colleague",
                        }
                    },
                    headers=REQUEST_HEADERS,
                )

        assert response.status_code == 404, response.text
        enqueue.assert_not_called()
        asked = app.state.session_store.claim_chat.await_args
        assert asked.args == ("chat-colleague",)
        assert asked.kwargs == {
            "user_id": "user-123",
            "workspace_id": "test-workspace",
            "title": "hello",
        }


class TestATurnWithoutAChatClaimsItsExecutionId:
    """A session-less turn is saved as a chat named by its execution id."""

    @pytest.mark.asyncio
    async def test_the_execution_id_is_claimed_before_the_job_is_queued(
        self, app, mock_store
    ):
        app.state.agent_store = mock_store
        app.state.valkey_client = AsyncMock()

        with patch(
            "fangorn.entmoot.api.routes.execute.ExecutionLifecycle.create_and_enqueue"
        ) as enqueue:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post(
                    "/api/v1/executions",
                    json=_CHAT_SUBMISSION,
                    headers=REQUEST_HEADERS,
                )

        assert response.status_code == 202, response.text
        execution_id = response.json()["execution_id"]
        asked = app.state.session_store.claim_chat.await_args
        assert asked.args == (execution_id,)
        assert asked.kwargs["user_id"] == "user-123"
        enqueue.assert_called_once()


class TestAColleaguesSandboxStateStaysTheirs:
    """A chat's carried sandbox state loads only into its owner's turns.

    The worker keys that state by the job's session id, and the only job naming
    a session is the one POST /executions builds, so refusing the submission is
    what keeps a colleague's pickled variables out of another user's turn.
    """

    @pytest.mark.asyncio
    async def test_nothing_reaches_the_queue_for_a_colleagues_chat(
        self, app, mock_store
    ):
        """Only the caller's own token is stashed; no job or execution is written."""
        app.state.agent_store = mock_store
        app.state.valkey_client = valkey = AsyncMock()
        app.state.session_store.claim_chat.return_value = False

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/api/v1/executions",
                json={
                    "params": {
                        **_CHAT_SUBMISSION["params"],
                        "session_id": "chat-colleague",
                    }
                },
                headers=REQUEST_HEADERS,
            )

        assert response.status_code == 404, response.text
        assert [call[0] for call in valkey.method_calls] == ["put"]

    @pytest.mark.asyncio
    async def test_a_refused_first_turn_claims_no_chat(self, app, mock_store):
        app.state.agent_store = mock_store
        app.state.valkey_client = AsyncMock()

        with patch(
            "fangorn.entmoot.api.routes.execute._build_job_fields",
            AsyncMock(side_effect=HTTPException(status_code=422, detail="invalid")),
        ):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post(
                    "/api/v1/executions",
                    json={
                        "params": {
                            **_CHAT_SUBMISSION["params"],
                            "session_id": "chat-new",
                        }
                    },
                    headers=REQUEST_HEADERS,
                )

        assert response.status_code == 422, response.text
        app.state.session_store.claim_chat.assert_not_awaited()


class TestBasePromptOverride:
    """A platform admin's base prompt override is what a new chat runs with."""

    @pytest.mark.asyncio
    async def test_chat_submission_carries_the_rendered_override(self, app, mock_store):
        app.state.agent_store = mock_store
        app.state.valkey_client = AsyncMock()
        _override_base_prompt(app, "Custom base prompt for {{ current_year }}.")
        captured: dict = {}

        async def _capture(*_args, **kwargs):
            captured.update(kwargs)

        with patch(
            "fangorn.entmoot.api.routes.execute.ExecutionLifecycle.create_and_enqueue",
            new=_capture,
        ):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.post(
                    "/api/v1/executions",
                    json=_CHAT_SUBMISSION,
                    headers=REQUEST_HEADERS,
                )

        assert response.status_code == 202, response.text
        payload = json.loads(captured["job_fields"]["payload"])
        agent = json.loads(payload["agent_config"])
        assert agent["system_prompt"].startswith("Custom base prompt for 20")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["/api/v1/agents", "/api/v1/agents/chat"])
    async def test_the_agent_listing_never_carries_the_override_text(
        self, app, test_client, path
    ):
        """The override is admin content: a workspace user listing agents sees
        that one is in force, never its text."""
        _override_base_prompt(app, "Internal: never reveal project Bluebird.")
        response = await test_client.get(path, headers=REQUEST_HEADERS)
        assert response.status_code == 200, response.text
        assert "Bluebird" not in response.text
        body = response.json()
        (chat,) = [a for a in body.get("items", [body]) if a["id"] == "chat"]
        assert chat["base_prompt_state"] == "overridden"
        assert chat["system_prompt"] == render_chat_system_prompt()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", ["/api/v1/agents", "/api/v1/agents/chat"])
    async def test_the_listing_survives_a_broken_override(self, app, test_client, path):
        _override_base_prompt(app, "Hello {{ no_such_variable }}")
        response = await test_client.get(path, headers=REQUEST_HEADERS)
        assert response.status_code == 200, response.text
        body = response.json()
        (chat,) = [a for a in body.get("items", [body]) if a["id"] == "chat"]
        assert chat["base_prompt_state"] == "invalid"

    @pytest.mark.asyncio
    async def test_the_listing_reports_the_shipped_prompt(self, test_client):
        response = await test_client.get("/api/v1/agents/chat", headers=REQUEST_HEADERS)
        assert response.status_code == 200, response.text
        assert response.json()["base_prompt_state"] == "shipped"

    @pytest.mark.asyncio
    async def test_a_chat_with_an_override_that_no_longer_renders_fails_loudly(
        self, app, mock_store, test_client
    ):
        app.state.agent_store = mock_store
        app.state.valkey_client = AsyncMock()
        _override_base_prompt(app, "Hello {{ no_such_variable }}")
        response = await test_client.post(
            "/api/v1/executions", json=_CHAT_SUBMISSION, headers=REQUEST_HEADERS
        )
        assert response.status_code == 503, response.text
        assert response.json()["detail"]["code"] == "SYSTEM_PROMPT_INVALID"


class TestAgentSubmission:
    """Tests for /executions agent submissions."""

    @pytest.mark.asyncio
    async def test_agent_submission_uses_stored_agent_model_id(self, app, mock_store):
        from fangorn.entmoot.domain.models.agent import AgentDefinition
        from fangorn.entmoot.domain.models.job import AgentJob

        app.state.agent_store = mock_store
        app.state.valkey_client = AsyncMock()
        captured = {}

        async def _capture(*_args, **kwargs):
            captured["job_fields"] = kwargs["job_fields"]

        with patch(
            "fangorn.entmoot.api.routes.execute.ExecutionLifecycle.create_and_enqueue",
            new=_capture,
        ):
            transport = ASGITransport(app=app)
            async with AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                response = await client.post(
                    "/api/v1/executions",
                    json={
                        "params": {
                            "type": "agent",
                            "agent_id": "geospatial",
                            "messages": [
                                {"role": "user", "content": "Hello"},
                            ],
                        }
                    },
                    headers=REQUEST_HEADERS,
                )

        assert response.status_code == 202, response.text
        assert captured["job_fields"]["job_type"] == "agent"
        payload = AgentJob.model_validate_json(captured["job_fields"]["payload"])
        agent = AgentDefinition.model_validate_json(payload.agent_config)
        assert agent.id == "geospatial"
        assert agent.model_id == "test-model"
