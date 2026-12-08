"""Tests for result_summary content after dataset persistence.

Verifies that when ToolResultPersister persists a dataset, response.content
contains only compact metadata — never raw payloads. This prevents context
overflow when tools return large payloads alongside WorkspaceObject metadata.
"""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp import types

from fangorn.heartwood.models import (
    ServerRegistration,
    ToolDefinition,
    TransportType,
)
from fangorn.heartwood.utils.context import RequestContext
from fangorn.xylem.domain.services import GatewayService
from fangorn.xylem.infrastructure.mcp import MCPConnector

from .conftest import MockServerRegistry


@pytest.fixture
def request_context() -> RequestContext:
    return RequestContext(
        principal_id="test-user",
        principal_type="user",
        workspace_id="ws-123",
        auth_token="test-jwt-token",
    )


@pytest.fixture
def mock_datastore():
    datastore = AsyncMock()
    datastore.put = AsyncMock()
    datastore.create_pending = AsyncMock()
    datastore.update_status = AsyncMock()
    datastore.get_meta = AsyncMock(return_value=None)
    return datastore


@pytest.fixture
def roots_server() -> ServerRegistration:
    return ServerRegistration(
        id="roots-esri-query",
        name="ESRI Query Server",
        endpoint="http://localhost:8001/mcp",
        transport=TransportType.STREAMABLE_HTTP,
    )


@pytest.fixture
def roots_tools() -> list[ToolDefinition]:
    return [
        ToolDefinition(
            name="QueryFeatures",
            server_id="roots-esri-query",
            description="Query ESRI features",
            capabilities=["query"],
        ),
    ]


def _total_content_chars(result) -> int:
    """Sum all text content characters in a ToolInvocationResult."""
    return sum(len(c.get_text()) for c in result.content)


