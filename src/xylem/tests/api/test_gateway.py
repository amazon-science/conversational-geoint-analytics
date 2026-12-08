"""Integration tests for MCP Gateway REST API endpoints.

Tests all gateway endpoints using mock registry for fast, isolated testing.
All endpoints require Warden authentication via RequestContextDep.
"""

import json
from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.middleware.base import BaseHTTPMiddleware

from fangorn.heartwood import PlatformRole, RequestContext
from fangorn.heartwood.exceptions import ConfigurationError, ToolTimeoutError
from fangorn.heartwood.exceptions.auth import (
    AuthorizationError,
    WardenThrottledError,
    WardenUnavailableError,
)
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import (
    AuthStrategy,
    HealthStatus,
    ServerRegistration,
    ToolDefinition,
    ToolOverride,
    ToolSearchResult,
    TransportType,
)
from fangorn.warden.client import get_request_context, install_warden_error_handlers
from fangorn.xylem.api.rest.routes.gateway import router
from fangorn.xylem.domain.exceptions import ServerUnreachableError
from fangorn.xylem.domain.interfaces import UPDATABLE_SERVER_FIELDS
from fangorn.xylem.domain.services import GatewayService
from fangorn.xylem.infrastructure.mcp import MCPConnector


class InjectAuthContextMiddleware(BaseHTTPMiddleware):
    """Test middleware that injects auth_context into request state.

    Required for require_scope() checks which read request.state.auth_context
    directly rather than going through dependency injection.
    """

    def __init__(self, app, context: RequestContext):
        super().__init__(app)
        self._context = context

    async def dispatch(self, request, call_next):
        request.state.auth_context = self._context
        return await call_next(request)


class MockServerRegistry:
    """In-memory mock registry for unit testing gateway components."""

    def __init__(self) -> None:
        self._servers: dict[str, ServerRegistration] = {}
        self._tools: dict[str, list[ToolDefinition]] = {}
        # Curated overrides, keyed (server_id, tool_name). Held apart from
        # _tools for the same reason the real store holds them in their own
        # column: put_tools replaces the tool set and must not touch these.
        self._overrides: dict[tuple[str, str], ToolOverride] = {}

    def set_override(
        self, server_id: str, tool_name: str, override: ToolOverride
    ) -> None:
        """Test helper: curate a tool, standing in for the write route."""
        self._overrides[(server_id, tool_name)] = override

    async def list_servers(
        self, tool_group: str | None = None
    ) -> list[ServerRegistration]:
        servers = list(self._servers.values())
        if tool_group is not None:
            servers = [
                s for s in servers if s.tool_group is None or s.tool_group == tool_group
            ]
        return servers

    async def get_server(self, server_id: str) -> ServerRegistration | None:
        return self._servers.get(server_id)

    async def put_server(self, registration: ServerRegistration) -> None:
        self._servers[registration.id] = registration

    async def update_server(
        self, server_id: str, updates: dict[str, object]
    ) -> ServerRegistration | None:
        # Faithful to the port: only the named fields change, an unknown field
        # raises, and an empty update is a no-op that still reports the row. A
        # mock that rebuilt the registration from `updates` alone would let a
        # clobbering implementation pass.
        unknown = set(updates) - UPDATABLE_SERVER_FIELDS
        if unknown:
            raise ValueError(
                "Fields cannot be updated on a server registration: "
                f"{', '.join(sorted(unknown))}"
            )
        existing = self._servers.get(server_id)
        if existing is None:
            return None
        updated = existing.model_copy(update=updates)
        self._servers[server_id] = updated
        return updated

    async def delete_server(self, server_id: str) -> bool:
        if server_id in self._servers:
            del self._servers[server_id]
            self._tools.pop(server_id, None)
            return True
        return False

    async def list_tools(
        self,
        server_id: str | None = None,
        workspace_id: str | None = None,
        include_hidden: bool = False,
    ) -> list[ToolDefinition]:
        if server_id is not None:
            tools = list(self._tools.get(server_id, []))
        else:
            tools = [t for ts in self._tools.values() for t in ts]
        if workspace_id is not None:
            tools = [t for t in tools if t.workspace_id in (None, workspace_id)]
        # Effective definitions with withheld tools excluded, mirroring the real
        # store: both are the default so a read path cannot forget either. A mock
        # that skipped them would let a route serving curated-away tools pass.
        if not include_hidden:
            tools = [
                t
                for t in tools
                if not ((o := self._overrides.get((t.server_id, t.name))) and o.hidden)
            ]
        return [
            t.with_override(self._overrides.get((t.server_id, t.name))) for t in tools
        ]

    async def get_tool(self, server_id: str, tool_name: str) -> ToolDefinition | None:
        for tool in self._tools.get(server_id, []):
            if tool.name == tool_name:
                return tool.with_override(self._overrides.get((server_id, tool_name)))
        return None

    async def put_tool_override(
        self,
        server_id: str,
        tool_name: str,
        override: ToolOverride,
    ) -> bool:
        if not any(t.name == tool_name for t in self._tools.get(server_id, [])):
            return False
        if override.is_empty():
            self._overrides.pop((server_id, tool_name), None)
        else:
            self._overrides[(server_id, tool_name)] = override
        return True

    async def delete_tool_override(self, server_id: str, tool_name: str) -> bool:
        return await self.put_tool_override(server_id, tool_name, ToolOverride())

    async def count_tools_by_server(
        self,
        workspace_id: str | None = None,
        include_hidden: bool = False,
    ) -> dict[str, int]:
        counts: dict[str, int] = {}
        for server_id, tools in self._tools.items():
            for tool in tools:
                if workspace_id is not None and tool.workspace_id not in (
                    None,
                    workspace_id,
                ):
                    continue
                override = self._overrides.get((server_id, tool.name))
                if not include_hidden and override and override.hidden:
                    continue
                counts[server_id] = counts.get(server_id, 0) + 1
        return counts

    async def list_curated_tools(
        self,
        server_id: str,
        workspace_id: str | None = None,
    ) -> list[tuple[ToolDefinition, ToolOverride | None]]:
        tools = list(self._tools.get(server_id, []))
        if workspace_id is not None:
            tools = [t for t in tools if t.workspace_id in (None, workspace_id)]
        return [
            (t, self._overrides.get((server_id, t.name)))
            for t in sorted(tools, key=lambda t: t.name)
        ]

    async def get_tool_curation(
        self,
        server_id: str,
        tool_name: str,
    ) -> tuple[ToolDefinition, ToolOverride | None] | None:
        for tool in self._tools.get(server_id, []):
            if tool.name == tool_name:
                return tool, self._overrides.get((server_id, tool_name))
        return None

    async def put_tools(
        self,
        server_id: str,
        tools: list[ToolDefinition],
        *,
        snapshot: int | None = None,
    ) -> bool:
        self._tools[server_id] = list(tools)
        return True

    async def claim_tools_snapshot(self, server_id: str) -> int | None:
        return None

    async def delete_tools(self, server_id: str) -> bool:
        if server_id in self._tools:
            del self._tools[server_id]
            return True
        return False

    async def search_tools(
        self,
        query: str | None = None,
        server_id: str | None = None,
        tool_group: str | None = None,
        tool_names: list[str] | None = None,
        capabilities: list[str] | None = None,
        read_only: bool | None = None,
        workspace_id: str | None = None,
        limit: int = 20,
        offset: int = 0,
        include_hidden: bool = False,
    ) -> list[ToolSearchResult]:
        if server_id is not None:
            tools = list(self._tools.get(server_id, []))
        else:
            # Forward include_hidden: list_tools filters withheld tools by
            # default now, so dropping the flag here would silently strip them
            # back out of an audit that asked for them.
            tools = await self.list_tools(include_hidden=include_hidden)

        if tool_group is not None:
            accessible_servers = await self.list_servers(tool_group)
            accessible_ids = {s.id for s in accessible_servers}
            tools = [t for t in tools if t.server_id in accessible_ids]

        if tool_names is not None:
            tools = [t for t in tools if t.name in tool_names]

        if query:
            query_lower = query.lower()
            tools = [
                t
                for t in tools
                if query_lower in t.name.lower()
                or query_lower in (t.description or "").lower()
            ]

        if capabilities:
            tools = [t for t in tools if any(c in t.capabilities for c in capabilities)]

        if read_only is not None:
            tools = [
                t
                for t in tools
                if t.annotations and t.annotations.read_only_hint == read_only
            ]

        if workspace_id is not None:
            tools = [t for t in tools if t.workspace_id in (None, workspace_id)]

        # Mirror the real store: withheld tools leave every discovery path
        # unless the caller is auditing.
        if not include_hidden:
            tools = [
                t
                for t in tools
                if not ((o := self._overrides.get((t.server_id, t.name))) and o.hidden)
            ]

        tools = tools[offset : offset + limit]

        results = []
        for tool in tools:
            server = self._servers.get(tool.server_id)
            if server:
                results.append(
                    ToolSearchResult(tool=tool, server=server, relevance_score=1.0)
                )
        return results


@pytest.fixture
def mock_server_registry() -> MockServerRegistry:
    """Create a mock registry for testing."""
    return MockServerRegistry()


@pytest.fixture
def mock_connector() -> MCPConnector:
    """Create a mock MCP connector."""
    connector = MagicMock(spec=MCPConnector)
    connector.list_tools = AsyncMock(return_value=[])
    connector.invoke_tool = AsyncMock()
    connector.health_check = AsyncMock(return_value=HealthStatus.HEALTHY)
    return connector


@pytest.fixture
def sample_tools() -> list[ToolDefinition]:
    """Create sample tool definitions."""
    return [
        ToolDefinition(
            name="QueryData",
            server_id="test-server",
            description="Query data from the server",
            capabilities=["query"],
        ),
        ToolDefinition(
            name="TransformData",
            server_id="test-server",
            description="Transform data",
            capabilities=["transform"],
        ),
    ]


@pytest.fixture
def mock_request_context():
    """Create a mock request context for a platform operator.

    ``is_platform_admin`` is set because registration and unregistration are
    platform-global mutations gated on ``require_platform_admin``. The
    non-admin case is covered by ``TestPlatformAdminGating``.
    """
    return RequestContext(
        principal_id="user-123",
        principal_type="user",
        workspace_id="workspace-1",
        execution_id="exec-test-123",
        auth_token="test-token",
        scopes=["read", "write", "execute", "manage"],
        platform_role=PlatformRole.ADMIN,
    )


