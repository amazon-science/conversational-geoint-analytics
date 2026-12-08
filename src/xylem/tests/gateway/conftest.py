"""Shared pytest fixtures for gateway tests."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.heartwood.models import (
    HealthStatus,
    ServerRegistration,
    ToolDefinition,
    ToolSearchResult,
    TransportType,
)
from fangorn.xylem.infrastructure.mcp import MCPConnector


class MockServerRegistry:
    """In-memory mock registry for unit testing gateway components.

    Provides a fast, isolated implementation of the server registry interface
    for testing GatewayService, MCP tools, and API endpoints without requiring
    a real database.
    """

    def __init__(self) -> None:
        self._servers: dict[str, ServerRegistration] = {}
        self._tools: dict[str, list[ToolDefinition]] = {}

    async def list_servers(
        self, tool_group: str | None = None
    ) -> list[ServerRegistration]:
        """List all servers, optionally filtered by tool_group."""
        servers = list(self._servers.values())
        if tool_group is not None:
            servers = [
                s for s in servers if s.tool_group is None or s.tool_group == tool_group
            ]
        return servers

    async def get_server(self, server_id: str) -> ServerRegistration | None:
        """Get a server by ID."""
        return self._servers.get(server_id)

    async def put_server(self, registration: ServerRegistration) -> None:
        """Store a server registration."""
        self._servers[registration.id] = registration

    async def delete_server(self, server_id: str) -> bool:
        """Delete a server and its tools."""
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
        """List tools, optionally filtered by server_id and/or workspace."""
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
        """Store tools for a server."""
        self._tools[server_id] = list(tools)
        return True

    async def claim_tools_snapshot(self, server_id: str) -> int | None:
        return None

    async def delete_tools(self, server_id: str) -> bool:
        """Delete tools for a server."""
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
        """Search tools with filtering.

        This double stores no overrides, so ``include_hidden`` is accepted for
        port conformance and has nothing to filter. Declaring it matters anyway:
        the port grew the parameter, and a double whose signature lags the port
        fails at the call rather than at the assertion.
        """
        # Get tools filtered by server_id
        if server_id is not None:
            tools = list(self._tools.get(server_id, []))
        else:
            tools = await self.list_tools()

        # Filter by tool_group
        if tool_group is not None:
            accessible_servers = await self.list_servers(tool_group)
            accessible_ids = {s.id for s in accessible_servers}
            tools = [t for t in tools if t.server_id in accessible_ids]

        # Filter by tool_names
        if tool_names is not None:
            tools = [t for t in tools if t.name in tool_names]

        # Filter by query (simple substring match)
        if query:
            query_lower = query.lower()
            tools = [
                t
                for t in tools
                if query_lower in t.name.lower()
                or query_lower in (t.description or "").lower()
            ]

        # Filter by read_only annotation
        if read_only is not None:
            tools = [
                t
                for t in tools
                if t.annotations and t.annotations.read_only_hint == read_only
            ]

        # Filter by capabilities
        if capabilities:
            tools = [t for t in tools if any(c in t.capabilities for c in capabilities)]

        # Filter by workspace scope (NULL = globally visible)
        if workspace_id is not None:
            tools = [t for t in tools if t.workspace_id in (None, workspace_id)]

        # Apply pagination
        tools = tools[offset : offset + limit]

        # Build results with server info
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
