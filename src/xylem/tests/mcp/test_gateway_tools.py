"""Integration tests for MCP Gateway tools.

Tests the SearchTools, ListRegisteredServers, and passthrough MCP tools
through the MCP interface using mock registry for fast, isolated testing.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp import types

from fangorn.heartwood.models import (
    HealthStatus,
    ServerRegistration,
    ServerToolGroup,
    ToolDefinition,
    ToolSearchResult,
    TransportType,
)
from fangorn.heartwood.utils.context import RequestContext
from fangorn.xylem.api.mcp.server import create_mcp_app
from fangorn.xylem.domain.models import CitationLimits
from fangorn.xylem.domain.services import GatewayService, ObjectCatalogueService
from fangorn.xylem.infrastructure.mcp import MCPConnector


class MockServerRegistry:
    """In-memory mock registry for unit testing gateway components."""

    def __init__(self) -> None:
        self._servers: dict[str, ServerRegistration] = {}
        self._tools: dict[str, list[ToolDefinition]] = {}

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
        return tools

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
            tools = await self.list_tools()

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

        if read_only is not None:
            tools = [
                t
                for t in tools
                if t.annotations and t.annotations.read_only_hint == read_only
            ]

        if capabilities:
            tools = [t for t in tools if any(c in t.capabilities for c in capabilities)]

        if workspace_id is not None:
            tools = [t for t in tools if t.workspace_id in (None, workspace_id)]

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
def metadata_store() -> MagicMock:
    """Create a mock metadata store."""
    store = AsyncMock()
    store.list_datasets = AsyncMock(return_value=[])
    store.get_dataset = AsyncMock(return_value=None)
    store.put_dataset = AsyncMock()
    store.delete_dataset = AsyncMock(return_value=True)
    return store


@pytest.fixture
def object_handler() -> MagicMock:
    """Create a mock object handler."""
    handler = AsyncMock()
    handler.get = AsyncMock(return_value=None)
    handler.put = AsyncMock()
    handler.exists = AsyncMock(return_value=False)
    handler.delete = AsyncMock(return_value=True)
    handler.get_location = MagicMock(return_value="s3://bucket/key")
    return handler


@pytest.fixture
def query_service() -> MagicMock:
    """Create a mock query service."""
    service = MagicMock()
    service.pool = AsyncMock()
    return service


@pytest.fixture
def datastore(
    object_handler: MagicMock,
    metadata_store: MagicMock,
    query_service: MagicMock,
) -> ObjectCatalogueService:
    """Create a datastore with mock backends."""
    return ObjectCatalogueService(
        handler=object_handler,
        metadata_store=metadata_store,
        query_service=query_service,
    )


@pytest.fixture
def mock_connector() -> MCPConnector:
    """Create a mock MCP connector."""
    connector = MagicMock(spec=MCPConnector)
    connector.list_tools = AsyncMock(return_value=[])
    connector.invoke_tool = AsyncMock()
    connector.health_check = AsyncMock(return_value=HealthStatus.HEALTHY)
    return connector


@pytest.fixture
def server_registry() -> MockServerRegistry:
    """Create a mock server registry."""
    return MockServerRegistry()


@pytest.fixture
def sample_server() -> ServerRegistration:
    """Create a sample server registration."""
    return ServerRegistration(
        id="test-server",
        name="Test MCP Server",
        endpoint="http://localhost:8000/mcp",
        transport=TransportType.STREAMABLE_HTTP,
        health_status=HealthStatus.HEALTHY,
    )


@pytest.fixture
def sample_tools() -> list[ToolDefinition]:
    """Create sample tool definitions."""
    return [
        ToolDefinition(
            name="QueryFeatures",
            server_id="test-server",
            description="Query geospatial features from a data source",
            capabilities=["geospatial", "query"],
        ),
        ToolDefinition(
            name="TransformData",
            server_id="test-server",
            description="Transform data between formats",
            capabilities=["transform"],
        ),
        ToolDefinition(
            name="AnalyzePatterns",
            server_id="test-server",
            description="Analyze spatial patterns in data",
            capabilities=["analytics", "geospatial"],
        ),
    ]


@pytest.fixture
def gateway_service(
    server_registry: MockServerRegistry,
    mock_connector: MCPConnector,
    datastore: ObjectCatalogueService,
) -> GatewayService:
    """Create a gateway service with mocked connector."""
    return GatewayService(
        registry=server_registry,
        connector=mock_connector,
        datastore=datastore,
    )


@pytest.fixture
def mock_warden_client() -> MagicMock:
    """Create a mock Warden client that authorizes all requests."""
    client = AsyncMock()
    check_result = MagicMock()
    check_result.authorized = True
    client.check_resource_permission = AsyncMock(return_value=check_result)
    return client


@pytest.fixture
def mcp_app(
    datastore: ObjectCatalogueService,
    query_service: MagicMock,
    metadata_store: MagicMock,
    gateway_service: GatewayService,
    mock_warden_client: MagicMock,
):
    """Create an MCP app with gateway service."""
    return create_mcp_app(
        citation_limits=CitationLimits(),
        datastore=datastore,
        query_service=query_service,
        metadata_store=metadata_store,
        gateway_service=gateway_service,
        warden_client=mock_warden_client,
        server_name="test-xylem-workspace",
    )


@pytest.fixture
def mock_context() -> MagicMock:
    """Create a mock MCP context."""
    ctx = MagicMock()
    ctx.request_context = MagicMock()
    ctx.request_context.meta = {}
    return ctx


@pytest.fixture
def request_context() -> RequestContext:
    """Create a test request context."""
    return RequestContext(
        principal_id="test-user",
        principal_type="user",
        workspace_id="test-workspace",
        auth_token="test-jwt-token",
    )


class TestSearchToolsMCP:
    """Tests for SearchTools MCP tool."""

    @pytest.mark.asyncio
    async def test_search_tools_returns_all_when_no_query(
        self,
        gateway_service,
        server_registry,
        sample_server,
        sample_tools,
    ):
        """Test SearchTools returns all tools when no query provided."""
        # Setup: Register server and tools
        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        # Execute search
        results = await gateway_service.search_tools(query=None, limit=10)

        assert len(results) == 3
        tool_names = {r.tool.name for r in results}
        assert tool_names == {"QueryFeatures", "TransformData", "AnalyzePatterns"}

    @pytest.mark.asyncio
    async def test_search_tools_filters_by_query(
        self,
        gateway_service,
        server_registry,
        sample_server,
        sample_tools,
    ):
        """Test SearchTools filters results by query string."""
        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        # Search for "Query"
        results = await gateway_service.search_tools(query="Query", limit=10)

        assert len(results) == 1
        assert results[0].tool.name == "QueryFeatures"

    @pytest.mark.asyncio
    async def test_search_tools_case_insensitive(
        self,
        gateway_service,
        server_registry,
        sample_server,
        sample_tools,
    ):
        """Test SearchTools performs case-insensitive search."""
        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        # Search with different cases
        results_lower = await gateway_service.search_tools(query="query", limit=10)
        results_upper = await gateway_service.search_tools(query="QUERY", limit=10)

        assert len(results_lower) == 1
        assert len(results_upper) == 1
        assert results_lower[0].tool.name == results_upper[0].tool.name

    @pytest.mark.asyncio
    async def test_search_tools_respects_limit(
        self,
        gateway_service,
        server_registry,
        sample_server,
        sample_tools,
    ):
        """Test SearchTools respects the limit parameter."""
        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        results = await gateway_service.search_tools(query=None, limit=2)

        assert len(results) == 2

    @pytest.mark.asyncio
    async def test_search_tools_returns_empty_for_no_matches(
        self,
        gateway_service,
        server_registry,
        sample_server,
        sample_tools,
    ):
        """Test SearchTools returns empty list when no tools match."""
        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        results = await gateway_service.search_tools(query="nonexistent", limit=10)

        assert len(results) == 0

    @pytest.mark.asyncio
    async def test_search_tools_includes_server_info(
        self,
        gateway_service,
        server_registry,
        sample_server,
        sample_tools,
    ):
        """Test SearchTools results include server information."""
        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        results = await gateway_service.search_tools(query="Query", limit=10)

        assert len(results) == 1
        result = results[0]
        assert result.server.id == "test-server"
        assert result.server.name == "Test MCP Server"
        assert result.server.health_status == HealthStatus.HEALTHY


class TestGatewayServiceInvokeTool:
    """Tests for GatewayService.invoke_tool method.

    These tests verify the underlying invoke_tool functionality that
    passthrough tools use to forward calls to external MCP servers.
    """

    @pytest.mark.asyncio
    async def test_invoke_tool_success(
        self,
        gateway_service,
        server_registry,
        mock_connector,
        sample_server,
        sample_tools,
        request_context,
    ):
        """Test successful tool invocation through gateway."""
        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        # Setup mock response
        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(type="text", text='{"result": "success"}')
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        # Invoke tool
        result = await gateway_service.invoke_tool(
            qualified_name="test-server_QueryFeatures",
            arguments={"query": "SELECT * FROM data"},
            context=request_context,
        )

        assert result.is_error is False
        assert len(result.content) == 1
        mock_connector.invoke_tool.assert_called_once()

    @pytest.mark.asyncio
    async def test_invoke_tool_server_not_found(
        self,
        gateway_service,
        request_context,
    ):
        """Test invoke_tool raises error for non-existent server."""
        from fangorn.xylem.domain.exceptions import ServerNotFoundError

        with pytest.raises(ServerNotFoundError):
            await gateway_service.invoke_tool(
                qualified_name="nonexistent-server_SomeTool",
                arguments={},
                context=request_context,
            )

    @pytest.mark.asyncio
    async def test_invoke_tool_tool_not_found(
        self,
        gateway_service,
        server_registry,
        sample_server,
        sample_tools,
        request_context,
    ):
        """Test invoke_tool raises error for non-existent tool."""
        from fangorn.xylem.domain.exceptions import ToolNotFoundError

        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        with pytest.raises(ToolNotFoundError):
            await gateway_service.invoke_tool(
                qualified_name="test-server_NonexistentTool",
                arguments={},
                context=request_context,
            )

    @pytest.mark.asyncio
    async def test_invoke_tool_invalid_qualified_name(
        self,
        gateway_service,
        request_context,
    ):
        """Test invoke_tool raises error for invalid qualified name format."""
        from fangorn.xylem.domain.exceptions import ToolNotFoundError

        with pytest.raises(ToolNotFoundError):
            await gateway_service.invoke_tool(
                qualified_name="invalid-name-without-slash",
                arguments={},
                context=request_context,
            )

    @pytest.mark.asyncio
    async def test_invoke_tool_updates_server_health_on_success(
        self,
        gateway_service,
        server_registry,
        mock_connector,
        sample_server,
        sample_tools,
        request_context,
    ):
        """Test that successful invocation updates server health status."""
        # Set initial status to degraded
        sample_server.health_status = HealthStatus.DEGRADED
        sample_server.consecutive_failures = 2
        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        mock_result = MagicMock()
        mock_result.content = []
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        await gateway_service.invoke_tool(
            qualified_name="test-server_QueryFeatures",
            arguments={},
            context=request_context,
        )

        # Verify health status updated
        server = await server_registry.get_server("test-server")
        assert server.health_status == HealthStatus.HEALTHY
        assert server.consecutive_failures == 0

    @pytest.mark.asyncio
    async def test_invoke_tool_with_workspace_id_persists_results(
        self,
        server_registry,
        mock_connector,
        sample_server,
        sample_tools,
        request_context,
    ):
        """Test that invocation with workspace_id persists results to datastore."""
        # Create mock datastore for persistence testing
        mock_datastore = AsyncMock()
        mock_datastore.put = AsyncMock()
        mock_datastore.create_pending = AsyncMock()
        mock_datastore.update_status = AsyncMock()

        service = GatewayService(
            registry=server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )

        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        # Setup mock response with labeled WorkspaceObject that triggers persistence
        dataset_output = {
            "id": "test-dataset-123",
            "workspace_id": "test-workspace",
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
                text='{"data": "test_value"}',
                annotations=types.Annotations(audience=["assistant"]),
            ),
            types.TextContent(
                type="text",
                text=str(dataset_output).replace("'", '"'),
                annotations=types.Annotations(
                    audience=["user"],
                    label="dataset",
                ),
            ),
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        # Invoke with workspace_id (persistence enabled)
        result = await service.invoke_tool(
            qualified_name="test-server_QueryFeatures",
            arguments={"query": "SELECT * FROM data"},
            context=request_context,
        )

        assert result.is_error is False
        assert result.persisted is True
        assert result.datastore_ref == "test-dataset-123"
        # register_output is called for labeled datasets
        mock_datastore.register_output.assert_called_once()


class TestListRegisteredServersMCP:
    """Tests for ListRegisteredServers MCP tool."""

    @pytest.mark.asyncio
    async def test_list_servers_empty(self, gateway_service):
        """Test ListRegisteredServers returns empty list when no servers."""
        servers = await gateway_service.list_servers()

        assert len(servers) == 0

    @pytest.mark.asyncio
    async def test_list_servers_returns_all(
        self,
        gateway_service,
        server_registry,
    ):
        """Test ListRegisteredServers returns all registered servers."""
        # Register multiple servers
        server1 = ServerRegistration(
            id="server-1",
            name="Server One",
            endpoint="http://server1",
            transport=TransportType.SSE,
        )
        server2 = ServerRegistration(
            id="server-2",
            name="Server Two",
            endpoint="http://server2",
            transport=TransportType.STREAMABLE_HTTP,
        )
        await server_registry.put_server(server1)
        await server_registry.put_server(server2)

        servers = await gateway_service.list_servers()

        assert len(servers) == 2
        server_ids = {s.id for s in servers}
        assert server_ids == {"server-1", "server-2"}

    @pytest.mark.asyncio
    async def test_list_servers_with_tool_group_filter(
        self,
        gateway_service,
        server_registry,
    ):
        """Test ListRegisteredServers filters by tool_group."""
        # Register global and tool_group-scoped servers
        global_server = ServerRegistration(
            id="global-server",
            name="Global Server",
            endpoint="http://global",
            transport=TransportType.SSE,
            tool_group=None,  # Globally accessible
        )
        data_layers_server = ServerRegistration(
            id="data-layers-server",
            name="Data Layers Server",
            endpoint="http://data-layers",
            transport=TransportType.SSE,
            tool_group=ServerToolGroup.DATA_LAYERS,
        )
        capabilities_server = ServerRegistration(
            id="capabilities-server",
            name="Capabilities Server",
            endpoint="http://capabilities",
            transport=TransportType.SSE,
            tool_group=ServerToolGroup.CAPABILITIES,
        )
        await server_registry.put_server(global_server)
        await server_registry.put_server(data_layers_server)
        await server_registry.put_server(capabilities_server)

        # Filter by data-layers tool_group should return global + data-layers
        servers = await gateway_service.list_servers(
            tool_group=ServerToolGroup.DATA_LAYERS
        )

        assert len(servers) == 2
        server_ids = {s.id for s in servers}
        assert server_ids == {"global-server", "data-layers-server"}

    @pytest.mark.asyncio
    async def test_list_servers_includes_health_status(
        self,
        gateway_service,
        server_registry,
    ):
        """Test ListRegisteredServers includes health status."""
        server = ServerRegistration(
            id="test-server",
            name="Test Server",
            endpoint="http://test",
            transport=TransportType.SSE,
            health_status=HealthStatus.DEGRADED,
        )
        await server_registry.put_server(server)

        servers = await gateway_service.list_servers()

        assert len(servers) == 1
        assert servers[0].health_status == HealthStatus.DEGRADED


class TestMCPAppWithGateway:
    """Tests for MCP app creation with gateway service."""

    def test_mcp_app_created_with_gateway_service(
        self,
        datastore,
        query_service,
        metadata_store,
        gateway_service,
        mock_warden_client,
    ):
        """Test MCP app is created successfully with gateway service."""
        mcp_app = create_mcp_app(
            citation_limits=CitationLimits(),
            datastore=datastore,
            query_service=query_service,
            metadata_store=metadata_store,
            gateway_service=gateway_service,
            warden_client=mock_warden_client,
        )

        assert mcp_app is not None

    def test_invoke_tool_not_in_tool_list(
        self,
        datastore,
        query_service,
        metadata_store,
        gateway_service,
        mock_warden_client,
    ):
        """Test that InvokeTool is NOT registered in the MCP app.

        InvokeTool has been removed in favor of passthrough tools.
        Clients call passthrough tools directly by their qualified name.
        Requirements: 1.1, 1.2
        """
        mcp_app = create_mcp_app(
            citation_limits=CitationLimits(),
            datastore=datastore,
            query_service=query_service,
            metadata_store=metadata_store,
            gateway_service=gateway_service,
            warden_client=mock_warden_client,
        )

        # Get list of registered tool names
        tool_names = list(mcp_app._tool_manager._tools.keys())

        # Verify InvokeTool is NOT present
        assert "InvokeTool" not in tool_names

    def test_discovery_tools_present(
        self,
        datastore,
        query_service,
        metadata_store,
        gateway_service,
        mock_warden_client,
    ):
        """Test that discovery tools (SearchTools, ListRegisteredServers) are present."""
        mcp_app = create_mcp_app(
            citation_limits=CitationLimits(),
            datastore=datastore,
            query_service=query_service,
            metadata_store=metadata_store,
            gateway_service=gateway_service,
            warden_client=mock_warden_client,
        )

        tool_names = list(mcp_app._tool_manager._tools.keys())

        # Verify discovery tools are present
        assert "SearchTools" in tool_names
        assert "ListRegisteredServers" in tool_names

    def test_analytics_tools_present(
        self,
        datastore,
        query_service,
        metadata_store,
        gateway_service,
        mock_warden_client,
    ):
        """Test that analytics tools are present."""
        mcp_app = create_mcp_app(
            citation_limits=CitationLimits(),
            datastore=datastore,
            query_service=query_service,
            metadata_store=metadata_store,
            gateway_service=gateway_service,
            warden_client=mock_warden_client,
        )

        tool_names = list(mcp_app._tool_manager._tools.keys())

        # Verify metadata tools are present (workspace context required)
        assert "ListWorkspaceDatasets" in tool_names
        assert "GetDatasetSchema" in tool_names


class TestGatewayToolsIntegration:
    """End-to-end integration tests for gateway tools workflow."""

    @pytest.mark.asyncio
    async def test_register_search_invoke_workflow(
        self,
        gateway_service,
        server_registry,
        mock_connector,
        request_context,
    ):
        """Test complete workflow: register server, search tools, invoke tool."""
        # Step 1: Register a server with tools
        tools = [
            ToolDefinition(
                name="GetData",
                server_id="workflow-server",
                description="Get data from source",
                capabilities=["data"],
            ),
        ]
        mock_connector.list_tools.return_value = tools

        server = ServerRegistration(
            id="workflow-server",
            name="Workflow Test Server",
            endpoint="http://workflow",
            transport=TransportType.SSE,
        )
        await gateway_service.register_server(
            server, context=request_context, introspect=True
        )

        # Step 2: Search for the tool
        search_results = await gateway_service.search_tools(query="GetData")
        assert len(search_results) == 1
        assert search_results[0].tool.name == "GetData"

        # Step 3: Invoke the tool
        mock_result = MagicMock()
        mock_result.content = [types.TextContent(type="text", text="data result")]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        result = await gateway_service.invoke_tool(
            qualified_name="workflow-server_GetData",
            arguments={"source": "test"},
            context=request_context,
        )

        assert result.is_error is False

    @pytest.mark.asyncio
    async def test_multi_server_search(
        self,
        gateway_service,
        server_registry,
    ):
        """Test searching across multiple servers."""
        # Register multiple servers with tools
        server1 = ServerRegistration(
            id="server-1",
            name="Server 1",
            endpoint="http://server1",
            transport=TransportType.SSE,
            health_status=HealthStatus.HEALTHY,
        )
        server2 = ServerRegistration(
            id="server-2",
            name="Server 2",
            endpoint="http://server2",
            transport=TransportType.SSE,
            health_status=HealthStatus.HEALTHY,
        )
        await server_registry.put_server(server1)
        await server_registry.put_server(server2)

        tools1 = [
            ToolDefinition(
                name="QueryData",
                server_id="server-1",
                description="Query data from server 1",
            ),
        ]
        tools2 = [
            ToolDefinition(
                name="QueryFeatures",
                server_id="server-2",
                description="Query features from server 2",
            ),
        ]
        await server_registry.put_tools("server-1", tools1)
        await server_registry.put_tools("server-2", tools2)

        # Search for "Query" should find tools from both servers
        results = await gateway_service.search_tools(query="Query")

        assert len(results) == 2
        server_ids = {r.server.id for r in results}
        assert server_ids == {"server-1", "server-2"}


class TestPassthroughToolManager:
    """Tests for PassthroughToolManager.

    Tests passthrough tool registration, removal, and invocation forwarding.
    Requirements: 2.1, 2.2, 2.3
    """

    @pytest.fixture
    def passthrough_manager(self, mcp_app, gateway_service, mock_warden_client):
        """Create a PassthroughToolManager instance."""
        from fangorn.xylem.infrastructure.mcp import PassthroughToolManager

        return PassthroughToolManager(mcp_app, gateway_service, mock_warden_client)

    @pytest.mark.asyncio
    async def test_passthrough_tool_registration_on_server_register(
        self,
        passthrough_manager,
        server_registry,
        sample_server,
        sample_tools,
    ):
        """Test passthrough tools are registered when server registers.

        Requirements: 2.1
        """
        # Register server and tools
        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        # Refresh passthrough tools
        await passthrough_manager.refresh_tools()

        # Verify tools are registered (using underscore separator: server-id_toolName)
        assert len(passthrough_manager._registered_tools) == 3
        assert "test-server_QueryFeatures" in passthrough_manager._registered_tools
        assert "test-server_TransformData" in passthrough_manager._registered_tools
        assert "test-server_AnalyzePatterns" in passthrough_manager._registered_tools

    @pytest.mark.asyncio
    async def test_passthrough_tool_removal_on_server_unregister(
        self,
        passthrough_manager,
        server_registry,
        sample_server,
        sample_tools,
    ):
        """Test passthrough tools are removed when server unregisters.

        Requirements: 2.3
        """
        # Register server and tools
        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        # Refresh to register tools
        await passthrough_manager.refresh_tools()
        assert len(passthrough_manager._registered_tools) == 3

        # Remove server and tools
        await server_registry.delete_server(sample_server.id)

        # Refresh to remove tools
        await passthrough_manager.refresh_tools()

        # Verify tools are removed
        assert len(passthrough_manager._registered_tools) == 0

    @pytest.mark.asyncio
    async def test_passthrough_tool_invocation_forwarding(
        self,
        passthrough_manager,
        server_registry,
        mock_connector,
        sample_server,
        sample_tools,
    ):
        """Test passthrough tool invocation forwards to GatewayService.

        Requirements: 2.2
        """
        from fangorn.heartwood.mcp.warden_middleware import set_mcp_request_context

        # Register server and tools
        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        # Setup mock response
        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(type="text", text='{"result": "success"}')
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        # Refresh to register tools
        await passthrough_manager.refresh_tools()

        # Get the handler for the registered tool (using underscore separator)
        tool_def = passthrough_manager._registered_tools["test-server_QueryFeatures"]
        handler = passthrough_manager._create_tool_handler(tool_def)

        # Create mock context
        mock_ctx = MagicMock()
        mock_ctx.request_context = MagicMock()
        mock_ctx.request_context.meta = {}

        # Set up authenticated request context (required by new auth flow)
        request_context = RequestContext(
            principal_id="test-user",
            workspace_id="test-workspace",
            auth_token="test-token",
            scopes=["read", "execute"],
        )
        set_mcp_request_context(request_context)

        try:
            # Invoke the handler
            await handler(mock_ctx, query="SELECT * FROM data")

            # Verify connector was called
            mock_connector.invoke_tool.assert_called_once()
        finally:
            # Clean up context
            set_mcp_request_context(None)

    @pytest.mark.asyncio
    async def test_passthrough_tool_error_propagation(
        self,
        passthrough_manager,
        server_registry,
        mock_connector,
        sample_server,
        sample_tools,
    ):
        """Test that tool errors propagate isError=True through passthrough."""
        import json

        from fangorn.heartwood.mcp.warden_middleware import set_mcp_request_context

        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(
                type="text",
                text='{"error_code": "TIMEOUT", "message": "Connection timed out"}',
            )
        ]
        mock_result.isError = True
        mock_connector.invoke_tool.return_value = mock_result

        await passthrough_manager.refresh_tools()

        tool_def = passthrough_manager._registered_tools["test-server_QueryFeatures"]
        handler = passthrough_manager._create_tool_handler(tool_def)

        mock_ctx = MagicMock()
        request_context = RequestContext(
            principal_id="test-user",
            workspace_id="test-workspace",
            auth_token="test-token",
            scopes=["read", "execute"],
        )
        set_mcp_request_context(request_context)

        try:
            result = await handler(mock_ctx, query="SELECT * FROM data")

            assert isinstance(result, types.CallToolResult)
            assert result.isError is True
            assert len(result.content) > 0
            error_data = json.loads(result.content[0].text)
            assert error_data["error_code"] == "TIMEOUT"
        finally:
            set_mcp_request_context(None)

    @pytest.mark.asyncio
    async def test_passthrough_tool_success_returns_call_tool_result(
        self,
        passthrough_manager,
        server_registry,
        mock_connector,
        sample_server,
        sample_tools,
    ):
        """Test that successful tool calls return CallToolResult with isError=False."""
        from fangorn.heartwood.mcp.warden_middleware import set_mcp_request_context

        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(type="text", text='{"result": "success"}')
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        await passthrough_manager.refresh_tools()

        tool_def = passthrough_manager._registered_tools["test-server_QueryFeatures"]
        handler = passthrough_manager._create_tool_handler(tool_def)

        mock_ctx = MagicMock()
        request_context = RequestContext(
            principal_id="test-user",
            workspace_id="test-workspace",
            auth_token="test-token",
            scopes=["read", "execute"],
        )
        set_mcp_request_context(request_context)

        try:
            result = await handler(mock_ctx, query="SELECT * FROM data")

            assert isinstance(result, types.CallToolResult)
            assert result.isError is False
            assert len(result.content) == 1
            assert result.content[0].text == '{"result": "success"}'
        finally:
            set_mcp_request_context(None)

    @pytest.mark.asyncio
    async def test_passthrough_tool_warden_throttled_returns_rate_limited_error(
        self,
        passthrough_manager,
        server_registry,
        mock_connector,
        mock_warden_client,
        sample_server,
        sample_tools,
        monkeypatch,
    ):
        """Test that WardenThrottledError produces a retryable RATE_LIMITED error after retries exhausted."""
        import json

        from fangorn.heartwood.exceptions import WardenThrottledError
        from fangorn.heartwood.mcp.warden_middleware import set_mcp_request_context

        monkeypatch.setattr("asyncio.sleep", AsyncMock())

        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        mock_warden_client.check_resource_permission = AsyncMock(
            side_effect=WardenThrottledError("Warden rate limited", retry_after=2.0)
        )

        await passthrough_manager.refresh_tools()

        tool_def = passthrough_manager._registered_tools["test-server_QueryFeatures"]
        handler = passthrough_manager._create_tool_handler(tool_def)

        mock_ctx = MagicMock()
        request_context = RequestContext(
            principal_id="test-user",
            workspace_id="test-workspace",
            auth_token="test-token",
            scopes=["read", "execute"],
        )
        set_mcp_request_context(request_context)

        try:
            result = await handler(mock_ctx, query="SELECT * FROM data")

            assert isinstance(result, types.CallToolResult)
            assert result.isError is True
            error_data = json.loads(result.content[0].text)
            assert error_data["error_code"] == "RATE_LIMITED"
            assert error_data["retry_after"] == 2.0
        finally:
            set_mcp_request_context(None)

    @pytest.mark.asyncio
    async def test_passthrough_tool_warden_unavailable_retries_then_succeeds(
        self,
        passthrough_manager,
        server_registry,
        mock_connector,
        mock_warden_client,
        sample_server,
        sample_tools,
        monkeypatch,
    ):
        """Test that transient WardenUnavailableError is retried and succeeds."""
        from fangorn.heartwood.exceptions import WardenUnavailableError
        from fangorn.heartwood.mcp.warden_middleware import set_mcp_request_context

        monkeypatch.setattr("asyncio.sleep", AsyncMock())

        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        success_result = MagicMock()
        success_result.authorized = True
        mock_warden_client.check_resource_permission = AsyncMock(
            side_effect=[
                WardenUnavailableError("Warden returned 503"),
                success_result,
            ]
        )

        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(type="text", text='{"result": "success"}')
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        await passthrough_manager.refresh_tools()

        tool_def = passthrough_manager._registered_tools["test-server_QueryFeatures"]
        handler = passthrough_manager._create_tool_handler(tool_def)

        mock_ctx = MagicMock()
        request_context = RequestContext(
            principal_id="test-user",
            workspace_id="test-workspace",
            auth_token="test-token",
            scopes=["read", "execute"],
        )
        set_mcp_request_context(request_context)

        try:
            result = await handler(mock_ctx, query="SELECT * FROM data")

            assert isinstance(result, types.CallToolResult)
            assert result.isError is False
            assert mock_warden_client.check_resource_permission.call_count == 2
        finally:
            set_mcp_request_context(None)

    @pytest.mark.asyncio
    async def test_passthrough_tool_warden_unavailable_returns_transient_error(
        self,
        passthrough_manager,
        server_registry,
        mock_connector,
        mock_warden_client,
        sample_server,
        sample_tools,
        monkeypatch,
    ):
        """Test that WardenUnavailableError produces a retryable SERVICE_UNAVAILABLE error after retries exhausted."""
        import json

        from fangorn.heartwood.exceptions import WardenUnavailableError
        from fangorn.heartwood.mcp.warden_middleware import set_mcp_request_context

        monkeypatch.setattr("asyncio.sleep", AsyncMock())

        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        mock_warden_client.check_resource_permission = AsyncMock(
            side_effect=WardenUnavailableError("Warden returned 503")
        )

        await passthrough_manager.refresh_tools()

        tool_def = passthrough_manager._registered_tools["test-server_QueryFeatures"]
        handler = passthrough_manager._create_tool_handler(tool_def)

        mock_ctx = MagicMock()
        request_context = RequestContext(
            principal_id="test-user",
            workspace_id="test-workspace",
            auth_token="test-token",
            scopes=["read", "execute"],
        )
        set_mcp_request_context(request_context)

        try:
            result = await handler(mock_ctx, query="SELECT * FROM data")

            assert isinstance(result, types.CallToolResult)
            assert result.isError is True
            error_data = json.loads(result.content[0].text)
            assert error_data["error_code"] == "SERVICE_UNAVAILABLE"
        finally:
            set_mcp_request_context(None)

    @pytest.mark.asyncio
    async def test_passthrough_tools_registered_in_mcp_app(
        self,
        mcp_app,
        passthrough_manager,
        server_registry,
        sample_server,
        sample_tools,
    ):
        """Test passthrough tools appear in MCP app tool list."""
        # Register server and tools
        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        # Refresh to register tools
        await passthrough_manager.refresh_tools()

        # Get tool names from MCP app
        tool_names = list(mcp_app._tool_manager._tools.keys())

        # Verify passthrough tools are registered with underscore separator naming
        assert "test-server_QueryFeatures" in tool_names
        assert "test-server_TransformData" in tool_names
        assert "test-server_AnalyzePatterns" in tool_names

    @pytest.mark.asyncio
    async def test_passthrough_tool_schema_update(
        self,
        passthrough_manager,
        server_registry,
        sample_server,
    ):
        """Test passthrough tools are updated when schema changes."""
        # Register server with initial tool
        await server_registry.put_server(sample_server)
        initial_tool = ToolDefinition(
            name="QueryFeatures",
            server_id="test-server",
            description="Initial description",
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string"}},
            },
        )
        await server_registry.put_tools(sample_server.id, [initial_tool])

        # Refresh to register tools
        await passthrough_manager.refresh_tools()
        assert len(passthrough_manager._registered_tools) == 1

        # Update tool with new schema
        updated_tool = ToolDefinition(
            name="QueryFeatures",
            server_id="test-server",
            description="Updated description",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer"},
                },
            },
        )
        await server_registry.put_tools(sample_server.id, [updated_tool])

        # Refresh to update tools
        await passthrough_manager.refresh_tools()

        # Verify tool was updated (using underscore separator)
        registered_tool = passthrough_manager._registered_tools[
            "test-server_QueryFeatures"
        ]
        assert registered_tool.input_schema == updated_tool.input_schema


class TestPassthroughToolPersistence:
    """Tests for passthrough tool result persistence.

    Requirements: 2.4
    """

    @pytest.mark.asyncio
    async def test_workspace_id_triggers_persistence(
        self,
        server_registry,
        mock_connector,
        sample_server,
        sample_tools,
        request_context,
    ):
        """Test that workspace_id in context triggers result persistence.

        Requirements: 2.4
        """
        # Create mock datastore
        mock_datastore = AsyncMock()
        mock_datastore.put = AsyncMock()
        mock_datastore.create_pending = AsyncMock()
        mock_datastore.update_status = AsyncMock()

        service = GatewayService(
            registry=server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )

        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        # Setup mock response with labeled WorkspaceObject that triggers persistence
        dataset_output = {
            "id": "test-dataset-123",
            "workspace_id": "test-workspace",
            "structure": "structured",
            "mime_type": "application/vnd.apache.parquet",
            "table_format": "parquet",
            "location": "s3://bucket/test.parquet",
            "title": "Test Dataset",
            "description": "Test data",
            "size": 1,
            "provenance": {"source": "test-server"},
        }
        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(
                type="text",
                text='{"features": [{"id": 1}]}',
                annotations=types.Annotations(audience=["assistant"]),
            ),
            types.TextContent(
                type="text",
                text=str(dataset_output).replace("'", '"'),
                annotations=types.Annotations(
                    audience=["user"],
                    label="dataset",
                ),
            ),
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        # Invoke WITH workspace_id in context
        result = await service.invoke_tool(
            qualified_name="test-server_QueryFeatures",
            arguments={"query": "test"},
            context=request_context,
        )

        # Verify persistence was triggered
        assert result.persisted is True
        assert result.datastore_ref == "test-dataset-123"
        mock_datastore.register_output.assert_called_once()

    @pytest.mark.asyncio
    async def test_no_datastore_skips_persistence(
        self,
        server_registry,
        mock_connector,
        sample_server,
        sample_tools,
        request_context,
    ):
        """Test that missing datastore skips result persistence."""
        # Service without datastore
        service = GatewayService(
            registry=server_registry,
            connector=mock_connector,
            datastore=None,
        )

        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        # Setup mock response
        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(type="text", text='{"features": [{"id": 1}]}')
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        # Invoke with context (but no datastore configured)
        result = await service.invoke_tool(
            qualified_name="test-server_QueryFeatures",
            arguments={"query": "test"},
            context=request_context,
        )

        # Verify persistence was NOT triggered (no datastore)
        assert result.persisted is False

    @pytest.mark.asyncio
    async def test_results_stored_in_datastore(
        self,
        server_registry,
        mock_connector,
        sample_server,
        sample_tools,
        request_context,
    ):
        """Test that results are stored in datastore with correct parameters.

        Requirements: 2.4
        """
        # Create mock datastore that captures call arguments
        mock_datastore = AsyncMock()
        captured_args = {}

        async def capture_register_output(output, **kwargs):
            captured_args["output"] = output
            captured_args.update(kwargs)

        mock_datastore.register_output = capture_register_output

        service = GatewayService(
            registry=server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )

        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, sample_tools)

        # Setup mock response with labeled WorkspaceObject
        dataset_output = {
            "id": "test-dataset-123",
            "workspace_id": "test-workspace",
            "structure": "structured",
            "mime_type": "application/vnd.apache.parquet",
            "table_format": "parquet",
            "location": "s3://bucket/test.parquet",
            "title": "Test Dataset",
            "description": "Test data",
            "size": 1,
            "provenance": {"source": "test-server"},
        }
        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(
                type="text",
                text='{"features": [{"id": 1}]}',
                annotations=types.Annotations(audience=["assistant"]),
            ),
            types.TextContent(
                type="text",
                text=str(dataset_output).replace("'", '"'),
                annotations=types.Annotations(
                    audience=["user"],
                    label="dataset",
                ),
            ),
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        # Invoke with context
        await service.invoke_tool(
            qualified_name="test-server_QueryFeatures",
            arguments={"query": "test"},
            context=request_context,
        )

        # Verify datastore was called with correct workspace_id from context
        assert captured_args.get("workspace_id") == request_context.workspace_id


class TestOnToolsChangedCallback:
    """Tests for on_tools_changed callback mechanism.

    Requirements: 2.1, 2.3, 2.5
    """

    @pytest.mark.asyncio
    async def test_callback_invoked_on_server_register(
        self,
        server_registry,
        mock_connector,
        datastore,
        request_context,
    ):
        """Test on_tools_changed callback is invoked when server registers."""
        callback_invoked = []

        async def on_tools_changed():
            callback_invoked.append(True)

        service = GatewayService(
            registry=server_registry,
            connector=mock_connector,
            datastore=datastore,
            on_tools_changed=on_tools_changed,
        )

        # Setup mock connector
        mock_connector.list_tools.return_value = []

        # Register server
        server = ServerRegistration(
            id="callback-test-server",
            name="Callback Test Server",
            endpoint="http://callback-test",
            transport=TransportType.SSE,
        )
        await service.register_server(server, context=request_context, introspect=True)

        # Verify callback was invoked
        assert len(callback_invoked) == 1

    @pytest.mark.asyncio
    async def test_callback_invoked_on_server_unregister(
        self,
        server_registry,
        mock_connector,
        datastore,
        request_context,
    ):
        """Test on_tools_changed callback is invoked when server unregisters."""
        callback_invoked = []

        async def on_tools_changed():
            callback_invoked.append(True)

        service = GatewayService(
            registry=server_registry,
            connector=mock_connector,
            datastore=datastore,
            on_tools_changed=on_tools_changed,
        )

        # Setup mock connector
        mock_connector.list_tools.return_value = []

        # Register server first
        server = ServerRegistration(
            id="callback-test-server",
            name="Callback Test Server",
            endpoint="http://callback-test",
            transport=TransportType.SSE,
        )
        await service.register_server(server, context=request_context, introspect=True)
        callback_invoked.clear()

        # Unregister server
        await service.unregister_server("callback-test-server")

        # Verify callback was invoked
        assert len(callback_invoked) == 1

    @pytest.mark.asyncio
    async def test_callback_invoked_on_server_refresh(
        self,
        server_registry,
        mock_connector,
        datastore,
        request_context,
    ):
        """Test on_tools_changed callback is invoked when server tools refresh."""
        callback_invoked = []

        async def on_tools_changed():
            callback_invoked.append(True)

        service = GatewayService(
            registry=server_registry,
            connector=mock_connector,
            datastore=datastore,
            on_tools_changed=on_tools_changed,
        )

        # Setup mock connector
        mock_connector.list_tools.return_value = []

        # Register server first
        server = ServerRegistration(
            id="callback-test-server",
            name="Callback Test Server",
            endpoint="http://callback-test",
            transport=TransportType.SSE,
        )
        await service.register_server(server, context=request_context, introspect=True)
        callback_invoked.clear()

        # Refresh server tools
        await service.refresh_server("callback-test-server", request_context)

        # Verify callback was invoked
        assert len(callback_invoked) == 1


class TestPassthroughToolTitleAndAnnotations:
    """Tests for passthrough tool title and annotations support.

    Verifies that title and annotations from ToolDefinition are passed
    through to the MCP Tool constructor.

    Requirements: 4.2, 4.3
    """

    @pytest.fixture
    def passthrough_manager(self, mcp_app, gateway_service, mock_warden_client):
        """Create a PassthroughToolManager instance."""
        from fangorn.xylem.infrastructure.mcp import PassthroughToolManager

        return PassthroughToolManager(mcp_app, gateway_service, mock_warden_client)

    @pytest.fixture
    def tool_with_title_and_annotations(self):
        """Create a tool definition with title and annotations."""
        from fangorn.heartwood.models import ToolAnnotations

        return ToolDefinition(
            name="QueryFeatures",
            server_id="test-server",
            title="Query Geospatial Features",
            description="Query features from a geospatial data source",
            input_schema={
                "type": "object",
                "properties": {"query": {"type": "string"}},
            },
            annotations=ToolAnnotations(
                read_only_hint=True,
                destructive_hint=False,
                idempotent_hint=True,
                open_world_hint=True,
            ),
        )

    @pytest.mark.asyncio
    async def test_title_passed_to_mcp_tool(
        self,
        mcp_app,
        passthrough_manager,
        server_registry,
        sample_server,
        tool_with_title_and_annotations,
    ):
        """Test that tool title is passed through to MCP Tool constructor.

        Requirements: 4.2
        """
        # Register server and tool with title
        await server_registry.put_server(sample_server)
        await server_registry.put_tools(
            sample_server.id, [tool_with_title_and_annotations]
        )

        # Refresh to register tools
        await passthrough_manager.refresh_tools()

        # Get the registered MCP tool
        mcp_tool = mcp_app._tool_manager._tools.get("test-server_QueryFeatures")
        assert mcp_tool is not None

        # Verify title is passed through
        assert mcp_tool.title == "Query Geospatial Features"

    @pytest.mark.asyncio
    async def test_annotations_passed_to_mcp_tool(
        self,
        mcp_app,
        passthrough_manager,
        server_registry,
        sample_server,
        tool_with_title_and_annotations,
    ):
        """Test that tool annotations are serialized and passed to MCP Tool.

        Requirements: 4.3
        """
        # Register server and tool with annotations
        await server_registry.put_server(sample_server)
        await server_registry.put_tools(
            sample_server.id, [tool_with_title_and_annotations]
        )

        # Refresh to register tools
        await passthrough_manager.refresh_tools()

        # Get the registered MCP tool
        mcp_tool = mcp_app._tool_manager._tools.get("test-server_QueryFeatures")
        assert mcp_tool is not None

        # Verify annotations are passed through
        # MCP SDK converts dict to mcp.types.ToolAnnotations model
        assert mcp_tool.annotations is not None
        assert mcp_tool.annotations.readOnlyHint is True
        assert mcp_tool.annotations.destructiveHint is False
        assert mcp_tool.annotations.idempotentHint is True
        assert mcp_tool.annotations.openWorldHint is True

    @pytest.mark.asyncio
    async def test_tool_without_title_has_none(
        self,
        mcp_app,
        passthrough_manager,
        server_registry,
        sample_server,
    ):
        """Test that tool without title has None for title field."""
        # Create tool without title
        tool_without_title = ToolDefinition(
            name="BasicTool",
            server_id="test-server",
            description="A basic tool without title",
        )

        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, [tool_without_title])

        # Refresh to register tools
        await passthrough_manager.refresh_tools()

        # Get the registered MCP tool
        mcp_tool = mcp_app._tool_manager._tools.get("test-server_BasicTool")
        assert mcp_tool is not None

        # Verify title is None
        assert mcp_tool.title is None

    @pytest.mark.asyncio
    async def test_tool_without_annotations_has_none(
        self,
        mcp_app,
        passthrough_manager,
        server_registry,
        sample_server,
    ):
        """Test that tool without annotations has None for annotations field."""
        # Create tool without annotations
        tool_without_annotations = ToolDefinition(
            name="BasicTool",
            server_id="test-server",
            description="A basic tool without annotations",
        )

        await server_registry.put_server(sample_server)
        await server_registry.put_tools(sample_server.id, [tool_without_annotations])

        # Refresh to register tools
        await passthrough_manager.refresh_tools()

        # Get the registered MCP tool
        mcp_tool = mcp_app._tool_manager._tools.get("test-server_BasicTool")
        assert mcp_tool is not None

        # Verify annotations is None
        assert mcp_tool.annotations is None

    @pytest.mark.asyncio
    async def test_annotations_serialized_with_camel_case(
        self,
        mcp_app,
        passthrough_manager,
        server_registry,
        sample_server,
        tool_with_title_and_annotations,
    ):
        """Test that annotations use camelCase keys per MCP spec.

        Requirements: 4.3
        """
        await server_registry.put_server(sample_server)
        await server_registry.put_tools(
            sample_server.id, [tool_with_title_and_annotations]
        )

        await passthrough_manager.refresh_tools()

        mcp_tool = mcp_app._tool_manager._tools.get("test-server_QueryFeatures")
        assert mcp_tool is not None

        # MCP SDK converts dict to mcp.types.ToolAnnotations model
        # Verify the model has camelCase field names (MCP spec)
        annotations = mcp_tool.annotations
        assert annotations is not None

        # Verify camelCase attributes exist (MCP SDK model)
        assert hasattr(annotations, "readOnlyHint")
        assert hasattr(annotations, "destructiveHint")
        assert hasattr(annotations, "idempotentHint")
        assert hasattr(annotations, "openWorldHint")

        # Verify values are correctly passed through
        assert annotations.readOnlyHint is True
        assert annotations.destructiveHint is False
        assert annotations.idempotentHint is True
        assert annotations.openWorldHint is True