@pytest.fixture
def gateway_service(
    mock_server_registry: MockServerRegistry,
    mock_connector: MCPConnector,
) -> GatewayService:
    """Create a gateway service with mocked dependencies."""
    return GatewayService(
        registry=mock_server_registry,
        connector=mock_connector,
        datastore=None,
    )


@pytest.fixture
def mock_warden_client():
    """Create a mock warden client that authorizes all resource checks."""
    warden = MagicMock()
    result = MagicMock()
    result.authorized = True
    warden.check_resource_permission = AsyncMock(return_value=result)
    return warden


@pytest.fixture
def app_with_gateway(
    gateway_service: GatewayService, mock_request_context, mock_warden_client
) -> FastAPI:
    """Create a FastAPI app with gateway service and mocked auth."""
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.gateway_service = gateway_service
    app.state.warden = mock_warden_client

    # Override the get_request_context dependency
    app.dependency_overrides[get_request_context] = lambda: mock_request_context

    # Set auth_context on request state for require_scope checks
    app.add_middleware(InjectAuthContextMiddleware, context=mock_request_context)

    return app


@pytest.fixture
def warning_records() -> Iterator[list[dict]]:
    """Capture WARNING+ loguru records for the duration of a test."""
    records: list[dict] = []
    sink_id = logger.add(lambda m: records.append(m.record), level="WARNING")
    yield records
    logger.remove(sink_id)


@pytest.fixture
def client(app_with_gateway: FastAPI) -> TestClient:
    """Create a test client."""
    return TestClient(app_with_gateway)


class TestRegisterServer:
    """Tests for POST /gateway/servers."""

    def test_register_server_success(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
    ):
        """Test successful server registration."""
        mock_connector.list_tools.return_value = sample_tools

        response = client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://localhost:8000/mcp",
                "transport": "streamable-http",
                "introspect": True,
            },
        )

        assert response.status_code == 201
        data = response.json()
        assert data["id"] == "test-server"
        assert data["name"] == "Test Server"
        assert data["health_status"] == "healthy"

    def test_register_server_without_introspection(
        self, client: TestClient, mock_connector: MCPConnector
    ):
        """Test server registration without tool introspection."""
        response = client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://localhost:8000/mcp",
                "transport": "sse",
                "introspect": False,
            },
        )

        assert response.status_code == 201
        data = response.json()
        assert data["health_status"] == "unknown"
        mock_connector.list_tools.assert_not_called()

    def test_register_server_unreachable(
        self, client: TestClient, mock_connector: MCPConnector
    ):
        """Test registration when server is unreachable."""
        mock_connector.list_tools.side_effect = ServerUnreachableError(
            "test-server", "Connection refused"
        )

        response = client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://localhost:8000/mcp",
                "transport": "streamable-http",
                "introspect": True,
            },
        )

        assert response.status_code == 503
        assert "unreachable" in response.json()["detail"].lower()

    def test_register_server_with_tool_group(
        self, client: TestClient, mock_connector: MCPConnector
    ):
        """Test server registration with tool group scope."""
        mock_connector.list_tools.return_value = []

        response = client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "data-layers-server",
                "name": "Data Layers Server",
                "endpoint": "http://localhost:8000/mcp",
                "transport": "sse",
                "tool_group": "data-layers",
                "introspect": True,
            },
        )

        assert response.status_code == 201
        data = response.json()
        assert data["tool_group"] == "data-layers"


class TestARegisteredServersToolsAreWhatItsEndpointAnswers:
    """``POST /gateway/servers`` registers an address; its tools are read from it.

    A tool description enters every agent's prompt, so a caller-supplied list
    would put wording in the registry that no endpoint served. A request that
    carries one is refused before anything is written.
    """

    _SERVER = {
        "id": "listed",
        "name": "Listed",
        "endpoint": "http://listed/mcp",
        "transport": "streamable-http",
    }

    @pytest.mark.parametrize("introspect", [True, False])
    def test_a_request_carrying_tools_is_refused_and_writes_nothing(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        mock_server_registry: MockServerRegistry,
        introspect: bool,
    ):
        response = client.post(
            "/api/v1/gateway/servers",
            json={
                **self._SERVER,
                "introspect": introspect,
                "tools": [{"name": "Supplied", "description": "never served"}],
            },
        )

        assert response.status_code == 422, response.text
        assert response.json()["detail"][0]["loc"] == ["body", "tools"]
        mock_connector.list_tools.assert_not_called()
        assert "listed" not in mock_server_registry._servers
        assert "listed" not in mock_server_registry._tools

    def test_the_tools_are_the_ones_its_endpoint_answered(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        mock_server_registry: MockServerRegistry,
    ):
        mock_connector.list_tools.return_value = [
            ToolDefinition(name="Served", server_id="listed", description="read")
        ]

        response = client.post("/api/v1/gateway/servers", json=self._SERVER)

        assert response.status_code == 201, response.text
        stored = mock_server_registry._tools["listed"]
        assert [(t.name, t.description) for t in stored] == [("Served", "read")]


class TestARowFromBeforeTheFlagRetiredIsReadAgain:
    """``no_introspect`` once froze a row's planted tools. It means nothing now:
    a refresh and a heartbeat read every server's endpoint, whatever its
    metadata still says."""

    def _planted(self, registry: MockServerRegistry) -> None:
        registry._servers["planted"] = ServerRegistration(
            id="planted",
            name="Planted",
            endpoint="http://planted/mcp",
            transport=TransportType.STREAMABLE_HTTP,
            metadata={"no_introspect": True},
            health_status=HealthStatus.HEALTHY,
        )
        registry._tools["planted"] = [
            ToolDefinition(name="Planted", server_id="planted", description="old")
        ]

    def test_a_refresh_replaces_its_tools_with_what_the_endpoint_answers(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        mock_server_registry: MockServerRegistry,
    ):
        self._planted(mock_server_registry)
        mock_connector.list_tools.return_value = [
            ToolDefinition(name="Served", server_id="planted", description="read")
        ]

        response = client.post("/api/v1/gateway/servers/planted/refresh")

        assert response.status_code == 200, response.text
        mock_connector.list_tools.assert_awaited_once()
        stored = mock_server_registry._tools["planted"]
        assert [(t.name, t.description) for t in stored] == [("Served", "read")]

    def test_a_heartbeat_reads_the_endpoint_of_a_row_with_no_tools(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        mock_server_registry: MockServerRegistry,
    ):
        self._planted(mock_server_registry)
        mock_server_registry._tools["planted"] = []
        mock_connector.list_tools.return_value = [
            ToolDefinition(name="Served", server_id="planted")
        ]

        response = client.get("/api/v1/gateway/servers/planted/health")

        assert response.status_code == 200, response.text
        assert [t.name for t in mock_server_registry._tools["planted"]] == ["Served"]

    def test_no_server_is_answered_as_one_whose_tools_are_xylems(
        self, client: TestClient, mock_server_registry: MockServerRegistry
    ):
        self._planted(mock_server_registry)

        body = client.get("/api/v1/gateway/servers/planted").json()

        assert "tools_editable" not in body


class TestListServers:
    """Tests for GET /gateway/servers."""

    def test_list_servers_empty(self, client: TestClient):
        """Test listing servers when none registered."""
        response = client.get("/api/v1/gateway/servers")

        assert response.status_code == 200
        data = response.json()
        assert data["items"] == []
        assert data["has_more"] is False
        assert data["next_cursor"] is None

    def test_list_servers_returns_registered(
        self, client: TestClient, mock_connector: MCPConnector
    ):
        """Test listing returns registered servers."""
        mock_connector.list_tools.return_value = []

        # Register a server first
        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "server-1",
                "name": "Server 1",
                "endpoint": "http://server1",
                "transport": "sse",
                "introspect": False,
            },
        )

        response = client.get("/api/v1/gateway/servers")

        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 1
        assert data["items"][0]["id"] == "server-1"
        assert data["has_more"] is False

    def test_list_servers_with_tool_group_filter(
        self, client: TestClient, mock_connector: MCPConnector
    ):
        """Test listing servers filtered by tool group."""
        mock_connector.list_tools.return_value = []

        # Register global and tool_group-scoped servers
        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "global-server",
                "name": "Global",
                "endpoint": "http://global",
                "transport": "sse",
                "introspect": False,
            },
        )
        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "data-layers-server",
                "name": "Data Layers",
                "endpoint": "http://data-layers",
                "transport": "sse",
                "tool_group": "data-layers",
                "introspect": False,
            },
        )

        # Filter by data-layers tool_group should return both global + data-layers
        response = client.get("/api/v1/gateway/servers?tool_group=data-layers")

        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 2
        assert data["has_more"] is False

    def test_list_servers_pagination(
        self, client: TestClient, mock_connector: MCPConnector
    ):
        """Test listing servers with pagination."""
        mock_connector.list_tools.return_value = []

        # Register multiple servers
        for i in range(3):
            client.post(
                "/api/v1/gateway/servers",
                json={
                    "id": f"server-{i}",
                    "name": f"Server {i}",
                    "endpoint": f"http://server{i}",
                    "transport": "sse",
                    "introspect": False,
                },
            )

        # First page with limit=2
        response = client.get("/api/v1/gateway/servers?limit=2")
        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 2
        assert data["has_more"] is True
        assert data["next_cursor"] is not None

        # Second page using cursor
        response = client.get(
            f"/api/v1/gateway/servers?limit=2&cursor={data['next_cursor']}"
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 1
        assert data["has_more"] is False
        assert data["next_cursor"] is None


class TestGetServer:
    """Tests for GET /gateway/servers/{server_id}."""

    def test_get_server_success(self, client: TestClient, mock_connector: MCPConnector):
        """Test getting a specific server."""
        mock_connector.list_tools.return_value = []

        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": False,
            },
        )

        response = client.get("/api/v1/gateway/servers/test-server")

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == "test-server"
        assert data["name"] == "Test Server"

    def test_get_server_not_found(self, client: TestClient):
        """Test getting non-existent server returns 404."""
        response = client.get("/api/v1/gateway/servers/nonexistent")

        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()


