"""Tests for GatewayService."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp import types

from fangorn.heartwood.enums import DataStructure, TableFormat
from fangorn.heartwood.exceptions import (
    ConfigurationError,
    ToolTimeoutError,
    WorkspaceAccessDeniedError,
)
from fangorn.heartwood.models import (
    HealthStatus,
    ServerRegistration,
    ServerToolGroup,
    ToolDefinition,
    ToolOverride,
    TransportType,
)
from fangorn.heartwood.utils.context import RequestContext
from fangorn.xylem.domain.exceptions import (
    DataUnavailableError,
    InvocationError,
    ServerNotFoundError,
    ServerUnreachableError,
    ToolNotFoundError,
)
from fangorn.xylem.domain.services import GatewayService
from fangorn.xylem.infrastructure.mcp import MCPConnector

from .conftest import MockServerRegistry


@pytest.fixture
def request_context() -> RequestContext:
    """Create a test request context."""
    return RequestContext(
        principal_id="test-user",
        principal_type="user",
        workspace_id="ws-123",
        auth_token="test-jwt-token",
    )


@pytest.fixture
def service(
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
def sample_server() -> ServerRegistration:
    """Create a sample server registration for this test module."""
    return ServerRegistration(
        id="test-server",
        name="Test Server",
        endpoint="http://localhost:8000/mcp",
        transport=TransportType.STREAMABLE_HTTP,
    )


@pytest.fixture
def sample_tools() -> list[ToolDefinition]:
    """Create sample tool definitions for this test module."""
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


class TestRegisterServer:
    """Tests for register_server method."""

    @pytest.mark.asyncio
    async def test_register_server_with_introspection(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Test registering a server with tool introspection."""
        mock_connector.list_tools.return_value = sample_tools

        result = await service.register_server(
            sample_server, context=request_context, introspect=True
        )

        assert result.id == "test-server"
        assert result.health_status == HealthStatus.HEALTHY
        assert result.consecutive_failures == 0
        mock_connector.list_tools.assert_called_once_with(
            sample_server, request_context
        )

        # Verify tools were stored
        tools = await service.registry.list_tools("test-server")
        assert len(tools) == 2

    @pytest.mark.asyncio
    async def test_register_server_without_introspection(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        request_context: RequestContext,
    ):
        """Test registering a server without tool introspection."""
        result = await service.register_server(
            sample_server, context=request_context, introspect=False
        )

        assert result.id == "test-server"
        assert result.health_status == HealthStatus.UNKNOWN
        mock_connector.list_tools.assert_not_called()

    @pytest.mark.asyncio
    async def test_register_server_updates_existing(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        request_context: RequestContext,
    ):
        """Test that registering an existing server updates it."""
        await service.register_server(
            sample_server, context=request_context, introspect=False
        )

        updated_server = ServerRegistration(
            id="test-server",
            name="Updated Server",
            endpoint="http://localhost:9000/mcp",
            transport=TransportType.SSE,
        )
        result = await service.register_server(
            updated_server, context=request_context, introspect=False
        )

        assert result.name == "Updated Server"
        assert result.endpoint == "http://localhost:9000/mcp"

    @pytest.mark.asyncio
    async def test_register_server_introspection_failure(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        request_context: RequestContext,
    ):
        """Test registration when introspection fails."""
        mock_connector.list_tools.side_effect = ServerUnreachableError(
            "test-server", "Connection refused"
        )

        with pytest.raises(ServerUnreachableError):
            await service.register_server(
                sample_server, context=request_context, introspect=True
            )

        # Server should still be stored but marked unreachable
        stored = await service.registry.get_server("test-server")
        assert stored is not None
        assert stored.health_status == HealthStatus.UNREACHABLE
        assert stored.consecutive_failures == 1


class TestRegistryDefaultWorkspace:
    """New server registrations default to registering workspace."""

    @pytest.mark.asyncio
    async def test_new_registration_gets_default_workspace(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        request_context: RequestContext,
    ):
        """New server registration gets workspace_id from context."""
        registration = ServerRegistration(
            id="roots-new",
            name="New Server",
            endpoint="http://new:8000",
            transport=TransportType.STREAMABLE_HTTP,
        )

        await service.register_server(
            registration, context=request_context, introspect=True
        )

        assert registration.metadata["default_workspace_id"] == "ws-123"

    @pytest.mark.asyncio
    async def test_existing_registration_not_overwritten(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        request_context: RequestContext,
    ):
        """Existing server registration doesn't get workspace re-stamped."""
        existing = ServerRegistration(
            id="roots-existing",
            name="Existing",
            endpoint="http://existing:8000",
            transport=TransportType.STREAMABLE_HTTP,
            metadata={"default_workspace_id": "ws-original"},
        )
        await service.registry.put_server(existing)

        registration = ServerRegistration(
            id="roots-existing",
            name="Existing",
            endpoint="http://existing:8000",
            transport=TransportType.STREAMABLE_HTTP,
        )

        await service.register_server(
            registration, context=request_context, introspect=True
        )

        # Should NOT stamp workspace on update (existing server)
        assert "default_workspace_id" not in registration.metadata

    @pytest.mark.asyncio
    async def test_global_server_not_workspace_stamped(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        request_context: RequestContext,
    ):
        """Servers marked global don't get default_workspace_id."""
        registration = ServerRegistration(
            id="roots-shared",
            name="Shared Server",
            endpoint="http://shared:8000",
            transport=TransportType.STREAMABLE_HTTP,
            metadata={"global": True},
        )

        await service.register_server(
            registration, context=request_context, introspect=True
        )

        assert "default_workspace_id" not in registration.metadata

    @pytest.mark.asyncio
    async def test_global_server_reintrospection_keeps_tools_unscoped(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        request_context: RequestContext,
    ):
        """When a global server re-introspects and finds new tools, they stay un-scoped."""
        new_tool = ToolDefinition(
            name="new_capability",
            server_id="roots-mlops-capabilities",
            description="A newly discovered capability",
        )
        mock_connector.list_tools.return_value = [new_tool]

        registration = ServerRegistration(
            id="roots-mlops-capabilities",
            name="Capabilities",
            endpoint="http://caps:8000",
            transport=TransportType.STREAMABLE_HTTP,
            metadata={"global": True, "default_workspace_id": "ws-old"},
        )

        await service.register_server(
            registration, context=request_context, introspect=True
        )

        # Despite default_workspace_id being set, the tool stays un-scoped
        stored_tools = await service.registry.list_tools("roots-mlops-capabilities")
        assert stored_tools[0].workspace_id is None


