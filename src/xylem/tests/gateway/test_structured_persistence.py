"""Tests for gateway mime-type content persistence."""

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
    datastore.put_document = AsyncMock(
        return_value=MagicMock(size=1024, location="s3://bucket/doc.html")
    )
    datastore.create_pending = AsyncMock()
    datastore.update_status = AsyncMock()
    datastore.get_meta = AsyncMock(return_value=None)
    return datastore


@pytest.fixture
def server() -> ServerRegistration:
    return ServerRegistration(
        id="test-server",
        name="Test Server",
        endpoint="http://localhost:8001/mcp",
        transport=TransportType.STREAMABLE_HTTP,
    )


@pytest.fixture
def tools() -> list[ToolDefinition]:
    return [
        ToolDefinition(
            name="DoWork",
            server_id="test-server",
            description="Does work",
            capabilities=["query"],
        ),
    ]


class TestMimeTypePersistence:
    """Content with annotations.mime_type is persisted as a DOCUMENT via S3ObjectHandler."""

    @pytest.mark.asyncio
    async def test_mime_typed_text_persisted_as_document(
        self,
        mock_server_registry: MockServerRegistry,
        mock_connector: MCPConnector,
        mock_datastore,
        server: ServerRegistration,
        tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Text content with mime_type annotation is stored via put_document."""
        service = GatewayService(
            registry=mock_server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )
        await service.registry.put_server(server)
        await service.registry.put_tools(server.id, tools)

        html_content = "<html><body><h1>Report</h1></body></html>"
        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(
                type="text",
                text=html_content,
                annotations=types.Annotations(
                    audience=["user"],
                    mime_type="text/html",
                ),
            ),
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        result = await service.invoke_tool(
            qualified_name="test-server_DoWork",
            arguments={},
            context=request_context,
        )

        assert result.persisted is True
        mock_datastore.put_document.assert_called_once()
        call_kwargs = mock_datastore.put_document.call_args.kwargs
        assert call_kwargs["content"] == html_content
        assert call_kwargs["mime_type"] == "text/html"
        assert call_kwargs["workspace_id"] == "ws-123"
        assert call_kwargs["source"] == "test-server"

    @pytest.mark.asyncio
    async def test_mime_typed_content_artifact_includes_mime_type(
        self,
        mock_server_registry: MockServerRegistry,
        mock_connector: MCPConnector,
        mock_datastore,
        server: ServerRegistration,
        tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Artifact metadata includes mime_type for downstream consumers."""
        service = GatewayService(
            registry=mock_server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )
        await service.registry.put_server(server)
        await service.registry.put_tools(server.id, tools)

        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(
                type="text",
                text="image data here",
                annotations=types.Annotations(
                    audience=["user"],
                    mime_type="image/png",
                ),
            ),
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        result = await service.invoke_tool(
            qualified_name="test-server_DoWork",
            arguments={},
            context=request_context,
        )

        assert result.artifact is not None
        assert result.artifact["mime_type"] == "image/png"
        assert result.artifact["source"] == "test-server"


class TestNoHeuristicFallback:
    """Unlabeled content without mime_type passes through — no heuristic persistence."""

    @pytest.mark.asyncio
    async def test_unlabeled_geojson_passes_through(
        self,
        mock_server_registry: MockServerRegistry,
        mock_connector: MCPConnector,
        mock_datastore,
        server: ServerRegistration,
        tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """GeoJSON FeatureCollection without label or mime_type is NOT persisted."""
        service = GatewayService(
            registry=mock_server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )
        await service.registry.put_server(server)
        await service.registry.put_tools(server.id, tools)

        geojson = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [-122.4, 37.8]},
                    "properties": {"name": "test"},
                }
            ],
        }

        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(type="text", text=json.dumps(geojson)),
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        result = await service.invoke_tool(
            qualified_name="test-server_DoWork",
            arguments={},
            context=request_context,
        )

        assert result.persisted is False
        mock_datastore.put.assert_not_called()
        mock_datastore.put_document.assert_not_called()

    @pytest.mark.asyncio
    async def test_unlabeled_large_array_passes_through(
        self,
        mock_server_registry: MockServerRegistry,
        mock_connector: MCPConnector,
        mock_datastore,
        server: ServerRegistration,
        tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Large JSON array without label or mime_type is NOT persisted."""
        service = GatewayService(
            registry=mock_server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )
        await service.registry.put_server(server)
        await service.registry.put_tools(server.id, tools)

        large_array = [{"id": i, "value": f"data-{i}"} for i in range(50)]

        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(type="text", text=json.dumps(large_array)),
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        result = await service.invoke_tool(
            qualified_name="test-server_DoWork",
            arguments={},
            context=request_context,
        )

        assert result.persisted is False
        mock_datastore.put.assert_not_called()

    @pytest.mark.asyncio
    async def test_unlabeled_json_dict_passes_through(
        self,
        mock_server_registry: MockServerRegistry,
        mock_connector: MCPConnector,
        mock_datastore,
        server: ServerRegistration,
        tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """JSON dict without label or mime_type is NOT persisted."""
        service = GatewayService(
            registry=mock_server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )
        await service.registry.put_server(server)
        await service.registry.put_tools(server.id, tools)

        data = {"total": 42, "avg_distance": 1234.5}
        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(type="text", text=json.dumps(data)),
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        result = await service.invoke_tool(
            qualified_name="test-server_DoWork",
            arguments={},
            context=request_context,
        )

        assert result.persisted is False
        mock_datastore.put.assert_not_called()

    @pytest.mark.asyncio
    async def test_plain_text_passes_through(
        self,
        mock_server_registry: MockServerRegistry,
        mock_connector: MCPConnector,
        mock_datastore,
        server: ServerRegistration,
        tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """Plain text passes through unchanged."""
        service = GatewayService(
            registry=mock_server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )
        await service.registry.put_server(server)
        await service.registry.put_tools(server.id, tools)

        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(type="text", text="System healthy. Uptime: 99.9%"),
        ]
        mock_result.isError = False
        mock_connector.invoke_tool.return_value = mock_result

        result = await service.invoke_tool(
            qualified_name="test-server_DoWork",
            arguments={},
            context=request_context,
        )

        assert result.persisted is False
        assert result.content[0].get_text() == "System healthy. Uptime: 99.9%"