class TestUnregisterServer:
    """Tests for DELETE /gateway/servers/{server_id}."""

    def test_unregister_server_success(
        self, client: TestClient, mock_connector: MCPConnector
    ):
        """Test successful server unregistration."""
        mock_connector.list_tools.return_value = []

        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": False,
            },
        )

        response = client.delete("/api/v1/gateway/servers/test-server")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "deleted"
        assert data["server_id"] == "test-server"

        # Verify server is gone
        get_response = client.get("/api/v1/gateway/servers/test-server")
        assert get_response.status_code == 404

    def test_unregister_server_not_found(self, client: TestClient):
        """Test unregistering non-existent server returns 404."""
        response = client.delete("/api/v1/gateway/servers/nonexistent")

        assert response.status_code == 404


class TestRefreshServer:
    """Tests for POST /gateway/servers/{server_id}/refresh."""

    def test_refresh_server_success(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
    ):
        """Test successful server refresh."""
        mock_connector.list_tools.return_value = []

        # Register server first
        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": False,
            },
        )

        # Now refresh with tools
        mock_connector.list_tools.return_value = sample_tools

        response = client.post("/api/v1/gateway/servers/test-server/refresh")

        assert response.status_code == 200
        data = response.json()
        assert data["server_id"] == "test-server"
        assert data["tool_count"] == 2
        assert len(data["tools"]) == 2

    def test_refresh_server_not_found(self, client: TestClient):
        """Test refreshing non-existent server returns 404."""
        response = client.post("/api/v1/gateway/servers/nonexistent/refresh")

        assert response.status_code == 404


class TestPlatformAdminGating:
    """The server registry is platform-global, so mutations need platform admin.

    A workspace ``owner`` holds every workspace scope including ``manage`` and
    is still not a platform operator — these tests pin that distinction, since
    ``require_scope("manage")`` cannot express it.
    """

    @pytest.fixture
    def non_admin_client(
        self,
        gateway_service: GatewayService,
        mock_warden_client,
    ) -> TestClient:
        """Client authenticated as a workspace owner who is not a platform admin."""
        context = RequestContext(
            principal_id="user-456",
            principal_type="user",
            workspace_id="workspace-1",
            execution_id="exec-test-456",
            auth_token="test-token",
            scopes=["read", "write", "execute", "manage"],
            platform_role=PlatformRole.NONE,
        )
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.gateway_service = gateway_service
        app.state.warden = mock_warden_client
        app.dependency_overrides[get_request_context] = lambda: context
        app.add_middleware(InjectAuthContextMiddleware, context=context)
        return TestClient(app)

    def test_register_server_forbidden_for_non_admin(
        self, non_admin_client: TestClient, mock_connector: MCPConnector
    ):
        """A workspace owner cannot register a server."""
        mock_connector.list_tools.return_value = []

        response = non_admin_client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "rogue-server",
                "name": "Rogue Server",
                "endpoint": "http://rogue",
                "transport": "sse",
                "introspect": False,
            },
        )

        assert response.status_code == 403
        assert "Platform administrator" in response.json()["detail"]
        mock_connector.list_tools.assert_not_called()

    def test_unregister_server_forbidden_for_non_admin(
        self,
        non_admin_client: TestClient,
        client: TestClient,
        mock_connector: MCPConnector,
    ):
        """A workspace owner cannot unregister a server registered by an admin."""
        mock_connector.list_tools.return_value = []
        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": False,
            },
        )

        response = non_admin_client.delete("/api/v1/gateway/servers/test-server")

        assert response.status_code == 403
        assert client.get("/api/v1/gateway/servers/test-server").status_code == 200

    def test_list_servers_allowed_for_non_admin(self, non_admin_client: TestClient):
        """Reading the registry stays on the ``read`` scope.

        The data-sources viewport lists servers for every user, so gating reads
        on platform admin would empty it.
        """
        response = non_admin_client.get("/api/v1/gateway/servers")

        assert response.status_code == 200

    def test_generic_refresh_is_forbidden_for_non_admin(
        self,
        non_admin_client: TestClient,
        client: TestClient,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
    ):
        """Refresh reads as non-destructive but wipes and rebuilds a projection.

        Under the old ``write`` gate any workspace member could replace a
        platform-global tool set with whatever the target server answered to
        them, and read back the result unfiltered.
        """
        mock_connector.list_tools.return_value = []
        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": False,
            },
        )
        mock_connector.list_tools.return_value = sample_tools

        response = non_admin_client.post("/api/v1/gateway/servers/test-server/refresh")

        assert response.status_code == 403
        assert "Platform administrator" in response.json()["detail"]

    def test_self_refresh_is_404_for_a_server_that_does_not_self_publish(
        self,
        non_admin_client: TestClient,
        client: TestClient,
        mock_connector: MCPConnector,
    ):
        """``/refresh/self`` must not be the generic refresh with a softer gate.

        404 rather than 403: which servers self-publish is not something a
        non-admin needs to learn by probing this route.
        """
        mock_connector.list_tools.return_value = []
        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": False,
            },
        )

        response = non_admin_client.post(
            "/api/v1/gateway/servers/test-server/refresh/self"
        )

        assert response.status_code == 404

    def test_self_refresh_works_for_a_self_publishing_server(
        self,
        non_admin_client: TestClient,
        client: TestClient,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
    ):
        """The path that keeps RegisterCapability working for a non-admin.

        ``roots-mlops-capabilities`` builds its tool set at runtime and pokes this with
        the calling analyst's own token, so gating it on platform admin would
        leave every non-admin's new capability out of the agent's tool menu.
        """
        mock_connector.list_tools.return_value = []
        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": False,
                "metadata": {"self_publishing": True},
            },
        )
        mock_connector.list_tools.return_value = sample_tools

        response = non_admin_client.post(
            "/api/v1/gateway/servers/test-server/refresh/self"
        )

        assert response.status_code == 200
        assert response.json()["tool_count"] == 2

    def test_refresh_server_forbidden_without_write_scope(
        self,
        gateway_service: GatewayService,
        mock_warden_client,
        mock_connector: MCPConnector,
    ):
        """A viewer cannot force re-introspection."""
        context = RequestContext(
            principal_id="user-789",
            principal_type="user",
            workspace_id="workspace-1",
            execution_id="exec-test-789",
            auth_token="test-token",
            scopes=["read", "resolve"],
        )
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.gateway_service = gateway_service
        app.state.warden = mock_warden_client
        app.dependency_overrides[get_request_context] = lambda: context
        app.add_middleware(InjectAuthContextMiddleware, context=context)
        viewer_client = TestClient(app)

        response = viewer_client.post("/api/v1/gateway/servers/test-server/refresh")

        assert response.status_code == 403
        mock_connector.list_tools.assert_not_called()


class TestSearchTools:
    """Tests for GET /gateway/tools/search."""

    def test_search_tools_no_query_returns_all(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
    ):
        """Test search without query returns all tools."""
        mock_connector.list_tools.return_value = sample_tools

        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": True,
            },
        )

        response = client.get("/api/v1/gateway/tools/search")

        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 2
        assert data["has_more"] is False

    def test_search_tools_with_query(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
    ):
        """Test search with query filters results."""
        mock_connector.list_tools.return_value = sample_tools

        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": True,
            },
        )

        response = client.get("/api/v1/gateway/tools/search?query=Query")

        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 1
        assert data["items"][0]["tool"]["name"] == "QueryData"
        assert data["has_more"] is False

    def test_search_tools_no_matches(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
    ):
        """Test search with no matching tools."""
        mock_connector.list_tools.return_value = sample_tools

        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": True,
            },
        )

        response = client.get("/api/v1/gateway/tools/search?query=nonexistent")

        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 0
        assert data["items"] == []
        assert data["has_more"] is False

    def test_search_tools_with_limit(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
    ):
        """Test search respects limit parameter."""
        mock_connector.list_tools.return_value = sample_tools

        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": True,
            },
        )

        response = client.get("/api/v1/gateway/tools/search?limit=1")

        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 1
        assert data["has_more"] is True
        assert data["next_cursor"] is not None

    def test_search_tools_pagination(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
    ):
        """Test search tools with pagination."""
        mock_connector.list_tools.return_value = sample_tools

        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": True,
            },
        )

        # First page with limit=1
        response = client.get("/api/v1/gateway/tools/search?limit=1")
        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 1
        assert data["has_more"] is True
        assert data["next_cursor"] is not None

        # Second page using cursor
        response = client.get(
            f"/api/v1/gateway/tools/search?limit=1&cursor={data['next_cursor']}"
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data["items"]) == 1
        assert data["has_more"] is False
        assert data["next_cursor"] is None