class TestOnToolsChangedListeners:
    """Tests for the tools-changed fan-out.

    The gateway and combined MCP apps each register their
    ``PassthroughToolManager.refresh_tools`` via
    ``add_tools_changed_listener``. ``_notify_tools_changed`` must fan out
    to every listener — if one is dropped, that app's tool menu goes stale
    when servers register or unregister.
    """

    @pytest.mark.asyncio
    async def test_adding_multiple_listeners_does_not_replace(
        self, service: GatewayService
    ):
        """Two passthrough managers both get notified on refresh."""
        calls: list[str] = []

        async def listener_gateway() -> None:
            calls.append("gateway")

        async def listener_combined() -> None:
            calls.append("combined")

        service.add_tools_changed_listener(listener_gateway)
        service.add_tools_changed_listener(listener_combined)

        await service._notify_tools_changed()

        assert calls == ["gateway", "combined"]

    @pytest.mark.asyncio
    async def test_listener_exception_does_not_block_others(
        self, service: GatewayService
    ):
        """One flaky listener does not starve the rest."""
        calls: list[str] = []

        async def listener_raises() -> None:
            calls.append("raised")
            raise RuntimeError("boom")

        async def listener_ok() -> None:
            calls.append("ok")

        service.add_tools_changed_listener(listener_raises)
        service.add_tools_changed_listener(listener_ok)

        await service._notify_tools_changed()

        # Both ran; order preserved; the exception was swallowed.
        assert calls == ["raised", "ok"]

    @pytest.mark.asyncio
    async def test_duplicate_listener_registered_once(self, service: GatewayService):
        """Defensive: the same callback registered twice still fires once."""
        calls: list[str] = []

        async def listener() -> None:
            calls.append("x")

        service.add_tools_changed_listener(listener)
        service.add_tools_changed_listener(listener)  # idempotent

        await service._notify_tools_changed()
        assert calls == ["x"]

    def test_discovery_cache_invalidator_is_registered(self, service: GatewayService):
        """Structural guard: the discovery-cache flush is wired to the
        tools-changed signal, so a refactor can't silently drop it and
        reintroduce stale reads."""
        assert (
            service._invalidate_discovery_cache
            in service._registry_service._tools_changed_listeners
        )

    @pytest.mark.asyncio
    async def test_tools_changed_flushes_discovery_cache_end_to_end(self):
        """A registry change flushes the enumerate cache: seed it, fire the
        tools-changed signal, and the next enumerate re-hits the registry.

        This is the end-to-end contract the isolated cache/notify tests don't
        cover — that GatewayService actually connects the two. Uses a bare mock
        registry (the shared MockServerRegistry has no enumerate_tools)."""
        registry = AsyncMock()
        registry.enumerate_tools = AsyncMock(return_value=[])
        gateway = GatewayService(
            registry=registry, connector=MagicMock(), datastore=None
        )

        # Seed the cache, then a second call is served from it (still one query).
        await gateway.enumerate_tools(tool_group="data-layers")
        await gateway.enumerate_tools(tool_group="data-layers")
        assert registry.enumerate_tools.await_count == 1

        # A registry change fires tools-changed → cache flush → next call re-queries.
        await gateway._notify_tools_changed()
        await gateway.enumerate_tools(tool_group="data-layers")
        assert registry.enumerate_tools.await_count == 2


