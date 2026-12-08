"""Tests for GatewayService.invoke_tool_stream() streaming generator."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from mcp import types as mcp_types

from fangorn.heartwood.models import (
    ToolInvocationResult,
    ToolProgressEvent,
)
from fangorn.heartwood.models.gateway import (
    HealthStatus,
    ServerRegistration,
    TransportType,
)
from fangorn.heartwood.models.tool import ToolDefinition
from fangorn.heartwood.utils.context import RequestContext
from fangorn.xylem.domain.exceptions import InvocationError, ServerUnreachableError
from fangorn.xylem.domain.services.gateway import GatewayService


def _make_registration(server_id: str = "test-server") -> ServerRegistration:
    return ServerRegistration(
        id=server_id,
        name="Test Server",
        endpoint="http://localhost:9000/mcp",
        transport=TransportType.STREAMABLE_HTTP,
        health_status=HealthStatus.HEALTHY,
        registered_at=datetime.now(timezone.utc),
    )


def _make_tool(name: str = "test_tool") -> ToolDefinition:
    return ToolDefinition(
        name=name,
        server_id="test-server",
        description="A test tool",
        input_schema={"type": "object", "properties": {}},
    )


def _make_context() -> RequestContext:
    return RequestContext(
        principal_id="user-1",
        workspace_id="ws-1",
        auth_token="fake-token",
        execution_id="exec-1",
    )


def _make_call_tool_result(text: str = "result", is_error: bool = False):
    """Create an MCP CallToolResult matching what connector.invoke_tool returns."""
    return mcp_types.CallToolResult(
        content=[mcp_types.TextContent(type="text", text=text)],
        isError=is_error,
    )


@pytest.fixture
def mock_registry():
    registry = AsyncMock()
    registry.get_server = AsyncMock(return_value=_make_registration())
    registry.list_tools = AsyncMock(return_value=[_make_tool()])
    registry.put_server = AsyncMock()
    return registry


@pytest.fixture
def mock_connector():
    connector = AsyncMock()
    connector.list_tools = AsyncMock(return_value=[])
    return connector


@pytest.fixture
def mock_datastore():
    return AsyncMock()


@pytest.fixture
def gateway(mock_registry, mock_connector, mock_datastore):
    return GatewayService(
        registry=mock_registry,
        connector=mock_connector,
        datastore=mock_datastore,
    )


class TestInvokeToolStream:
    @pytest.mark.asyncio
    async def test_yields_progress_then_result(self, gateway, mock_connector):
        """Progress events are yielded before the final result."""

        async def fake_invoke(
            registration,
            tool_name,
            arguments,
            context,
            tool_call_meta=None,
            progress_callback=None,
        ):
            if progress_callback:
                await progress_callback(50, 100, "Halfway there")
                await progress_callback(100, 100, "Done")
            return _make_call_tool_result("result data")

        mock_connector.invoke_tool = AsyncMock(side_effect=fake_invoke)

        ctx = _make_context()
        events = []
        async for event in gateway.invoke_tool_stream(
            qualified_name="test-server_test_tool",
            arguments={"query": "test"},
            context=ctx,
        ):
            events.append(event)

        progress_events = [e for e in events if isinstance(e, ToolProgressEvent)]
        results = [e for e in events if isinstance(e, ToolInvocationResult)]
        assert len(progress_events) == 2
        assert len(results) == 1
        assert progress_events[0].progress == 0.5
        assert progress_events[0].message == "Halfway there"
        assert progress_events[1].progress == 1.0
        assert not results[0].is_error

    @pytest.mark.asyncio
    async def test_no_progress_yields_only_result(self, gateway, mock_connector):
        """When no progress callback is called, only the result is yielded."""
        mock_connector.invoke_tool = AsyncMock(
            return_value=_make_call_tool_result("data")
        )

        ctx = _make_context()
        events = []
        async for event in gateway.invoke_tool_stream(
            qualified_name="test-server_test_tool",
            arguments={},
            context=ctx,
        ):
            events.append(event)

        assert len(events) == 1
        assert isinstance(events[0], ToolInvocationResult)

    @pytest.mark.asyncio
    async def test_connector_error_raises_invocation_error(
        self, gateway, mock_connector
    ):
        """A non-unreachable connector error is wrapped, as in invoke_tool."""
        mock_connector.invoke_tool = AsyncMock(side_effect=RuntimeError("boom"))

        with pytest.raises(InvocationError) as exc_info:
            async for _ in gateway.invoke_tool_stream(
                qualified_name="test-server_test_tool",
                arguments={},
                context=_make_context(),
            ):
                pass

        assert exc_info.value.server_id == "test-server"
        assert exc_info.value.tool_name == "test_tool"
        assert isinstance(exc_info.value.__cause__, RuntimeError)

    @pytest.mark.asyncio
    async def test_unreachable_error_is_not_wrapped(self, gateway, mock_connector):
        mock_connector.invoke_tool = AsyncMock(
            side_effect=ServerUnreachableError("test-server", "refused")
        )

        with pytest.raises(ServerUnreachableError):
            async for _ in gateway.invoke_tool_stream(
                qualified_name="test-server_test_tool",
                arguments={},
                context=_make_context(),
            ):
                pass