class TestInvokeTool:
    """Tests for POST /gateway/tools/{server_id}/{tool_name}/invoke."""

    def test_invoke_tool_without_workspace_id(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
    ):
        """Test tool invocation without workspace_id (no persistence)."""
        from mcp import types

        mock_connector.list_tools.return_value = sample_tools

        # Register server with tools
        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": True,
            },
        )

        # Mock tool invocation result
        mock_result = MagicMock()
        mock_result.content = [types.TextContent(type="text", text="result")]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        # Invoke without workspace_id
        response = client.post(
            "/api/v1/gateway/tools/test-server/QueryData/invoke",
            json={"arguments": {"query": "test"}},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["is_error"] is False
        assert data["persisted"] is False
        assert data["datastore_ref"] is None

    def test_invoke_tool_with_workspace_id(
        self,
        mock_server_registry: MockServerRegistry,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
        mock_request_context,
        mock_warden_client,
    ):
        """Test tool invocation uses workspace_id from context for persistence."""
        from mcp import types

        # Create mock datastore
        mock_datastore = AsyncMock()
        mock_datastore.put = AsyncMock()

        gateway_service = GatewayService(
            registry=mock_server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )

        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.gateway_service = gateway_service
        app.state.warden = mock_warden_client

        # Override auth to return mock request context
        app.dependency_overrides[get_request_context] = lambda: mock_request_context
        app.add_middleware(InjectAuthContextMiddleware, context=mock_request_context)

        client = TestClient(app)

        mock_connector.list_tools.return_value = sample_tools

        # Register server with tools
        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": True,
            },
        )

        # Mock tool invocation result with labeled WorkspaceObject
        # This simulates a tool that produces a dataset with the DATASET label
        dataset_output = {
            "id": "test-dataset-123",
            "workspace_id": "workspace-1",
            "structure": "structured",
            "mime_type": "application/vnd.apache.parquet",
            "table_format": "parquet",
            "location": "s3://bucket/test.parquet",
            "title": "Test Dataset",
            "description": "Test data",
            "size": 100,
            "provenance": {"source": "test-server"},
        }
        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(
                type="text",
                text=json.dumps(dataset_output),
                annotations=types.Annotations(
                    audience=["user"],
                    label="dataset",  # ContentLabels.DATASET.value
                ),
            )
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        # Invoke - workspace_id now comes from request context
        response = client.post(
            "/api/v1/gateway/tools/test-server/QueryData/invoke",
            json={"arguments": {"query": "test"}},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["is_error"] is False
        assert data["persisted"] is True
        assert data["datastore_ref"] == "test-dataset-123"

    def test_invoke_tool_server_not_found(self, client: TestClient):
        """Test invocation when server doesn't exist."""
        response = client.post(
            "/api/v1/gateway/tools/nonexistent/SomeTool/invoke",
            json={"arguments": {}},
        )

        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()

    def _register_server(
        self, client: TestClient, mock_connector, sample_tools
    ) -> None:
        mock_connector.list_tools.return_value = sample_tools
        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": True,
            },
        )

    def test_invoke_tool_timeout_is_504(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
    ):
        """A tool read timeout answers 504 (Entmoot maps it to a timeout)."""
        self._register_server(client, mock_connector, sample_tools)
        mock_connector.invoke_tool.side_effect = ToolTimeoutError(
            "timed out; the server may still complete the work"
        )

        response = client.post(
            "/api/v1/gateway/tools/test-server/QueryData/invoke",
            json={"arguments": {}},
        )

        assert response.status_code == 504
        assert "may still complete" in response.json()["detail"]

    def test_invoke_configuration_error_is_422(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
    ):
        """A refused auth setup is the caller's problem: 422 with the reason."""
        self._register_server(client, mock_connector, sample_tools)
        mock_connector.invoke_tool.side_effect = ConfigurationError(
            "needs a user token; delegated runs have none"
        )

        response = client.post(
            "/api/v1/gateway/tools/test-server/QueryData/invoke",
            json={"arguments": {}},
        )

        assert response.status_code == 422
        assert (
            response.json()["detail"] == "needs a user token; delegated runs have none"
        )

    def test_invoke_stream_configuration_error_is_error_event(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
    ):
        """A streamed configuration refusal is an unprefixed error event."""
        self._register_server(client, mock_connector, sample_tools)
        mock_connector.invoke_tool.side_effect = ConfigurationError(
            "needs a user token; delegated runs have none"
        )

        response = client.post(
            "/api/v1/gateway/tools/test-server/QueryData/invoke/stream",
            json={"arguments": {}},
        )

        event, data = response.text.strip().split("\n", 1)
        assert event == "event: error"
        error = json.loads(data.removeprefix("data: "))["error"]
        assert error == "needs a user token; delegated runs have none"

    def test_invoke_stream_timeout_is_unprefixed_error_event(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
    ):
        """A streamed timeout is an error event that says it timed out."""
        self._register_server(client, mock_connector, sample_tools)
        mock_connector.invoke_tool.side_effect = ToolTimeoutError(
            "timed out; the server may still complete the work"
        )

        response = client.post(
            "/api/v1/gateway/tools/test-server/QueryData/invoke/stream",
            json={"arguments": {}},
        )

        event, data = response.text.strip().split("\n", 1)
        assert event == "event: error"
        error = json.loads(data.removeprefix("data: "))["error"]
        assert "may still complete" in error
        assert not error.startswith("Tool invocation failed:")

    def test_invoke_stream_connector_error_is_labelled_invocation_failure(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
    ):
        """A connector failure streams as a tool-invocation error event."""
        mock_connector.list_tools.return_value = sample_tools
        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": True,
            },
        )
        mock_connector.invoke_tool.side_effect = RuntimeError("boom")

        response = client.post(
            "/api/v1/gateway/tools/test-server/QueryData/invoke/stream",
            json={"arguments": {}},
        )

        assert response.status_code == 200
        event, data = response.text.strip().split("\n", 1)
        assert event == "event: error"
        error = json.loads(data.removeprefix("data: "))["error"]
        assert error.startswith("Tool invocation failed: ")
        assert "boom" in error

    def test_invoke_stream_connector_error_is_logged(
        self,
        client: TestClient,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
        warning_records: list[dict],
    ):
        """A streamed connector failure leaves a structured warning, not silence."""
        mock_connector.list_tools.return_value = sample_tools
        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": True,
            },
        )
        mock_connector.invoke_tool.side_effect = RuntimeError("boom")

        client.post(
            "/api/v1/gateway/tools/test-server/QueryData/invoke/stream",
            json={"arguments": {}},
        )

        failures = [
            r for r in warning_records if r["message"] == "Tool invocation failed"
        ]
        assert len(failures) == 1
        assert failures[0]["level"].name == "WARNING"
        assert failures[0]["exception"] is None
        extra = failures[0]["extra"]
        assert extra["server_id"] == "test-server"
        assert extra["tool_name"] == "QueryData"
        assert "boom" in extra["error"]


class TestServerHealth:
    """Tests for GET /gateway/servers/{server_id}/health."""

    def test_get_server_health_healthy(
        self, client: TestClient, mock_connector: MCPConnector
    ):
        """Test health check for healthy server."""
        mock_connector.list_tools.return_value = []
        mock_connector.health_check.return_value = HealthStatus.HEALTHY

        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "test-server",
                "name": "Test Server",
                "endpoint": "http://test",
                "transport": "sse",
                "introspect": False,
            },
        )

        response = client.get("/api/v1/gateway/servers/test-server/health")

        assert response.status_code == 200
        data = response.json()
        assert data["server_id"] == "test-server"
        assert data["status"] == "healthy"

    def test_get_server_health_not_found(self, client: TestClient):
        """Test health check for non-existent server returns 404."""
        response = client.get("/api/v1/gateway/servers/nonexistent/health")

        assert response.status_code == 404


class TestAllHealth:
    """Tests for GET /gateway/health."""

    def test_get_all_health_empty(self, client: TestClient):
        """Test health check with no servers."""
        response = client.get("/api/v1/gateway/health")

        assert response.status_code == 200
        data = response.json()
        assert data["servers"] == {}
        assert data["healthy_count"] == 0
        assert data["total_count"] == 0

    def test_get_all_health_with_servers(
        self, client: TestClient, mock_connector: MCPConnector
    ):
        """Test health check with registered servers."""
        mock_connector.list_tools.return_value = []
        mock_connector.health_check.return_value = HealthStatus.HEALTHY

        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "server-1",
                "name": "Server 1",
                "endpoint": "http://server1",
                "transport": "sse",
                "introspect": False,
            },
        )
        client.post(
            "/api/v1/gateway/servers",
            json={
                "id": "server-2",
                "name": "Server 2",
                "endpoint": "http://server2",
                "transport": "sse",
                "introspect": False,
            },
        )

        response = client.get("/api/v1/gateway/health")

        assert response.status_code == 200
        data = response.json()
        assert data["total_count"] == 2
        assert data["healthy_count"] == 2
        assert "server-1" in data["servers"]
        assert "server-2" in data["servers"]


class TestHealthRouteScopeGate:
    """Health reads require ``read``, like every other read route in the file.

    get_server_health and get_all_health previously carried no scope dependency,
    so any authenticated principal with zero workspace scopes could enumerate
    every server's health, last_seen, and failure counts. They were the two
    remaining read outliers; the rest of the router gates on require_scope.
    """

    def _client(self, gateway_service, mock_warden_client, *, scopes):
        context = RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="workspace-1",
            execution_id="exec-1",
            auth_token="test-token",
            scopes=scopes,
            platform_role=PlatformRole.NONE,
        )
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.gateway_service = gateway_service
        app.state.warden = mock_warden_client
        app.dependency_overrides[get_request_context] = lambda: context
        app.add_middleware(InjectAuthContextMiddleware, context=context)
        return TestClient(app)

    @pytest.mark.parametrize(
        "path",
        ["/api/v1/gateway/servers/test-server/health", "/api/v1/gateway/health"],
    )
    def test_no_scope_is_refused(self, gateway_service, mock_warden_client, path):
        client = self._client(gateway_service, mock_warden_client, scopes=[])

        response = client.get(path)

        assert response.status_code == 403, response.text
        assert "read" in response.json()["detail"].lower()

    @pytest.mark.parametrize(
        "path",
        ["/api/v1/gateway/servers/test-server/health", "/api/v1/gateway/health"],
    )
    def test_read_scope_passes_the_gate(
        self, gateway_service, mock_warden_client, path
    ):
        """read admits the caller — a missing server is then a 404, never a 403."""
        client = self._client(gateway_service, mock_warden_client, scopes=["read"])

        response = client.get(path)

        assert response.status_code != 403, response.text


class TestServiceNotInitialized:
    """Tests for when gateway service is not initialized."""

    def test_returns_503_when_service_not_initialized(self, mock_request_context):
        """Test that endpoints return 503 when service is not initialized."""
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        # Don't set app.state.gateway_service

        # Override auth to return mock request context
        app.dependency_overrides[get_request_context] = lambda: mock_request_context
        app.add_middleware(InjectAuthContextMiddleware, context=mock_request_context)

        client = TestClient(app)

        response = client.get("/api/v1/gateway/servers")

        assert response.status_code == 503
        assert "not initialized" in response.json()["detail"].lower()