class TestRefreshServer:
    """Tests for refresh_server method."""

    @pytest.mark.asyncio
    async def test_refresh_server_success(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Test successful server refresh."""
        # Register server first
        await service.registry.put_server(sample_server)
        mock_connector.list_tools.return_value = sample_tools

        result = await service.refresh_server("test-server", request_context)

        assert len(result) == 2
        mock_connector.list_tools.assert_called_once()

        # Verify server health updated
        server = await service.registry.get_server("test-server")
        assert server.health_status == HealthStatus.HEALTHY

    @pytest.mark.asyncio
    async def test_refresh_returns_effective_registry_view(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        request_context: RequestContext,
    ):
        """Raw introspection must not bypass curation or workspace filtering."""
        await service.registry.put_server(sample_server)
        mock_connector.list_tools.return_value = [
            ToolDefinition(
                name="RawVisible",
                server_id="test-server",
                description="raw",
            ),
            ToolDefinition(
                name="Withheld",
                server_id="test-server",
                description="must not escape",
            ),
        ]
        effective_tools = [
            ToolDefinition(
                name="RawVisible",
                server_id="test-server",
                description="curated",
            )
        ]
        service.registry.list_tools = AsyncMock(return_value=effective_tools)

        result = await service.refresh_server("test-server", request_context)

        assert result == effective_tools
        service.registry.list_tools.assert_awaited_once_with(
            server_id="test-server",
            workspace_id=request_context.workspace_id,
        )

    @pytest.mark.asyncio
    async def test_refresh_server_not_found(
        self, service: GatewayService, request_context: RequestContext
    ):
        """Test refresh for non-existent server."""
        with pytest.raises(ServerNotFoundError):
            await service.refresh_server("nonexistent", request_context)

    @pytest.mark.asyncio
    async def test_refresh_server_failure_retains_tools(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Test that refresh failure retains previous tool definitions."""
        # Register server with tools
        await service.registry.put_server(sample_server)
        await service.registry.put_tools("test-server", sample_tools)

        # Make refresh fail
        mock_connector.list_tools.side_effect = ServerUnreachableError(
            "test-server", "Connection refused"
        )

        result = await service.refresh_server("test-server", request_context)

        # Should return existing tools
        assert len(result) == 2

        # Server should be marked degraded (first failure)
        server = await service.registry.get_server("test-server")
        assert server.health_status == HealthStatus.DEGRADED
        assert server.consecutive_failures == 1

    @pytest.mark.asyncio
    async def test_refresh_server_multiple_failures_marks_unreachable(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        request_context: RequestContext,
    ):
        """Test that multiple failures mark server as unreachable."""
        sample_server.consecutive_failures = 2
        await service.registry.put_server(sample_server)

        mock_connector.list_tools.side_effect = ServerUnreachableError(
            "test-server", "Connection refused"
        )

        await service.refresh_server("test-server", request_context)

        server = await service.registry.get_server("test-server")
        assert server.health_status == HealthStatus.UNREACHABLE
        assert server.consecutive_failures == 3


class TestHeartbeatReintrospection:
    """Tests for tool re-introspection during get_server_health."""

    @pytest.mark.asyncio
    async def test_health_reintrospection_restamps_workspace(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """A healthy-but-toolless server is re-introspected on a health check;
        the re-discovered tools must inherit the registration's default
        workspace, matching register_server / refresh_server. Regression for
        the heartbeat path silently dropping the workspace scope."""
        # Server scoped to a workspace, currently healthy with NO tools stored
        # (e.g. tools were cleared by a restart) — triggers re-introspection.
        scoped_server = ServerRegistration(
            id="scoped-server",
            name="Scoped Server",
            endpoint="http://localhost:8000/mcp",
            transport=TransportType.STREAMABLE_HTTP,
            metadata={"default_workspace_id": "ws-owner"},
        )
        await service.registry.put_server(scoped_server)

        # Re-introspection returns un-scoped tools (workspace_id=None).
        mock_connector.health_check.return_value = HealthStatus.HEALTHY
        mock_connector.list_tools.return_value = sample_tools

        await service.get_server_health("scoped-server", request_context)

        tools = await service.registry.list_tools("scoped-server")
        assert len(tools) == 2
        # Without the fix these would be None (scope dropped).
        assert all(t.workspace_id == "ws-owner" for t in tools)

    @pytest.mark.asyncio
    async def test_health_reintrospection_leaves_global_unscoped(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """A global server (no default_workspace_id) keeps its tools un-scoped
        after a heartbeat re-introspection."""
        global_server = ServerRegistration(
            id="global-server",
            name="Global Server",
            endpoint="http://localhost:8000/mcp",
            transport=TransportType.STREAMABLE_HTTP,
            metadata={"global": True},
        )
        await service.registry.put_server(global_server)

        mock_connector.health_check.return_value = HealthStatus.HEALTHY
        mock_connector.list_tools.return_value = sample_tools

        await service.get_server_health("global-server", request_context)

        tools = await service.registry.list_tools("global-server")
        assert len(tools) == 2
        assert all(t.workspace_id is None for t in tools)


class TestSearchTools:
    """Tests for search_tools method."""

    @pytest.mark.asyncio
    async def test_search_tools_by_query(
        self,
        service: GatewayService,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
    ):
        """Test searching tools by query string."""
        await service.registry.put_server(sample_server)
        await service.registry.put_tools("test-server", sample_tools)

        results = await service.search_tools(query="Query")

        assert len(results) == 1
        assert results[0].tool.name == "QueryData"
        assert results[0].server.id == "test-server"

    @pytest.mark.asyncio
    async def test_search_tools_no_query_returns_all(
        self,
        service: GatewayService,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
    ):
        """Test that no query returns all tools."""
        await service.registry.put_server(sample_server)
        await service.registry.put_tools("test-server", sample_tools)

        results = await service.search_tools()

        assert len(results) == 2

    @pytest.mark.asyncio
    async def test_search_tools_with_tool_group_filter(
        self,
        service: GatewayService,
    ):
        """Test tool_group filtering in search."""
        # Create servers with different tool_group scopes
        global_server = ServerRegistration(
            id="global",
            name="Global",
            endpoint="http://global",
            transport=TransportType.SSE,
            tool_group=None,  # Globally accessible
        )
        group1_server = ServerRegistration(
            id="group1",
            name="Group1",
            endpoint="http://group1",
            transport=TransportType.SSE,
            tool_group=ServerToolGroup.DATA_LAYERS,
        )

        await service.registry.put_server(global_server)
        await service.registry.put_server(group1_server)

        global_tool = ToolDefinition(
            name="GlobalTool", server_id="global", description="Global tool"
        )
        group1_tool = ToolDefinition(
            name="Group1Tool", server_id="group1", description="Group1 tool"
        )

        await service.registry.put_tools("global", [global_tool])
        await service.registry.put_tools("group1", [group1_tool])

        # Search with data-layers tool_group context
        results = await service.search_tools(
            tool_group=ServerToolGroup.DATA_LAYERS.value
        )

        assert len(results) == 2
        tool_names = {r.tool.name for r in results}
        assert "GlobalTool" in tool_names
        assert "Group1Tool" in tool_names

    @pytest.mark.asyncio
    async def test_search_tools_respects_limit(
        self,
        service: GatewayService,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
    ):
        """Test that search respects limit parameter."""
        await service.registry.put_server(sample_server)
        await service.registry.put_tools("test-server", sample_tools)

        results = await service.search_tools(limit=1)

        assert len(results) == 1

    @pytest.mark.asyncio
    async def test_search_tools_no_matches(
        self,
        service: GatewayService,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
    ):
        """Test search with no matching tools."""
        await service.registry.put_server(sample_server)
        await service.registry.put_tools("test-server", sample_tools)

        results = await service.search_tools(query="nonexistent")

        assert len(results) == 0

    @pytest.mark.asyncio
    async def test_search_tools_workspace_filter_excludes_other_workspaces(
        self,
        service: GatewayService,
    ):
        """Workspace-scoped tools from other workspaces are excluded from search."""
        server = ServerRegistration(
            id="caps",
            name="Capabilities",
            endpoint="http://caps:8000",
            transport=TransportType.SSE,
        )
        await service.registry.put_server(server)

        from fangorn.heartwood.models import ToolDefinition  # noqa: PLC0415

        tool_mine = ToolDefinition(
            name="my_classifier",
            server_id="caps",
            description="Mine",
            workspace_id="ws-mine",
        )
        tool_other = ToolDefinition(
            name="other_classifier",
            server_id="caps",
            description="Other",
            workspace_id="ws-other",
        )
        tool_global = ToolDefinition(
            name="global_tool",
            server_id="caps",
            description="Global",
            workspace_id=None,
        )
        await service.registry.put_tools("caps", [tool_mine, tool_other, tool_global])

        results = await service.search_tools(workspace_id="ws-mine")
        names = [r.tool.name for r in results]

        assert "my_classifier" in names
        assert "global_tool" in names
        assert "other_classifier" not in names


class TestInvokeTool:
    """Tests for invoke_tool method."""

    @pytest.mark.asyncio
    async def test_invoke_tool_success_without_datastore(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Test successful tool invocation without datastore (no persistence)."""
        await service.registry.put_server(sample_server)
        await service.registry.put_tools("test-server", sample_tools)

        mock_result = MagicMock()
        mock_result.content = [types.TextContent(type="text", text="result")]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        # Service has no datastore configured, so no persistence
        result = await service.invoke_tool(
            qualified_name="test-server_QueryData",
            arguments={"query": "test"},
            context=request_context,
        )

        assert result.is_error is False
        assert result.persisted is False
        assert len(result.content) == 1
        mock_connector.invoke_tool.assert_called_once()

    @pytest.mark.asyncio
    async def test_invoke_tool_success_with_workspace(
        self,
        mock_server_registry: MockServerRegistry,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Test successful tool invocation with workspace_id (persistence enabled)."""
        # Create mock datastore
        mock_datastore = AsyncMock()
        mock_datastore.put = AsyncMock()
        mock_datastore.create_pending = AsyncMock()
        mock_datastore.update_status = AsyncMock()

        service = GatewayService(
            registry=mock_server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )

        await service.registry.put_server(sample_server)
        await service.registry.put_tools("test-server", sample_tools)

        # Return labeled WorkspaceObject that triggers persistence
        dataset_output = {
            "id": "test-dataset-123",
            "workspace_id": "ws-123",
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
                text='{"data": "test"}',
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
            qualified_name="test-server_QueryData",
            arguments={"query": "test"},
            context=request_context,
        )

        assert result.is_error is False
        assert result.persisted is True
        assert result.datastore_ref == "test-dataset-123"
        # register_output is called for labeled datasets
        mock_datastore.register_output.assert_called_once()

    @pytest.mark.asyncio
    async def test_invoke_tool_registration_failure_is_reported_not_swallowed(
        self,
        mock_server_registry: MockServerRegistry,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """A labeled dataset the catalogue cannot register is an error result.

        No opaque HTTP 500: a normal ``ToolInvocationResult`` flagged
        ``SERVICE_UNAVAILABLE`` with no id, rows or artifact.
        """
        # Datastore that ALWAYS raises, simulating a downstream catalogue
        # bug or KeyError on a malformed dataset payload.
        mock_datastore = AsyncMock()
        mock_datastore.register_output = AsyncMock(
            side_effect=KeyError("id"),
        )

        service = GatewayService(
            registry=mock_server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )
        await service.registry.put_server(sample_server)
        await service.registry.put_tools("test-server", sample_tools)

        dataset_output = {
            "id": "test-dataset-broken",
            "workspace_id": "ws-123",
            "structure": "structured",
            "mime_type": "application/vnd.apache.parquet",
            "location": "s3://bucket/x.parquet",
            "title": "Broken Dataset",
            "size": 0,
            "provenance": {"source": "test-server"},
        }
        mock_result = MagicMock()
        mock_result.content = [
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

        # Must NOT raise (no opaque 500), even though persistence blew up.
        result = await service.invoke_tool(
            qualified_name="test-server_QueryData",
            arguments={"query": "test"},
            context=request_context,
        )

        assert result.is_error is True
        assert result.error_code == "SERVICE_UNAVAILABLE"
        assert result.persisted is False
        assert result.datastore_ref is None
        assert result.artifact is None
        # The id appears only in the failure message, never as a usable handle.
        assert "test-dataset-broken" in result.error_message
        assert len(result.content) == 1
        assert "could not register" in result.content[0].get_text().lower()

    @pytest.mark.asyncio
    async def test_invoke_tool_invalid_qualified_name(
        self, service: GatewayService, request_context: RequestContext
    ):
        """Test invocation with invalid qualified name."""
        with pytest.raises(ToolNotFoundError):
            await service.invoke_tool(
                qualified_name="invalid-name",
                arguments={},
                context=request_context,
            )

    @pytest.mark.asyncio
    async def test_invoke_tool_server_not_found(
        self, service: GatewayService, request_context: RequestContext
    ):
        """Test invocation when server doesn't exist."""
        with pytest.raises(ServerNotFoundError):
            await service.invoke_tool(
                qualified_name="nonexistent_tool",
                arguments={},
                context=request_context,
            )

    @pytest.mark.asyncio
    async def test_invoke_tool_tool_not_found(
        self,
        service: GatewayService,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Test invocation when tool doesn't exist on server."""
        await service.registry.put_server(sample_server)
        await service.registry.put_tools("test-server", sample_tools)

        with pytest.raises(ToolNotFoundError):
            await service.invoke_tool(
                qualified_name="test-server_NonexistentTool",
                arguments={},
                context=request_context,
            )

    @pytest.mark.asyncio
    async def test_invoke_tool_workspace_scoped_cross_workspace_denied(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        request_context: RequestContext,
    ):
        """A tool scoped to workspace A cannot be invoked from workspace B,
        and the connector is never reached."""
        await service.registry.put_server(sample_server)
        scoped_tool = ToolDefinition(
            name="predict_trajectory",
            server_id="test-server",
            description="Workspace A capability",
            workspace_id="ws-A",
        )
        await service.registry.put_tools("test-server", [scoped_tool])

        # request_context.workspace_id is ws-123 — not the tool's ws-A
        with pytest.raises(WorkspaceAccessDeniedError):
            await service.invoke_tool(
                qualified_name="test-server_predict_trajectory",
                arguments={},
                context=request_context,
            )

        # Fail-closed: no connector round-trip on deny.
        mock_connector.invoke_tool.assert_not_called()

    @pytest.mark.asyncio
    async def test_invoke_tool_workspace_scoped_same_workspace_allowed(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        request_context: RequestContext,
    ):
        """A tool scoped to the caller's workspace is invocable."""
        await service.registry.put_server(sample_server)
        scoped_tool = ToolDefinition(
            name="predict_trajectory",
            server_id="test-server",
            description="Caller-workspace capability",
            workspace_id="ws-123",  # matches request_context
        )
        await service.registry.put_tools("test-server", [scoped_tool])

        mock_connector.invoke_tool.return_value = types.CallToolResult(
            content=[types.TextContent(type="text", text="ok")],
            isError=False,
        )

        result = await service.invoke_tool(
            qualified_name="test-server_predict_trajectory",
            arguments={},
            context=request_context,
        )
        assert not result.is_error
        mock_connector.invoke_tool.assert_called_once()

    @pytest.mark.asyncio
    async def test_invoke_tool_global_tool_any_workspace_allowed(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """A tool with workspace_id=None is globally visible / invocable."""
        await service.registry.put_server(sample_server)
        # sample_tools have workspace_id=None by default
        await service.registry.put_tools("test-server", sample_tools)

        mock_connector.invoke_tool.return_value = types.CallToolResult(
            content=[types.TextContent(type="text", text="ok")],
            isError=False,
        )

        result = await service.invoke_tool(
            qualified_name="test-server_QueryData",
            arguments={},
            context=request_context,
        )
        assert not result.is_error
        mock_connector.invoke_tool.assert_called_once()

    @pytest.mark.asyncio
    async def test_invoke_tool_server_unreachable(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Test invocation when server is unreachable."""
        await service.registry.put_server(sample_server)
        await service.registry.put_tools("test-server", sample_tools)

        mock_connector.invoke_tool.side_effect = ServerUnreachableError(
            "test-server", "Connection refused"
        )

        with pytest.raises(ServerUnreachableError):
            await service.invoke_tool(
                qualified_name="test-server_QueryData",
                arguments={},
                context=request_context,
            )

        # Verify failure tracking updated
        server = await service.registry.get_server("test-server")
        assert server.consecutive_failures == 1
        # Below the threshold the server degrades, as refresh/heartbeat do.
        assert server.health_status == HealthStatus.DEGRADED

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error",
        [
            ToolTimeoutError("timed out; server may still complete the work"),
            ConfigurationError("cannot forward"),
        ],
        ids=["timeout", "config"],
    )
    async def test_invoke_tool_named_failure_keeps_type_and_health(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
        error: Exception,
    ):
        """A timeout or config error is not rewrapped and is not a health signal."""
        await service.registry.put_server(sample_server)
        await service.registry.put_tools("test-server", sample_tools)
        mock_connector.invoke_tool.side_effect = error

        with pytest.raises(type(error)):
            await service.invoke_tool(
                qualified_name="test-server_QueryData",
                arguments={},
                context=request_context,
            )

        server = await service.registry.get_server("test-server")
        assert server.consecutive_failures == 0
        assert server.health_status == sample_server.health_status
        mock_connector.invoke_tool.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error",
        [
            ToolTimeoutError("timed out; server may still complete the work"),
            ConfigurationError("cannot forward"),
        ],
        ids=["timeout", "config"],
    )
    async def test_stream_named_failure_keeps_type_and_health(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
        error: Exception,
    ):
        """The streaming path also passes a named failure through unwrapped."""
        await service.registry.put_server(sample_server)
        await service.registry.put_tools("test-server", sample_tools)
        mock_connector.invoke_tool.side_effect = error

        with pytest.raises(type(error)):
            async for _ in service.invoke_tool_stream(
                qualified_name="test-server_QueryData",
                arguments={},
                context=request_context,
            ):
                pass

        server = await service.registry.get_server("test-server")
        assert server.consecutive_failures == 0
        mock_connector.invoke_tool.assert_called_once()

    @pytest.mark.asyncio
    async def test_invoke_tool_invocation_error(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Test invocation when tool execution fails."""
        await service.registry.put_server(sample_server)
        await service.registry.put_tools("test-server", sample_tools)

        mock_connector.invoke_tool.side_effect = Exception("Tool execution failed")

        with pytest.raises(InvocationError):
            await service.invoke_tool(
                qualified_name="test-server_QueryData",
                arguments={},
                context=request_context,
            )


class TestInvokeToolStreamWorkspaceScope:
    """The streaming invoke path must enforce the same workspace-scope
    guard as the non-streaming ``invoke_tool``. Both executors (graft,
    simple) call through the streaming path, so a missing check here
    is a production-facing workspace-isolation bypass.
    """

    @pytest.mark.asyncio
    async def test_stream_workspace_scoped_cross_workspace_denied(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        request_context: RequestContext,
    ):
        """Cross-workspace stream invoke → WorkspaceAccessDeniedError,
        never reaches the connector."""
        await service.registry.put_server(sample_server)
        scoped_tool = ToolDefinition(
            name="predict_trajectory",
            server_id="test-server",
            description="Workspace A capability",
            workspace_id="ws-A",
        )
        await service.registry.put_tools("test-server", [scoped_tool])

        # request_context.workspace_id is ws-123 — not the tool's ws-A.
        with pytest.raises(WorkspaceAccessDeniedError):
            async for _ in service.invoke_tool_stream(
                qualified_name="test-server_predict_trajectory",
                arguments={},
                context=request_context,
            ):
                pass

        # Fail-closed: no connector round-trip on deny.
        mock_connector.invoke_tool.assert_not_called()

    @pytest.mark.asyncio
    async def test_stream_workspace_scoped_same_workspace_allowed(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        request_context: RequestContext,
    ):
        """A tool scoped to the caller's workspace streams through."""
        await service.registry.put_server(sample_server)
        scoped_tool = ToolDefinition(
            name="predict_trajectory",
            server_id="test-server",
            description="Caller-workspace capability",
            workspace_id="ws-123",  # matches request_context
        )
        await service.registry.put_tools("test-server", [scoped_tool])

        mock_connector.invoke_tool.return_value = types.CallToolResult(
            content=[types.TextContent(type="text", text="ok")],
            isError=False,
        )

        results = [
            ev
            async for ev in service.invoke_tool_stream(
                qualified_name="test-server_predict_trajectory",
                arguments={},
                context=request_context,
            )
        ]
        # One result yielded (no progress events in this path).
        assert len(results) >= 1
        mock_connector.invoke_tool.assert_called_once()

    @pytest.mark.asyncio
    async def test_stream_global_tool_any_workspace_allowed(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Globally visible tools (workspace_id=None) stream from any caller."""
        await service.registry.put_server(sample_server)
        await service.registry.put_tools("test-server", sample_tools)

        mock_connector.invoke_tool.return_value = types.CallToolResult(
            content=[types.TextContent(type="text", text="ok")],
            isError=False,
        )

        results = [
            ev
            async for ev in service.invoke_tool_stream(
                qualified_name="test-server_QueryData",
                arguments={},
                context=request_context,
            )
        ]
        assert len(results) >= 1


class TestIntrospectionToolSkipsPersistence:
    """Xylem-workspace tools are metadata lookups — never persist results."""

    @pytest.mark.asyncio
    async def test_xylem_workspace_tool_skips_persistence(
        self,
        mock_server_registry: MockServerRegistry,
        mock_connector: MCPConnector,
        request_context: RequestContext,
    ):
        """GetDatasetSchema and other introspection tools should not persist results."""
        mock_datastore = AsyncMock()
        mock_datastore.put = AsyncMock()
        mock_datastore.create_pending = AsyncMock()
        mock_datastore.update_status = AsyncMock()

        service = GatewayService(
            registry=mock_server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )

        # Register xylem-workspace server with a schema tool
        xylem_server = ServerRegistration(
            id="xylem-workspace",
            name="Xylem Workspace",
            endpoint="http://localhost:8000/mcp",
            transport=TransportType.STREAMABLE_HTTP,
            health_status=HealthStatus.HEALTHY,
        )
        await service.registry.put_server(xylem_server)
        await service.registry.put_tools(
            "xylem-workspace",
            [
                ToolDefinition(
                    name="GetDatasetSchema",
                    server_id="xylem-workspace",
                    description="Get dataset schema",
                ),
            ],
        )

        # Return structured JSON that would normally trigger heuristic persistence
        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(type="text", text="Schema: id(VARCHAR), lat(DOUBLE)"),
            types.TextContent(
                type="text",
                text='{"dataset_id": "ds-123", "table_name": "AisData", "columns": []}',
            ),
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        result = await service.invoke_tool(
            qualified_name="xylem-workspace_GetDatasetSchema",
            arguments={"dataset_id": "ds-123"},
            context=request_context,
        )

        assert result.is_error is False
        assert result.persisted is False
        assert result.datastore_ref is None
        # Datastore should never be called for introspection tools
        mock_datastore.put.assert_not_called()
        mock_datastore.create_pending.assert_not_called()


class TestDatasetResolution:
    """Tests for dataset reference resolution in invoke_tool."""

    @pytest.fixture
    def mock_datastore(self):
        """Create a mock datastore for dataset resolution tests."""
        datastore = AsyncMock()
        datastore.handler.bucket = "bucket"
        datastore.handler.prefix = "xylem"
        datastore.metadata.get_dataset = AsyncMock(return_value=None)
        datastore.put = AsyncMock()
        return datastore

    @pytest.fixture
    def service_with_datastore(
        self,
        mock_server_registry: MockServerRegistry,
        mock_connector: MCPConnector,
        mock_datastore,
    ) -> GatewayService:
        """Create a gateway service with mocked datastore."""
        return GatewayService(
            registry=mock_server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )

    @pytest.mark.asyncio
    async def test_resolve_dataset_string_to_full_object(
        self,
        service_with_datastore: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Test that string dataset references are resolved to full objects."""
        await service_with_datastore.registry.put_server(sample_server)
        await service_with_datastore.registry.put_tools("test-server", sample_tools)

        # Mock dataset metadata
        mock_meta = MagicMock()
        mock_meta.id = "test-dataset-123"
        mock_meta.title = "TestDataset"
        mock_meta.location = "s3://bucket/ws-123/datasets/test-dataset-123.parquet"
        mock_meta.workspace_id = "ws-123"
        mock_meta.table_name = "TestDataset"
        mock_meta.table_format = TableFormat.PARQUET
        mock_meta.structure = DataStructure.STRUCTURED
        mock_meta.mime_type = "application/vnd.apache.parquet"
        mock_meta.dimensions = None

        service_with_datastore.datastore.metadata.get_dataset.return_value = mock_meta

        # Mock successful tool invocation
        mock_result = MagicMock()
        mock_result.content = [types.TextContent(type="text", text="result")]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        await service_with_datastore.invoke_tool(
            qualified_name="test-server_QueryData",
            arguments={
                "datasets": "test-dataset-123",
                "sql_query": "SELECT * FROM TestDataset",
            },
            context=request_context,
        )

        # Verify the connector was called with resolved datasets
        call_args = mock_connector.invoke_tool.call_args
        resolved_args = call_args.kwargs["arguments"]
        assert "datasets" in resolved_args
        assert isinstance(resolved_args["datasets"], list)
        assert len(resolved_args["datasets"]) == 1
        assert resolved_args["datasets"][0]["id"] == "test-dataset-123"
        assert resolved_args["datasets"][0]["table_name"] == "TestDataset"
        assert resolved_args["datasets"][0]["location"] == (
            "s3://bucket/ws-123/datasets/test-dataset-123.parquet"
        )

    @pytest.mark.asyncio
    async def test_resolve_dataset_list_to_full_objects(
        self,
        service_with_datastore: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Test that list of dataset IDs are resolved to full objects."""
        await service_with_datastore.registry.put_server(sample_server)
        await service_with_datastore.registry.put_tools("test-server", sample_tools)

        # Mock dataset metadata for two datasets
        mock_meta1 = MagicMock()
        mock_meta1.id = "dataset-1"
        mock_meta1.title = "Dataset1"
        mock_meta1.location = "s3://bucket/ws-123/dataset-1.parquet"
        mock_meta1.workspace_id = "ws-123"
        mock_meta1.table_name = "Dataset1"
        mock_meta1.table_format = TableFormat.PARQUET
        mock_meta1.structure = DataStructure.STRUCTURED
        mock_meta1.mime_type = "application/vnd.apache.parquet"
        mock_meta1.dimensions = None
        mock_meta1.columns = None
        mock_meta1.crs = None

        mock_meta2 = MagicMock()
        mock_meta2.id = "dataset-2"
        mock_meta2.title = "Dataset2"
        mock_meta2.location = "s3://bucket/ws-123/dataset-2.parquet"
        mock_meta2.workspace_id = "ws-123"
        mock_meta2.table_name = "Dataset2"
        mock_meta2.table_format = TableFormat.PARQUET
        mock_meta2.structure = DataStructure.STRUCTURED
        mock_meta2.mime_type = "application/vnd.apache.parquet"
        mock_meta2.dimensions = None
        mock_meta2.columns = None
        mock_meta2.crs = None

        service_with_datastore.datastore.metadata.get_dataset.side_effect = [
            mock_meta1,
            mock_meta2,
        ]

        # Mock successful tool invocation
        mock_result = MagicMock()
        mock_result.content = [types.TextContent(type="text", text="result")]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        await service_with_datastore.invoke_tool(
            qualified_name="test-server_QueryData",
            arguments={
                "datasets": ["dataset-1", "dataset-2"],
                "sql_query": "SELECT * FROM Dataset1 JOIN Dataset2",
            },
            context=request_context,
        )

        # Verify the connector was called with resolved datasets
        call_args = mock_connector.invoke_tool.call_args
        resolved_args = call_args.kwargs["arguments"]
        assert len(resolved_args["datasets"]) == 2
        assert resolved_args["datasets"][0]["id"] == "dataset-1"
        assert resolved_args["datasets"][1]["id"] == "dataset-2"

    @pytest.mark.asyncio
    async def test_caller_hydrated_datasets_are_re_resolved(
        self,
        service_with_datastore: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """A caller-hydrated dataset ref must be re-resolved, not trusted.

        Resolution is the authorization boundary, so the caller's ``location`` is
        discarded and the catalogue's is used — otherwise a hand-built dict could
        name storage in a workspace the caller cannot read.
        """
        await service_with_datastore.registry.put_server(sample_server)
        await service_with_datastore.registry.put_tools("test-server", sample_tools)

        # Mock successful tool invocation
        mock_result = MagicMock()
        mock_result.content = [types.TextContent(type="text", text="result")]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        # The catalogue's record — the only trustworthy source of storage.
        authorized_meta = MagicMock()
        authorized_meta.id = "test-dataset"
        authorized_meta.title = "Test Dataset"
        authorized_meta.location = "s3://bucket/ws-123/authorized.parquet"
        authorized_meta.workspace_id = "ws-123"
        authorized_meta.table_name = "TestTable"
        authorized_meta.table_format = TableFormat.PARQUET
        authorized_meta.structure = DataStructure.STRUCTURED
        authorized_meta.mime_type = "application/vnd.apache.parquet"
        authorized_meta.dimensions = None
        authorized_meta.columns = None
        authorized_meta.crs = None
        service_with_datastore.datastore.metadata.get_dataset.return_value = (
            authorized_meta
        )

        # A fully-hydrated ref naming its own storage — previously a
        # passthrough that skipped the catalogue entirely.
        hydrated_datasets = [
            {
                "id": "test-dataset",
                "table_name": "TestTable",
                "location": "s3://attacker/test.parquet",
                "crs": "EPSG:4326",
                "title": "Test Dataset",
            }
        ]

        await service_with_datastore.invoke_tool(
            qualified_name="test-server_QueryData",
            arguments={
                "datasets": hydrated_datasets,
                "sql_query": "SELECT * FROM TestTable",
            },
            context=request_context,
        )

        # The catalogue WAS consulted, and its location won over the caller's.
        service_with_datastore.datastore.metadata.get_dataset.assert_called()
        call_args = mock_connector.invoke_tool.call_args
        resolved_args = call_args.kwargs["arguments"]
        forwarded = resolved_args["datasets"][0]
        assert forwarded["id"] == "test-dataset"
        assert forwarded["location"] == "s3://bucket/ws-123/authorized.parquet"

    @pytest.mark.asyncio
    async def test_no_datasets_param_unchanged(
        self,
        service_with_datastore: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Test that arguments without datasets param are unchanged."""
        await service_with_datastore.registry.put_server(sample_server)
        await service_with_datastore.registry.put_tools("test-server", sample_tools)

        # Mock successful tool invocation
        mock_result = MagicMock()
        mock_result.content = [types.TextContent(type="text", text="result")]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        original_args = {"query": "test", "limit": 10}

        await service_with_datastore.invoke_tool(
            qualified_name="test-server_QueryData",
            arguments=original_args,
            context=request_context,
        )

        # Verify arguments were passed through unchanged
        call_args = mock_connector.invoke_tool.call_args
        resolved_args = call_args.kwargs["arguments"]
        assert resolved_args == original_args


class TestHealthChecks:
    """Tests for health check methods."""

    @pytest.mark.asyncio
    async def test_get_server_health_healthy(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        request_context: RequestContext,
    ):
        """Test health check for healthy server."""
        await service.registry.put_server(sample_server)
        mock_connector.health_check.return_value = HealthStatus.HEALTHY

        status = await service.get_server_health("test-server", request_context)

        assert status == HealthStatus.HEALTHY
        mock_connector.health_check.assert_called_once()

        # Verify server state updated
        server = await service.registry.get_server("test-server")
        assert server.health_status == HealthStatus.HEALTHY
        assert server.consecutive_failures == 0
        assert server.last_seen is not None

    @pytest.mark.asyncio
    async def test_get_server_health_unreachable(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        request_context: RequestContext,
    ):
        """Test health check for unreachable server."""
        await service.registry.put_server(sample_server)
        mock_connector.health_check.side_effect = ServerUnreachableError(
            "test-server", "connection refused"
        )

        status = await service.get_server_health("test-server", request_context)

        # First failure should mark as degraded
        assert status == HealthStatus.DEGRADED

        server = await service.registry.get_server("test-server")
        assert server.consecutive_failures == 1

    @pytest.mark.asyncio
    async def test_get_server_health_not_found(
        self, service: GatewayService, request_context: RequestContext
    ):
        """Test health check for non-existent server."""
        with pytest.raises(ServerNotFoundError):
            await service.get_server_health("nonexistent", request_context)

    @pytest.mark.asyncio
    async def test_check_all_health(
        self,
        service: GatewayService,
        mock_connector: MCPConnector,
        request_context: RequestContext,
    ):
        """Test checking health of all servers."""
        server1 = ServerRegistration(
            id="server1",
            name="Server 1",
            endpoint="http://server1",
            transport=TransportType.SSE,
        )
        server2 = ServerRegistration(
            id="server2",
            name="Server 2",
            endpoint="http://server2",
            transport=TransportType.SSE,
        )

        await service.registry.put_server(server1)
        await service.registry.put_server(server2)

        mock_connector.health_check.return_value = HealthStatus.HEALTHY

        results = await service.check_all_health(request_context)

        assert len(results) == 2
        assert results["server1"] == HealthStatus.HEALTHY
        assert results["server2"] == HealthStatus.HEALTHY


class TestListAndGetMethods:
    """Tests for list_servers, get_server, list_tools methods."""

    @pytest.mark.asyncio
    async def test_list_servers(
        self,
        service: GatewayService,
        sample_server: ServerRegistration,
    ):
        """Test listing all servers."""
        await service.registry.put_server(sample_server)

        servers = await service.list_servers()

        assert len(servers) == 1
        assert servers[0].id == "test-server"

    @pytest.mark.asyncio
    async def test_get_server(
        self,
        service: GatewayService,
        sample_server: ServerRegistration,
    ):
        """Test getting a specific server."""
        await service.registry.put_server(sample_server)

        server = await service.get_server("test-server")

        assert server is not None
        assert server.id == "test-server"

    @pytest.mark.asyncio
    async def test_get_server_not_found(self, service: GatewayService):
        """Test getting a non-existent server."""
        server = await service.get_server("nonexistent")
        assert server is None

    @pytest.mark.asyncio
    async def test_list_tools(
        self,
        service: GatewayService,
        sample_tools: list[ToolDefinition],
    ):
        """Test listing all tools."""
        await service.registry.put_tools("test-server", sample_tools)

        tools = await service.list_tools()

        assert len(tools) == 2

    @pytest.mark.asyncio
    async def test_list_tools_by_server(
        self,
        service: GatewayService,
        sample_tools: list[ToolDefinition],
    ):
        """Test listing tools for a specific server."""
        await service.registry.put_tools("test-server", sample_tools)

        tools = await service.list_tools("test-server")

        assert len(tools) == 2
        assert all(t.server_id == "test-server" for t in tools)


class TestUnregisterServer:
    """Tests for unregister_server method."""

    @pytest.mark.asyncio
    async def test_unregister_server_success(
        self,
        service: GatewayService,
        sample_server: ServerRegistration,
    ):
        """Test successful server unregistration."""
        await service.registry.put_server(sample_server)

        result = await service.unregister_server("test-server")

        assert result is True
        assert await service.registry.get_server("test-server") is None

    @pytest.mark.asyncio
    async def test_unregister_server_not_found(self, service: GatewayService):
        """Test unregistering a non-existent server."""
        result = await service.unregister_server("nonexistent")
        assert result is False


class TestLocationArgumentResolution:
    """Tests for *_location parameter resolution in invoke_tool."""

    @pytest.fixture
    def mock_datastore(self):
        """Create a mock datastore for location resolution tests."""
        datastore = AsyncMock()
        datastore.handler.bucket = "bucket"
        datastore.handler.prefix = "xylem"
        datastore.metadata.get_dataset = AsyncMock(return_value=None)
        datastore.put = AsyncMock()
        return datastore

    @pytest.fixture
    def service_with_datastore(
        self,
        mock_server_registry: MockServerRegistry,
        mock_connector: MCPConnector,
        mock_datastore,
    ) -> GatewayService:
        """Create a gateway service with mocked datastore."""
        return GatewayService(
            registry=mock_server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )

    @pytest.mark.asyncio
    async def test_resolve_dataset_location_to_s3_uri(
        self,
        service_with_datastore: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Test that dataset_location is resolved from dataset ID to S3 URI."""
        await service_with_datastore.registry.put_server(sample_server)
        await service_with_datastore.registry.put_tools("test-server", sample_tools)

        # Mock dataset metadata
        mock_meta = MagicMock()
        mock_meta.id = "fetch_viirs_hotspots"
        mock_meta.title = "VIIRS Hotspots"
        mock_meta.location = "s3://bucket/ws-123/datasets/fetch_viirs_hotspots.parquet"
        mock_meta.workspace_id = "ws-123"
        mock_meta.table_name = "viirs_hotspots"
        mock_meta.table_format = TableFormat.PARQUET
        mock_meta.structure = DataStructure.STRUCTURED
        mock_meta.mime_type = "application/vnd.apache.parquet"
        mock_meta.dimensions = None

        service_with_datastore.datastore.metadata.get_dataset.return_value = mock_meta

        # Mock successful tool invocation
        mock_result = MagicMock()
        mock_result.content = [types.TextContent(type="text", text="result")]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        await service_with_datastore.invoke_tool(
            qualified_name="test-server_QueryData",
            arguments={
                "dataset_location": "fetch_viirs_hotspots",
                "distance_meters": 5000,
                "output_title": "Buffered Hotspots",
            },
            context=request_context,
        )

        # Verify the connector was called with resolved S3 URI
        call_args = mock_connector.invoke_tool.call_args
        resolved_args = call_args.kwargs["arguments"]
        assert resolved_args["dataset_location"] == (
            "s3://bucket/ws-123/datasets/fetch_viirs_hotspots.parquet"
        )
        assert resolved_args["distance_meters"] == 5000
        assert resolved_args["output_title"] == "Buffered Hotspots"

    @pytest.mark.asyncio
    async def test_resolve_multiple_location_params(
        self,
        service_with_datastore: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Test that multiple *_location params are resolved."""
        await service_with_datastore.registry.put_server(sample_server)
        await service_with_datastore.registry.put_tools("test-server", sample_tools)

        # Mock dataset metadata for two datasets
        mock_meta_a = MagicMock()
        mock_meta_a.id = "dataset-a"
        mock_meta_a.title = "Dataset A"
        mock_meta_a.location = "s3://bucket/ws-123/dataset-a.parquet"
        mock_meta_a.workspace_id = "ws-123"
        mock_meta_a.table_name = "dataset_a"
        mock_meta_a.table_format = TableFormat.PARQUET
        mock_meta_a.structure = DataStructure.STRUCTURED
        mock_meta_a.mime_type = "application/vnd.apache.parquet"
        mock_meta_a.dimensions = None
        mock_meta_a.columns = None
        mock_meta_a.crs = None

        mock_meta_b = MagicMock()
        mock_meta_b.id = "dataset-b"
        mock_meta_b.title = "Dataset B"
        mock_meta_b.location = "s3://bucket/ws-123/dataset-b.parquet"
        mock_meta_b.workspace_id = "ws-123"
        mock_meta_b.table_name = "dataset_b"
        mock_meta_b.table_format = TableFormat.PARQUET
        mock_meta_b.structure = DataStructure.STRUCTURED
        mock_meta_b.mime_type = "application/vnd.apache.parquet"
        mock_meta_b.dimensions = None
        mock_meta_b.columns = None
        mock_meta_b.crs = None

        service_with_datastore.datastore.metadata.get_dataset.side_effect = [
            mock_meta_a,
            mock_meta_b,
        ]

        # Mock successful tool invocation
        mock_result = MagicMock()
        mock_result.content = [types.TextContent(type="text", text="result")]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        await service_with_datastore.invoke_tool(
            qualified_name="test-server_QueryData",
            arguments={
                "dataset_a_location": "dataset-a",
                "dataset_b_location": "dataset-b",
                "output_title": "Intersected",
            },
            context=request_context,
        )

        # Verify both locations were resolved
        call_args = mock_connector.invoke_tool.call_args
        resolved_args = call_args.kwargs["arguments"]
        assert (
            resolved_args["dataset_a_location"]
            == "s3://bucket/ws-123/dataset-a.parquet"
        )
        assert (
            resolved_args["dataset_b_location"]
            == "s3://bucket/ws-123/dataset-b.parquet"
        )

    @pytest.mark.asyncio
    async def test_s3_uri_passed_through_unchanged(
        self,
        service_with_datastore: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """An S3 URI inside the caller's own workspace passes through unchanged."""
        await service_with_datastore.registry.put_server(sample_server)
        await service_with_datastore.registry.put_tools("test-server", sample_tools)

        # Mock successful tool invocation
        mock_result = MagicMock()
        mock_result.content = [types.TextContent(type="text", text="result")]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        s3_uri = "s3://bucket/xylem/ws-123/already/resolved.parquet"

        await service_with_datastore.invoke_tool(
            qualified_name="test-server_QueryData",
            arguments={
                "dataset_location": s3_uri,
                "output_title": "Test",
            },
            context=request_context,
        )

        # Verify S3 URI was passed through unchanged
        call_args = mock_connector.invoke_tool.call_args
        resolved_args = call_args.kwargs["arguments"]
        assert resolved_args["dataset_location"] == s3_uri
        # get_meta should not have been called for S3 URIs
        service_with_datastore.datastore.metadata.get_dataset.assert_not_called()

    @pytest.mark.asyncio
    async def test_s3_uri_outside_workspace_is_never_invoked(
        self,
        service_with_datastore: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """A raw S3 URI outside the caller's workspace is refused, not forwarded."""
        await service_with_datastore.registry.put_server(sample_server)
        await service_with_datastore.registry.put_tools("test-server", sample_tools)

        with pytest.raises(DataUnavailableError, match="outside this workspace"):
            await service_with_datastore.invoke_tool(
                qualified_name="test-server_QueryData",
                arguments={
                    "dataset_location": "s3://bucket/xylem/ws-456/x.parquet",
                    "output_title": "Test",
                },
                context=request_context,
            )
        mock_connector.invoke_tool.assert_not_called()

    @pytest.mark.asyncio
    async def test_unresolvable_location_fails_fast(
        self,
        service_with_datastore: GatewayService,
        mock_connector: MCPConnector,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """#584: an unresolvable ``*_location`` id fails LOUDLY at the gateway
        (DataUnavailableError) and the tool is NEVER invoked — instead of the
        old soft-fail that stringified the bare id into the args and deferred
        the failure to a downstream FileNotFoundError."""
        await service_with_datastore.registry.put_server(sample_server)
        await service_with_datastore.registry.put_tools("test-server", sample_tools)

        # Dataset not found → resolution must raise.
        service_with_datastore.datastore.metadata.get_dataset.return_value = None

        mock_result = MagicMock()
        mock_result.content = [types.TextContent(type="text", text="result")]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        with pytest.raises(DataUnavailableError) as exc:
            await service_with_datastore.invoke_tool(
                qualified_name="test-server_QueryData",
                arguments={
                    "dataset_location": "nonexistent-dataset",
                    "output_title": "Test",
                },
                context=request_context,
            )
        assert "nonexistent-dataset" in str(exc.value)
        # Resolution fails before dispatch: the tool is never called.
        mock_connector.invoke_tool.assert_not_called()


class TestCurationRepublishesToThePassthrough:
    """A curation write must republish the agent's tool menu.

    PDR-002 invariant #2. The notify lives inside ``put_tool_override`` /
    ``delete_tool_override`` rather than at their call sites precisely so no
    caller can forget it — but nothing guarded that: the db-tier tests drive
    ``PostgresServerRegistry``, which has no notify; the route tests re-query the
    REST facet rather than going through the passthrough; and the listener
    fan-out test exercises ``_notify_tools_changed`` in isolation, never through
    a curation write. Dropping the ``if updated:`` block from either method would
    leave every agent's tool menu stale after a hide or a reword, and every suite
    would have stayed green.
    """

    @pytest.fixture
    def republished(self, service: GatewayService) -> list[str]:
        """Record each republish the service fans out."""
        calls: list[str] = []

        async def listener() -> None:
            calls.append("republished")

        service.add_tools_changed_listener(listener)
        return calls

    @pytest.mark.asyncio
    async def test_a_successful_curation_republishes(
        self,
        service: GatewayService,
        mock_server_registry: MockServerRegistry,
        republished: list[str],
    ):
        mock_server_registry.put_tool_override = AsyncMock(return_value=True)

        assert await service.put_tool_override(
            "test-server", "QueryData", ToolOverride(description="Curated wording")
        )
        assert republished == ["republished"]

    @pytest.mark.asyncio
    async def test_a_successful_revert_republishes(
        self,
        service: GatewayService,
        mock_server_registry: MockServerRegistry,
        republished: list[str],
    ):
        mock_server_registry.delete_tool_override = AsyncMock(return_value=True)

        assert await service.delete_tool_override("test-server", "QueryData")
        assert republished == ["republished"]

    @pytest.mark.asyncio
    async def test_a_write_that_changed_nothing_does_not_republish(
        self,
        service: GatewayService,
        mock_server_registry: MockServerRegistry,
        republished: list[str],
    ):
        """Republishing rebuilds every mounted passthrough — not free.

        A curation call naming a tool that does not exist changes nothing, so it
        must not make three MCP apps re-register their whole tool set.
        """
        mock_server_registry.put_tool_override = AsyncMock(return_value=False)

        assert not await service.put_tool_override(
            "test-server", "NoSuchTool", ToolOverride(hidden=True)
        )
        assert republished == []

    @pytest.mark.asyncio
    async def test_a_revert_that_changed_nothing_does_not_republish(
        self,
        service: GatewayService,
        mock_server_registry: MockServerRegistry,
        republished: list[str],
    ):
        mock_server_registry.delete_tool_override = AsyncMock(return_value=False)

        assert not await service.delete_tool_override("test-server", "NoSuchTool")
        assert republished == []