class TestPersistedDatasetResponseContent:
    """When a dataset is persisted, response.content must be compact metadata only."""

    @pytest.mark.asyncio
    async def test_labeled_dataset_response_contains_only_metadata(
        self,
        mock_server_registry: MockServerRegistry,
        mock_connector: MCPConnector,
        mock_datastore,
        roots_server: ServerRegistration,
        roots_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Labeled WorkspaceObject: response content is compact metadata, not raw payload."""
        service = GatewayService(
            registry=mock_server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )
        await service.registry.put_server(roots_server)
        await service.registry.put_tools(roots_server.id, roots_tools)

        # Simulate a tool returning a large raw summary + labeled WorkspaceObject
        large_raw_payload = json.dumps([
            {"id": i, "name": f"feature-{i}"} for i in range(500)
        ])
        dataset_output = {
            "id": "ds-abc-123",
            "workspace_id": "ws-123",
            "structure": "structured",
            "mime_type": "application/vnd.apache.parquet",
            "table_format": "parquet",
            "location": "s3://bucket/ws-123/ds-abc-123.parquet",
            "title": "Query Features Result",
            "description": "500 features from ESRI",
            "size": 500,
            "dimensions": {
                "spatial": {
                    "extent": [-122.5, 37.5, -122.0, 38.0],
                }
            },
            "provenance": {"source": "roots-esri-query"},
        }

        mock_result = MagicMock()
        mock_result.content = [
            # Large raw payload without dataset label (the leak source)
            types.TextContent(
                type="text",
                text=large_raw_payload,
                annotations=types.Annotations(audience=["assistant"]),
            ),
            # Labeled WorkspaceObject
            types.TextContent(
                type="text",
                text=json.dumps(dataset_output),
                annotations=types.Annotations(
                    audience=["user"],
                    label="dataset",
                ),
            ),
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        result = await service.invoke_tool(
            qualified_name="roots-esri-query_QueryFeatures",
            arguments={"query": "buildings"},
            context=request_context,
        )

        assert result.persisted is True
        assert result.datastore_ref == "ds-abc-123"

        # Key assertion: content must NOT contain the raw payload
        total_chars = _total_content_chars(result)
        assert total_chars < 500, (
            f"Response content is {total_chars} chars — raw payload leaked through. "
            f"Content: {[c.get_text()[:100] for c in result.content]}"
        )

        # Content should mention the dataset ID and metadata
        content_text = result.content[0].get_text()
        assert "ds-abc-123" in content_text
        assert "500" in content_text  # record count

    @pytest.mark.asyncio
    async def test_labeled_dataset_summary_includes_extent(
        self,
        mock_server_registry: MockServerRegistry,
        mock_connector: MCPConnector,
        mock_datastore,
        roots_server: ServerRegistration,
        roots_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Labeled WorkspaceObject with extent: summary includes bounding box."""
        service = GatewayService(
            registry=mock_server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )
        await service.registry.put_server(roots_server)
        await service.registry.put_tools(roots_server.id, roots_tools)

        dataset_output = {
            "id": "ds-spatial-456",
            "workspace_id": "ws-123",
            "structure": "structured",
            "mime_type": "application/vnd.apache.parquet",
            "table_format": "parquet",
            "location": "s3://bucket/ws-123/ds-spatial-456.parquet",
            "title": "Spatial Features",
            "description": "Features with extent",
            "size": 42,
            "dimensions": {
                "spatial": {
                    "extent": [-122.4194, 37.7749, -122.3894, 37.8049],
                }
            },
            "provenance": {"source": "roots-esri-query"},
        }

        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(
                type="text",
                text=json.dumps(dataset_output),
                annotations=types.Annotations(
                    audience=["user"],
                    label="dataset",
                ),
            ),
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        result = await service.invoke_tool(
            qualified_name="roots-esri-query_QueryFeatures",
            arguments={"query": "parks"},
            context=request_context,
        )

        assert result.persisted is True
        content_text = result.content[0].get_text()
        assert "extent" in content_text
        assert "37.7749" in content_text


class TestNonPersistedResponsePassthrough:
    """Plain text / non-JSON content passes through without persistence."""

    @pytest.mark.asyncio
    async def test_plain_text_passes_through(
        self,
        mock_server_registry: MockServerRegistry,
        mock_connector: MCPConnector,
        mock_datastore,
        request_context: RequestContext,
    ):
        """Plain text content (not JSON) flows through unchanged."""
        server = ServerRegistration(
            id="test-server",
            name="Test",
            endpoint="http://test",
            transport=TransportType.STREAMABLE_HTTP,
        )
        tools = [
            ToolDefinition(
                name="GetStatus",
                server_id="test-server",
                description="Get status",
            ),
        ]

        service = GatewayService(
            registry=mock_server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )
        await service.registry.put_server(server)
        await service.registry.put_tools(server.id, tools)

        original_text = "System is healthy. Uptime: 99.9%"
        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(type="text", text=original_text),
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        result = await service.invoke_tool(
            qualified_name="test-server_GetStatus",
            arguments={},
            context=request_context,
        )

        assert result.persisted is False
        assert len(result.content) == 1
        assert result.content[0].get_text() == original_text

    @pytest.mark.asyncio
    async def test_no_datastore_passes_through(
        self,
        mock_server_registry: MockServerRegistry,
        mock_connector: MCPConnector,
        roots_server: ServerRegistration,
        roots_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """No datastore configured: all content passes through unchanged."""
        service = GatewayService(
            registry=mock_server_registry,
            connector=mock_connector,
            datastore=None,
        )
        await service.registry.put_server(roots_server)
        await service.registry.put_tools(roots_server.id, roots_tools)

        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(type="text", text="some result"),
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        result = await service.invoke_tool(
            qualified_name="roots-esri-query_QueryFeatures",
            arguments={"query": "test"},
            context=request_context,
        )

        assert result.persisted is False
        assert result.content[0].get_text() == "some result"


# The compact-summary builder (build_dataset_summary) and its token budget
# are covered directly in tests/domain/test_tool_io.py.