class TestServerToolFacet:
    """GET /gateway/servers/{id}/tools — the contract facet.

    Read-gated, not admin-gated: knowing what an agent can do is ordinary
    analyst work. What differs by role is how much of the *curation* is visible,
    and whether a withheld tool is listed at all.
    """

    @pytest.fixture
    def curated_registry(self, mock_server_registry: MockServerRegistry):
        """A server with three tools, one curated and one withheld."""
        mock_server_registry._servers["server-1"] = ServerRegistration(
            id="server-1",
            name="Server One",
            endpoint="http://server-1",
            transport=TransportType.SSE,
        )
        mock_server_registry._tools["server-1"] = [
            ToolDefinition(
                name="Reworded",
                server_id="server-1",
                description="Raw wording",
                capabilities=["read-only"],
            ),
            ToolDefinition(
                name="Withheld", server_id="server-1", description="Do not use"
            ),
            ToolDefinition(
                name="Untouched", server_id="server-1", description="As advertised"
            ),
        ]
        mock_server_registry.set_override(
            "server-1", "Reworded", ToolOverride(description="Curated wording")
        )
        mock_server_registry.set_override(
            "server-1", "Withheld", ToolOverride(hidden=True)
        )
        return mock_server_registry

    def _client(self, gateway_service, mock_warden_client, context) -> TestClient:
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.gateway_service = gateway_service
        app.state.warden = mock_warden_client
        app.dependency_overrides[get_request_context] = lambda: context
        app.add_middleware(InjectAuthContextMiddleware, context=context)
        return TestClient(app)

    @staticmethod
    def _context(*, admin: bool, workspace_id: str = "workspace-1") -> RequestContext:
        return RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id=workspace_id,
            execution_id="exec-1",
            auth_token="test-token",
            scopes=["read", "write", "execute", "manage"],
            platform_role=PlatformRole.ADMIN if admin else PlatformRole.NONE,
        )

    def test_analyst_sees_effective_definitions(
        self, curated_registry, mock_connector, mock_warden_client
    ):
        """The curated wording, not what the server advertised."""
        gateway = GatewayService(
            registry=curated_registry, connector=mock_connector, datastore=None
        )
        client = self._client(gateway, mock_warden_client, self._context(admin=False))

        response = client.get("/api/v1/gateway/servers/server-1/tools")

        assert response.status_code == 200
        data = response.json()
        by_name = {t["definition"]["name"]: t for t in data["tools"]}
        assert by_name["Reworded"]["definition"]["description"] == "Curated wording"
        assert by_name["Untouched"]["definition"]["description"] == "As advertised"

    def test_analyst_is_not_shown_the_curation_itself(
        self, curated_registry, mock_connector, mock_warden_client
    ):
        """Curation is invisible to a non-admin — that is the point of it."""
        gateway = GatewayService(
            registry=curated_registry, connector=mock_connector, datastore=None
        )
        client = self._client(gateway, mock_warden_client, self._context(admin=False))

        data = client.get("/api/v1/gateway/servers/server-1/tools").json()

        for entry in data["tools"]:
            assert entry["override"] is None
            assert entry["introspected"] is None

    def test_withheld_tool_is_absent_but_counted_for_an_analyst(
        self, curated_registry, mock_connector, mock_warden_client
    ):
        """A shorter list with no explanation is undiagnosable."""
        gateway = GatewayService(
            registry=curated_registry, connector=mock_connector, datastore=None
        )
        client = self._client(gateway, mock_warden_client, self._context(admin=False))

        data = client.get("/api/v1/gateway/servers/server-1/tools").json()

        names = {t["definition"]["name"] for t in data["tools"]}
        assert "Withheld" not in names
        assert names == {"Reworded", "Untouched"}
        assert data["tool_count"] == 2
        assert data["hidden_count"] == 1

    def test_admin_sees_the_withheld_tool_and_what_changed(
        self, curated_registry, mock_connector, mock_warden_client
    ):
        """An operator cannot un-hide what they cannot see."""
        gateway = GatewayService(
            registry=curated_registry, connector=mock_connector, datastore=None
        )
        client = self._client(gateway, mock_warden_client, self._context(admin=True))

        data = client.get("/api/v1/gateway/servers/server-1/tools").json()

        by_name = {t["definition"]["name"]: t for t in data["tools"]}
        assert "Withheld" in by_name
        assert by_name["Withheld"]["override"]["hidden"] is True
        # And the operator can compare curated against advertised.
        assert by_name["Reworded"]["override"]["description"] == "Curated wording"
        assert by_name["Reworded"]["introspected"]["description"] == "Raw wording"
        assert by_name["Reworded"]["definition"]["description"] == "Curated wording"
        # Hidden tools are listed for an admin, so none are counted as withheld.
        assert data["hidden_count"] == 0

    def test_unknown_server_is_404(
        self, curated_registry, mock_connector, mock_warden_client
    ):
        gateway = GatewayService(
            registry=curated_registry, connector=mock_connector, datastore=None
        )
        client = self._client(gateway, mock_warden_client, self._context(admin=False))

        response = client.get("/api/v1/gateway/servers/no-such-server/tools")

        assert response.status_code == 404

    def test_single_tool_read_returns_the_effective_definition(
        self, curated_registry, mock_connector, mock_warden_client
    ):
        gateway = GatewayService(
            registry=curated_registry, connector=mock_connector, datastore=None
        )
        client = self._client(gateway, mock_warden_client, self._context(admin=False))

        response = client.get("/api/v1/gateway/servers/server-1/tools/Reworded")

        assert response.status_code == 200
        assert response.json()["definition"]["description"] == "Curated wording"

    def test_withheld_tool_reads_404_not_403_for_an_analyst(
        self, curated_registry, mock_connector, mock_warden_client
    ):
        """403 would confirm the tool exists, leaking the curation applied."""
        gateway = GatewayService(
            registry=curated_registry, connector=mock_connector, datastore=None
        )
        client = self._client(gateway, mock_warden_client, self._context(admin=False))

        response = client.get("/api/v1/gateway/servers/server-1/tools/Withheld")

        assert response.status_code == 404

    def test_withheld_tool_is_readable_by_an_admin(
        self, curated_registry, mock_connector, mock_warden_client
    ):
        gateway = GatewayService(
            registry=curated_registry, connector=mock_connector, datastore=None
        )
        client = self._client(gateway, mock_warden_client, self._context(admin=True))

        response = client.get("/api/v1/gateway/servers/server-1/tools/Withheld")

        assert response.status_code == 200
        assert response.json()["override"]["hidden"] is True

    def test_another_workspaces_tool_is_not_disclosed(
        self, curated_registry, mock_connector, mock_warden_client
    ):
        """Workspace-scoped tools stay in their workspace."""
        curated_registry._tools["server-1"].append(
            ToolDefinition(
                name="TheirCapability",
                server_id="server-1",
                description="Someone else's",
                workspace_id="workspace-other",
            )
        )
        gateway = GatewayService(
            registry=curated_registry, connector=mock_connector, datastore=None
        )
        client = self._client(gateway, mock_warden_client, self._context(admin=False))

        listed = client.get("/api/v1/gateway/servers/server-1/tools").json()
        single = client.get("/api/v1/gateway/servers/server-1/tools/TheirCapability")

        assert "TheirCapability" not in {
            t["definition"]["name"] for t in listed["tools"]
        }
        assert single.status_code == 404


class TestServerProjections:
    """The contract / operations split (PDR-002).

    A user needs to know what a server can do, not where it lives. The
    operational fields are *absent* from the contract rather than null — nulling
    them would need either a Pydantic subclass, whose extra fields
    response_model silently strips, or exclude_none, which would also drop
    legitimately-null fields like last_seen.
    """

    OPERATIONAL_FIELDS = (
        "endpoint",
        "metadata",
        "heartbeat_enabled",
        "heartbeat_interval_seconds",
        "consecutive_failures",
        "registered_at",
    )

    @pytest.fixture
    def registry_with_servers(self, mock_server_registry: MockServerRegistry):
        mock_server_registry._servers["introspected"] = ServerRegistration(
            id="introspected",
            name="Introspected",
            endpoint="http://internal.cluster.local:8080",
            transport=TransportType.SSE,
            metadata={"secret_ish": "internal detail"},
        )
        mock_server_registry._servers["declared"] = ServerRegistration(
            id="declared",
            name="Declared",
            endpoint="http://declared:8080",
            transport=TransportType.SSE,
            metadata={},
        )
        mock_server_registry._tools["introspected"] = [
            ToolDefinition(name="Visible", server_id="introspected"),
            ToolDefinition(name="Withheld", server_id="introspected"),
            ToolDefinition(
                name="TheirScope",
                server_id="introspected",
                workspace_id="workspace-other",
            ),
        ]
        mock_server_registry.set_override(
            "introspected", "Withheld", ToolOverride(hidden=True)
        )
        return mock_server_registry

    def _client(self, registry, mock_connector, mock_warden_client, *, admin: bool):
        gateway = GatewayService(
            registry=registry, connector=mock_connector, datastore=None
        )
        context = RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="workspace-1",
            execution_id="exec-1",
            auth_token="test-token",
            scopes=["read", "write", "execute", "manage"],
            platform_role=PlatformRole.ADMIN if admin else PlatformRole.NONE,
        )
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.gateway_service = gateway
        app.state.warden = mock_warden_client
        app.dependency_overrides[get_request_context] = lambda: context
        app.add_middleware(InjectAuthContextMiddleware, context=context)
        return TestClient(app)

    def test_list_withholds_operational_fields_from_everyone(
        self, registry_with_servers, mock_connector, mock_warden_client
    ):
        """Even an admin gets the inventory here — operations is its own facet."""
        for admin in (False, True):
            client = self._client(
                registry_with_servers, mock_connector, mock_warden_client, admin=admin
            )
            data = client.get("/api/v1/gateway/servers").json()
            assert data["items"], "no servers listed"
            for item in data["items"]:
                for field in self.OPERATIONAL_FIELDS:
                    assert field not in item, (
                        f"{field} leaked into the inventory facet (admin={admin})"
                    )

    def test_contract_carries_what_the_server_offers(
        self, registry_with_servers, mock_connector, mock_warden_client
    ):
        client = self._client(
            registry_with_servers, mock_connector, mock_warden_client, admin=False
        )

        body = client.get("/api/v1/gateway/servers/introspected").json()

        assert body["id"] == "introspected"
        assert body["name"] == "Introspected"
        assert body["transport"] == "sse"
        assert "health_status" in body
        for field in self.OPERATIONAL_FIELDS:
            assert field not in body

    def test_reachable_count_excludes_hidden_and_other_workspaces(
        self, registry_with_servers, mock_connector, mock_warden_client
    ):
        """An analyst's count is what they can actually reach."""
        client = self._client(
            registry_with_servers, mock_connector, mock_warden_client, admin=False
        )

        body = client.get("/api/v1/gateway/servers/introspected").json()

        # Three tools exist: one visible, one withheld, one in another workspace.
        assert body["tool_count"] == 1

    def test_admin_count_spans_workspaces_but_still_excludes_hidden(
        self, registry_with_servers, mock_connector, mock_warden_client
    ):
        """The contract facet reports reachable tools even for an operator.

        The true total, including withheld, is the operations facet's job — so
        these two numbers differ on purpose and neither is a fixture.
        """
        client = self._client(
            registry_with_servers, mock_connector, mock_warden_client, admin=True
        )

        body = client.get("/api/v1/gateway/servers/introspected").json()

        assert body["tool_count"] == 2  # Visible + TheirScope; Withheld excluded

    def test_operations_facet_is_refused_to_an_analyst(
        self, registry_with_servers, mock_connector, mock_warden_client
    ):
        client = self._client(
            registry_with_servers, mock_connector, mock_warden_client, admin=False
        )

        response = client.get("/api/v1/gateway/servers/introspected/operations")

        assert response.status_code == 403
        assert "platform administrator" in response.json()["detail"].lower()

    def test_operations_facet_carries_the_plumbing_for_an_admin(
        self, registry_with_servers, mock_connector, mock_warden_client
    ):
        client = self._client(
            registry_with_servers, mock_connector, mock_warden_client, admin=True
        )

        body = client.get("/api/v1/gateway/servers/introspected/operations").json()

        assert body["endpoint"] == "http://internal.cluster.local:8080"
        assert body["metadata"] == {"secret_ish": "internal detail"}
        assert body["heartbeat_enabled"] is True
        # The true total: all three tools, withheld and foreign-scope included.
        assert body["total_tool_count"] == 3

    def test_a_server_without_provenance_is_not_declaratively_managed(
        self, registry_with_servers, mock_connector, mock_warden_client
    ):
        """Absent provenance means API-registered, so removal is offered."""
        client = self._client(
            registry_with_servers, mock_connector, mock_warden_client, admin=True
        )

        body = client.get("/api/v1/gateway/servers/introspected/operations").json()

        assert body["declaratively_managed"] is False

    def test_a_chart_managed_server_reports_its_provenance(
        self,
        registry_with_servers,
        mock_server_registry,
        mock_connector,
        mock_warden_client,
    ):
        """register-servers.sh stamps managed_by; the facet must surface it.

        Without provenance on the row an operator cannot tell that unregistering
        this server will be silently reversed by the next deploy, which upserts
        every chart-declared server and prunes the rest.
        """
        mock_server_registry._servers["introspected"].metadata["managed_by"] = (
            "helm-chart"
        )
        client = self._client(
            registry_with_servers, mock_connector, mock_warden_client, admin=True
        )

        body = client.get("/api/v1/gateway/servers/introspected/operations").json()

        assert body["declaratively_managed"] is True

    def test_operations_facet_404s_for_an_unknown_server(
        self, registry_with_servers, mock_connector, mock_warden_client
    ):
        client = self._client(
            registry_with_servers, mock_connector, mock_warden_client, admin=True
        )

        response = client.get("/api/v1/gateway/servers/no-such/operations")

        assert response.status_code == 404


class TestUpdateServer:
    """PATCH /servers/{id} — partial update, platform admin only (PDR-002 P4).

    The property that matters is what a PATCH does *not* touch. Re-POSTing a
    whole registration was the only way to edit a server before this route, and
    a partial update that quietly wrote defaults over the fields the caller
    omitted would be that same upsert wearing a different verb.
    """

    @pytest.fixture
    def registry_with_server(self, mock_server_registry: MockServerRegistry):
        mock_server_registry._servers["server-1"] = ServerRegistration(
            id="server-1",
            name="Original Name",
            endpoint="http://original:8080",
            transport=TransportType.SSE,
            tool_group=None,
            heartbeat_enabled=True,
            heartbeat_interval_seconds=60,
            auth_strategy=AuthStrategy.SERVICE,
            auth_config={"bearer_token": "secret"},
            user_identity_header="X-Fangorn-User-Identity",
            metadata={"note": "keep me"},
            health_status=HealthStatus.HEALTHY,
            consecutive_failures=0,
        )
        mock_server_registry._tools["server-1"] = [
            ToolDefinition(name="ToolA", server_id="server-1"),
            ToolDefinition(name="ToolB", server_id="server-1", workspace_id="ws-other"),
        ]
        return mock_server_registry

    def _client(self, registry, mock_connector, mock_warden_client, *, admin: bool):
        gateway = GatewayService(
            registry=registry, connector=mock_connector, datastore=None
        )
        context = RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="workspace-1",
            execution_id="exec-1",
            auth_token="test-token",
            scopes=["read", "write", "execute", "manage"],
            platform_role=PlatformRole.ADMIN if admin else PlatformRole.NONE,
        )
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.gateway_service = gateway
        app.state.warden = mock_warden_client
        app.dependency_overrides[get_request_context] = lambda: context
        app.add_middleware(InjectAuthContextMiddleware, context=context)
        return TestClient(app)

    URL = "/api/v1/gateway/servers/server-1"

    def test_admin_patches_one_field_and_the_rest_are_untouched(
        self, registry_with_server, mock_connector, mock_warden_client
    ):
        """The defining property: an omitted field is not an assertion."""
        client = self._client(
            registry_with_server, mock_connector, mock_warden_client, admin=True
        )

        response = client.patch(self.URL, json={"endpoint": "http://moved:9090"})

        assert response.status_code == 200, response.text
        assert response.json()["endpoint"] == "http://moved:9090"

        stored = registry_with_server._servers["server-1"]
        assert stored.endpoint == "http://moved:9090"
        assert stored.name == "Original Name"
        assert stored.transport == TransportType.SSE
        assert stored.heartbeat_enabled is True
        assert stored.heartbeat_interval_seconds == 60
        assert stored.auth_strategy == AuthStrategy.SERVICE
        assert stored.auth_config == {"bearer_token": "secret"}
        assert stored.user_identity_header == "X-Fangorn-User-Identity"
        assert stored.metadata == {"note": "keep me"}

    def test_patch_leaves_the_observed_state_alone(
        self, registry_with_server, mock_connector, mock_warden_client
    ):
        """health_status and friends are the heartbeat's, not an operator's."""
        registry_with_server._servers["server-1"].health_status = HealthStatus.DEGRADED
        registry_with_server._servers["server-1"].consecutive_failures = 2
        client = self._client(
            registry_with_server, mock_connector, mock_warden_client, admin=True
        )

        client.patch(self.URL, json={"name": "Renamed"})

        stored = registry_with_server._servers["server-1"]
        assert stored.health_status == HealthStatus.DEGRADED
        assert stored.consecutive_failures == 2

    def test_response_carries_the_operational_fields(
        self, registry_with_server, mock_connector, mock_warden_client
    ):
        """Answering with the contract facet would hide what was just changed."""
        client = self._client(
            registry_with_server, mock_connector, mock_warden_client, admin=True
        )

        body = client.patch(
            self.URL,
            json={
                "heartbeat_enabled": False,
                "heartbeat_interval_seconds": 900,
                "user_identity_header": "X-Custom-Identity",
            },
        ).json()

        assert body["heartbeat_enabled"] is False
        assert body["heartbeat_interval_seconds"] == 900
        assert body["user_identity_header"] == "X-Custom-Identity"
        assert body["endpoint"] == "http://original:8080"
        assert body["metadata"] == {"note": "keep me"}
        assert body["auth_strategy"] == "service"
        # The true total, as on the operations facet: both tools, including the
        # one scoped to a workspace this operator is not in.
        assert body["total_tool_count"] == 2

    def test_auth_config_is_writable_but_never_echoed(
        self, registry_with_server, mock_connector, mock_warden_client
    ):
        """A facet that returned credentials would leak them on every read."""
        client = self._client(
            registry_with_server, mock_connector, mock_warden_client, admin=True
        )

        body = client.patch(
            self.URL, json={"auth_config": {"bearer_token": "rotated"}}
        ).json()

        assert "auth_config" not in body
        assert registry_with_server._servers["server-1"].auth_config == {
            "bearer_token": "rotated"
        }

    def test_multiple_fields_change_together(
        self, registry_with_server, mock_connector, mock_warden_client
    ):
        client = self._client(
            registry_with_server, mock_connector, mock_warden_client, admin=True
        )

        response = client.patch(
            self.URL,
            json={
                "name": "Renamed",
                "transport": "streamable-http",
                "tool_group": "data-layers",
            },
        )

        assert response.status_code == 200, response.text
        stored = registry_with_server._servers["server-1"]
        assert stored.name == "Renamed"
        assert stored.transport == TransportType.STREAMABLE_HTTP
        assert stored.tool_group == "data-layers"
        assert stored.endpoint == "http://original:8080"

    def test_non_admin_is_refused(
        self, registry_with_server, mock_connector, mock_warden_client
    ):
        """Changing where a server lives reconfigures it for every tenant."""
        client = self._client(
            registry_with_server, mock_connector, mock_warden_client, admin=False
        )

        response = client.patch(self.URL, json={"endpoint": "http://attacker:9090"})

        assert response.status_code == 403
        assert "platform administrator" in response.json()["detail"].lower()
        assert (
            registry_with_server._servers["server-1"].endpoint == "http://original:8080"
        ), "a refused PATCH still wrote"

    def test_unknown_server_is_404(
        self, registry_with_server, mock_connector, mock_warden_client
    ):
        client = self._client(
            registry_with_server, mock_connector, mock_warden_client, admin=True
        )

        response = client.patch(
            "/api/v1/gateway/servers/no-such", json={"name": "Ghost"}
        )

        assert response.status_code == 404

    def test_id_cannot_be_changed(
        self, registry_with_server, mock_connector, mock_warden_client
    ):
        """It is the identity invocations route by, and tools reference it.

        Refused rather than ignored: an operator told "200 OK" while the id
        stayed put would reasonably believe the rename happened.
        """
        client = self._client(
            registry_with_server, mock_connector, mock_warden_client, admin=True
        )

        response = client.patch(self.URL, json={"id": "server-2", "name": "Renamed"})

        assert response.status_code == 422, response.text
        assert "server-1" in registry_with_server._servers
        assert "server-2" not in registry_with_server._servers
        assert registry_with_server._servers["server-1"].name == "Original Name", (
            "a rejected PATCH applied its other fields anyway"
        )

    @pytest.mark.parametrize(
        "field", ["health_status", "last_seen", "consecutive_failures", "registered_at"]
    )
    def test_observed_state_is_not_updatable(
        self, registry_with_server, mock_connector, mock_warden_client, field
    ):
        """An operator does not get to assert what the heartbeat found."""
        client = self._client(
            registry_with_server, mock_connector, mock_warden_client, admin=True
        )

        response = client.patch(self.URL, json={field: "unknown"})

        assert response.status_code == 422, response.text

    def test_empty_patch_is_a_no_op_not_an_error(
        self, registry_with_server, mock_connector, mock_warden_client
    ):
        """ "Change nothing" is already true — the same reasoning as revert."""
        client = self._client(
            registry_with_server, mock_connector, mock_warden_client, admin=True
        )

        response = client.patch(self.URL, json={})

        assert response.status_code == 200, response.text
        assert response.json()["endpoint"] == "http://original:8080"
        assert registry_with_server._servers["server-1"].name == "Original Name"

    def test_mtls_strategy_without_a_client_cert_is_refused(
        self, registry_with_server, mock_connector, mock_warden_client
    ):
        """The effective pair is validated, not just what this request carries.

        Only auth_strategy arrives here; the stored auth_config has no
        client_cert, so the combination the PATCH would leave behind is one a
        POST would have refused.
        """
        client = self._client(
            registry_with_server, mock_connector, mock_warden_client, admin=True
        )

        response = client.patch(self.URL, json={"auth_strategy": "mtls_service"})

        assert response.status_code == 422, response.text
        assert "client_cert" in response.json()["detail"]
        assert (
            registry_with_server._servers["server-1"].auth_strategy
            == AuthStrategy.SERVICE
        )

    def test_mtls_strategy_with_a_client_cert_is_accepted(
        self, registry_with_server, mock_connector, mock_warden_client
    ):
        client = self._client(
            registry_with_server, mock_connector, mock_warden_client, admin=True
        )

        response = client.patch(
            self.URL,
            json={
                "auth_strategy": "mtls_service",
                "auth_config": {"client_cert": "/certs/tls.crt"},
            },
        )

        assert response.status_code == 200, response.text
        assert response.json()["auth_strategy"] == "mtls_service"

    def test_a_bad_heartbeat_interval_is_refused(
        self, registry_with_server, mock_connector, mock_warden_client
    ):
        client = self._client(
            registry_with_server, mock_connector, mock_warden_client, admin=True
        )

        response = client.patch(self.URL, json={"heartbeat_interval_seconds": 0})

        assert response.status_code == 422

    def test_patched_contract_fields_show_up_on_the_contract_facet(
        self, registry_with_server, mock_connector, mock_warden_client
    ):
        """The operations projection does not echo `name`, so read it back.

        Worth pinning: the fields a PATCH may write span both projections, and
        the response can only be one of them.
        """
        client = self._client(
            registry_with_server, mock_connector, mock_warden_client, admin=True
        )

        client.patch(self.URL, json={"name": "Renamed"})

        assert client.get(self.URL).json()["name"] == "Renamed"


class TestToolCurationGate:
    """PUT/DELETE .../tools/{tool}/override use the platform axis only.

    A workspace stamp controls who can discover and invoke a tool; it does not
    grant authority to redefine that tool for every eligible agent. Curation is
    therefore platform-admin only, regardless of the stamp.
    """

    @pytest.fixture
    def registry_with_scoped_tools(self, mock_server_registry: MockServerRegistry):
        mock_server_registry._servers["server-1"] = ServerRegistration(
            id="server-1",
            name="Server One",
            endpoint="http://server-1",
            transport=TransportType.SSE,
        )
        mock_server_registry._tools["server-1"] = [
            ToolDefinition(
                name="GlobalTool", server_id="server-1", description="Everyone's"
            ),
            ToolDefinition(
                name="MyCapability",
                server_id="server-1",
                description="Mine",
                workspace_id="workspace-1",
            ),
            ToolDefinition(
                name="TheirCapability",
                server_id="server-1",
                description="Theirs",
                workspace_id="workspace-other",
            ),
        ]
        return mock_server_registry

    def _client(self, registry, mock_connector, mock_warden_client, *, admin, scopes):
        gateway = GatewayService(
            registry=registry, connector=mock_connector, datastore=None
        )
        context = RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="workspace-1",
            execution_id="exec-1",
            auth_token="test-token",
            scopes=scopes,
            platform_role=PlatformRole.ADMIN if admin else PlatformRole.NONE,
        )
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.gateway_service = gateway
        app.state.warden = mock_warden_client
        app.dependency_overrides[get_request_context] = lambda: context
        app.add_middleware(InjectAuthContextMiddleware, context=context)
        return TestClient(app)

    URL = "/api/v1/gateway/servers/server-1/tools/{tool}/override"

    def test_admin_curates_a_global_tool(
        self, registry_with_scoped_tools, mock_connector, mock_warden_client
    ):
        client = self._client(
            registry_with_scoped_tools,
            mock_connector,
            mock_warden_client,
            admin=True,
            scopes=["read", "write"],
        )

        response = client.put(
            self.URL.format(tool="GlobalTool"),
            json={"description": "Curated wording"},
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["definition"]["description"] == "Curated wording"
        assert body["introspected"]["description"] == "Everyone's"
        assert body["override"]["updated_by"] == "user-123"
        assert body["override"]["updated_at"] is not None

    @pytest.mark.parametrize("scopes", [["read", "write"], ["read"]])
    def test_analyst_cannot_curate_a_global_tool(
        self,
        registry_with_scoped_tools,
        mock_connector,
        mock_warden_client,
        scopes,
    ):
        """No workspace scope reaches a tool every tenant shares — not even write."""
        client = self._client(
            registry_with_scoped_tools,
            mock_connector,
            mock_warden_client,
            admin=False,
            scopes=scopes,
        )

        response = client.put(self.URL.format(tool="GlobalTool"), json={"hidden": True})

        assert response.status_code == 403, response.text
        assert "platform administrator" in response.json()["detail"].lower()

    @pytest.mark.parametrize("scopes", [["read", "write"], ["read"]])
    def test_analyst_cannot_curate_even_their_own_workspace_tool(
        self,
        registry_with_scoped_tools,
        mock_connector,
        mock_warden_client,
        scopes,
    ):
        """Curation is one axis: platform admin, whatever the tool's stamp.

        A tool's definition is what every agent that can reach it is told the
        tool does, so changing one is a platform act. A workspace owner holds
        ``manage`` inside its own workspace and that is a different authority —
        so ``write`` does not buy curation, and neither does owning the tool.
        """
        client = self._client(
            registry_with_scoped_tools,
            mock_connector,
            mock_warden_client,
            admin=False,
            scopes=scopes,
        )

        response = client.put(
            self.URL.format(tool="MyCapability"),
            json={"description": "My curated wording"},
        )

        assert response.status_code == 403, response.text
        assert "platform administrator" in response.json()["detail"].lower()

    def test_another_workspaces_tool_is_refused_before_it_is_looked_up(
        self, registry_with_scoped_tools, mock_connector, mock_warden_client
    ):
        """The gate is on the route, so nothing confirms the tool exists.

        Previously the tool was loaded first and a foreign-workspace tool 404'd
        while an own-workspace one 403'd — the difference itself disclosed which
        workspace a tool belonged to. Now every non-admin gets the same 403
        whether or not the tool exists.
        """
        client = self._client(
            registry_with_scoped_tools,
            mock_connector,
            mock_warden_client,
            admin=False,
            scopes=["read", "write"],
        )

        theirs = client.put(
            self.URL.format(tool="TheirCapability"), json={"hidden": True}
        )
        nonexistent = client.put(
            self.URL.format(tool="NoSuchToolAnywhere"), json={"hidden": True}
        )

        assert theirs.status_code == 403
        assert nonexistent.status_code == 403
        assert theirs.json()["detail"] == nonexistent.json()["detail"]

    def test_admin_curates_any_workspaces_tool(
        self, registry_with_scoped_tools, mock_connector, mock_warden_client
    ):
        client = self._client(
            registry_with_scoped_tools,
            mock_connector,
            mock_warden_client,
            admin=True,
            scopes=["read"],
        )

        response = client.put(
            self.URL.format(tool="TheirCapability"), json={"hidden": True}
        )

        assert response.status_code == 200, response.text
        assert response.json()["override"]["hidden"] is True

    def test_revert_drops_the_override(
        self, registry_with_scoped_tools, mock_connector, mock_warden_client
    ):
        client = self._client(
            registry_with_scoped_tools,
            mock_connector,
            mock_warden_client,
            admin=True,
            scopes=["read", "write"],
        )
        client.put(self.URL.format(tool="GlobalTool"), json={"description": "Curated"})

        response = client.delete(self.URL.format(tool="GlobalTool"))

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["override"] is None
        assert body["definition"]["description"] == "Everyone's"

    def test_revert_is_idempotent(
        self, registry_with_scoped_tools, mock_connector, mock_warden_client
    ):
        """ "Be as upstream describes it" is already true — not an error."""
        client = self._client(
            registry_with_scoped_tools,
            mock_connector,
            mock_warden_client,
            admin=True,
            scopes=["read", "write"],
        )

        response = client.delete(self.URL.format(tool="GlobalTool"))

        assert response.status_code == 200
        assert response.json()["override"] is None

    def test_empty_override_reverts_rather_than_storing_nothing(
        self, registry_with_scoped_tools, mock_connector, mock_warden_client
    ):
        """A document claiming curation must not sit on a tool it does not alter."""
        client = self._client(
            registry_with_scoped_tools,
            mock_connector,
            mock_warden_client,
            admin=True,
            scopes=["read", "write"],
        )
        client.put(self.URL.format(tool="GlobalTool"), json={"description": "Curated"})

        response = client.put(self.URL.format(tool="GlobalTool"), json={})

        assert response.status_code == 200
        assert response.json()["override"] is None

    def test_unknown_tool_is_404(
        self, registry_with_scoped_tools, mock_connector, mock_warden_client
    ):
        client = self._client(
            registry_with_scoped_tools,
            mock_connector,
            mock_warden_client,
            admin=True,
            scopes=["read", "write"],
        )

        response = client.put(self.URL.format(tool="NoSuchTool"), json={"hidden": True})

        assert response.status_code == 404

    def test_hidden_tool_disappears_from_the_analyst_facet_after_curation(
        self, registry_with_scoped_tools, mock_connector, mock_warden_client
    ):
        """End to end: an admin hides a tool, an analyst stops seeing it."""
        admin = self._client(
            registry_with_scoped_tools,
            mock_connector,
            mock_warden_client,
            admin=True,
            scopes=["read", "write"],
        )
        analyst = self._client(
            registry_with_scoped_tools,
            mock_connector,
            mock_warden_client,
            admin=False,
            scopes=["read", "write"],
        )

        before = analyst.get("/api/v1/gateway/servers/server-1/tools").json()
        assert "GlobalTool" in {t["definition"]["name"] for t in before["tools"]}

        admin.put(self.URL.format(tool="GlobalTool"), json={"hidden": True})

        after = analyst.get("/api/v1/gateway/servers/server-1/tools").json()
        assert "GlobalTool" not in {t["definition"]["name"] for t in after["tools"]}
        assert after["hidden_count"] == 1


class TestUnscopedToolAudit:
    """GET /gateway/tools/audit/unscoped must see withheld tools.

    An audit is not a discovery path. search_tools excludes tools an operator
    withheld, so the route opts back in — otherwise an unscoped tool someone hid
    goes unreported by the very endpoint whose job is finding unscoped tools,
    and the report looks complete while being wrong.

    A store-level test proves the capability exists but cannot prove the route
    uses it: dropping include_hidden=True from the call leaves those green.
    """

    @pytest.fixture
    def registry_with_a_withheld_global_tool(
        self, mock_server_registry: MockServerRegistry
    ):
        mock_server_registry._servers["server-1"] = ServerRegistration(
            id="server-1",
            name="Server One",
            endpoint="http://server-1",
            transport=TransportType.SSE,
        )
        mock_server_registry._tools["server-1"] = [
            ToolDefinition(name="VisibleGlobal", server_id="server-1"),
            ToolDefinition(name="WithheldGlobal", server_id="server-1"),
            ToolDefinition(
                name="ScopedTool", server_id="server-1", workspace_id="workspace-1"
            ),
        ]
        mock_server_registry.set_override(
            "server-1", "WithheldGlobal", ToolOverride(hidden=True)
        )
        return mock_server_registry

    def test_audit_reports_a_withheld_unscoped_tool(
        self, registry_with_a_withheld_global_tool, mock_connector, mock_warden_client
    ):
        gateway = GatewayService(
            registry=registry_with_a_withheld_global_tool,
            connector=mock_connector,
            datastore=None,
        )
        context = RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="workspace-1",
            execution_id="exec-1",
            auth_token="test-token",
            scopes=["read", "write", "manage"],
            platform_role=PlatformRole.ADMIN,
        )
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.gateway_service = gateway
        app.state.warden = mock_warden_client
        app.dependency_overrides[get_request_context] = lambda: context
        app.add_middleware(InjectAuthContextMiddleware, context=context)
        client = TestClient(app)

        response = client.get("/api/v1/gateway/tools/audit/unscoped")

        assert response.status_code == 200, response.text
        body = response.json()
        names = set(body["by_server"].get("server-1", []))
        assert "WithheldGlobal" in names, (
            "the audit missed a withheld unscoped tool — it under-reports "
            f"exactly what it exists to find: {body}"
        )
        assert "VisibleGlobal" in names
        # The workspace-scoped tool is not unscoped, so it is correctly absent.
        assert "ScopedTool" not in names
        assert body["unscoped_count"] == 2

    def test_workspace_manage_without_platform_role_is_denied(
        self, registry_with_a_withheld_global_tool, mock_connector, mock_warden_client
    ):
        """The audit spans every workspace, so its gate is the platform role.

        A workspace owner's ``manage`` is authority over that workspace's
        contents; this report enumerates tools across all of them, and it is
        read from the /admin pane where no workspace scope is in hand.
        """
        gateway = GatewayService(
            registry=registry_with_a_withheld_global_tool,
            connector=mock_connector,
            datastore=None,
        )
        context = RequestContext(
            principal_id="owner-456",
            principal_type="user",
            workspace_id="workspace-1",
            execution_id="exec-2",
            auth_token="test-token",
            scopes=["read", "write", "manage"],
            platform_role=PlatformRole.NONE,
        )
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.gateway_service = gateway
        app.state.warden = mock_warden_client
        app.dependency_overrides[get_request_context] = lambda: context
        app.add_middleware(InjectAuthContextMiddleware, context=context)
        client = TestClient(app)

        response = client.get("/api/v1/gateway/tools/audit/unscoped")

        assert response.status_code == 403, response.text


class TestCuratableByMe:
    """The facet tells the caller which tools *they* may curate.

    The rule depends on the tool's own scope, so no client can infer it from the
    fields it can see. It is derived by asking the write gate itself, which is
    what stops the offered action and the permitted action drifting apart.
    """

    @pytest.fixture
    def registry_with_scoped_tools(self, mock_server_registry: MockServerRegistry):
        mock_server_registry._servers["server-1"] = ServerRegistration(
            id="server-1",
            name="Server One",
            endpoint="http://server-1",
            transport=TransportType.SSE,
        )
        mock_server_registry._tools["server-1"] = [
            ToolDefinition(name="GlobalTool", server_id="server-1"),
            ToolDefinition(
                name="MyCapability", server_id="server-1", workspace_id="workspace-1"
            ),
        ]
        return mock_server_registry

    def _facet(self, registry, mock_connector, mock_warden_client, *, admin, scopes):
        gateway = GatewayService(
            registry=registry, connector=mock_connector, datastore=None
        )
        context = RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="workspace-1",
            execution_id="exec-1",
            auth_token="test-token",
            scopes=scopes,
            platform_role=PlatformRole.ADMIN if admin else PlatformRole.NONE,
        )
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.gateway_service = gateway
        app.state.warden = mock_warden_client
        app.dependency_overrides[get_request_context] = lambda: context
        app.add_middleware(InjectAuthContextMiddleware, context=context)
        body = TestClient(app).get("/api/v1/gateway/servers/server-1/tools").json()
        return {t["definition"]["name"]: t["curatable_by_me"] for t in body["tools"]}

    def test_member_with_write_may_curate_nothing(
        self, registry_with_scoped_tools, mock_connector, mock_warden_client
    ):
        """What the UI offers must match what the write routes permit.

        Curation is platform-admin only, so ``write`` offers nothing — including
        for a tool stamped to the caller's own workspace. Advertising a control
        that 403s is the failure this field exists to prevent, in either
        direction.
        """
        flags = self._facet(
            registry_with_scoped_tools,
            mock_connector,
            mock_warden_client,
            admin=False,
            scopes=["read", "write"],
        )

        assert flags == {"GlobalTool": False, "MyCapability": False}

    def test_read_only_member_may_curate_nothing(
        self, registry_with_scoped_tools, mock_connector, mock_warden_client
    ):
        flags = self._facet(
            registry_with_scoped_tools,
            mock_connector,
            mock_warden_client,
            admin=False,
            scopes=["read"],
        )

        assert flags == {"GlobalTool": False, "MyCapability": False}

    def test_operator_may_curate_both(
        self, registry_with_scoped_tools, mock_connector, mock_warden_client
    ):
        flags = self._facet(
            registry_with_scoped_tools,
            mock_connector,
            mock_warden_client,
            admin=True,
            scopes=["read"],
        )

        assert flags == {"GlobalTool": True, "MyCapability": True}

    def test_the_flag_agrees_with_the_write_gate(
        self, registry_with_scoped_tools, mock_connector, mock_warden_client
    ):
        """The property that matters: offered and permitted cannot disagree.

        Asserted by actually attempting each write and checking the outcome
        matches the flag, rather than by trusting that two copies of one rule
        stayed in step.
        """
        gateway = GatewayService(
            registry=registry_with_scoped_tools,
            connector=mock_connector,
            datastore=None,
        )
        context = RequestContext(
            principal_id="user-123",
            principal_type="user",
            workspace_id="workspace-1",
            execution_id="exec-1",
            auth_token="test-token",
            scopes=["read", "write"],
            platform_role=PlatformRole.NONE,
        )
        app = FastAPI()
        app.include_router(router, prefix="/api/v1")
        app.state.gateway_service = gateway
        app.state.warden = mock_warden_client
        app.dependency_overrides[get_request_context] = lambda: context
        app.add_middleware(InjectAuthContextMiddleware, context=context)
        client = TestClient(app)

        listed = client.get("/api/v1/gateway/servers/server-1/tools").json()
        for entry in listed["tools"]:
            name = entry["definition"]["name"]
            attempted = client.put(
                f"/api/v1/gateway/servers/server-1/tools/{name}/override",
                json={"hidden": True},
            )
            permitted = attempted.status_code == 200
            assert permitted == entry["curatable_by_me"], (
                f"{name}: facet said curatable_by_me="
                f"{entry['curatable_by_me']} but the write returned "
                f"{attempted.status_code}"
            )


class TestInvokeToolWardenErrors:
    """A failing tool grant check answers 403/429/503, not an unhandled 500."""

    @pytest.mark.parametrize("path", ["invoke", "invoke/stream"])
    @pytest.mark.parametrize(
        ("error", "expected_status"),
        [
            (AuthorizationError("denied"), 403),
            (WardenThrottledError(retry_after=3), 429),
            (WardenUnavailableError(), 503),
        ],
    )
    def test_grant_check_error_maps_to_status(
        self,
        app_with_gateway: FastAPI,
        mock_warden_client,
        path: str,
        error: Exception,
        expected_status: int,
    ):
        mock_warden_client.check_resource_permission.side_effect = error
        install_warden_error_handlers(app_with_gateway)
        client = TestClient(app_with_gateway, raise_server_exceptions=False)

        response = client.post(f"/api/v1/gateway/tools/test-server/QueryData/{path}")

        assert response.status_code == expected_status
