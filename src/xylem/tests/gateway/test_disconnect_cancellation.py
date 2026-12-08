"""Tests for client disconnect cancellation in gateway routes and service."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mcp import types

from fangorn.heartwood.models import (
    HealthStatus,
    ServerRegistration,
    ToolDefinition,
    TransportType,
)
from fangorn.heartwood.utils.context import RequestContext
from fangorn.xylem.api.rest.routes.gateway import (
    ClientDisconnectedError,
    _run_with_disconnect_guard,
)
from fangorn.xylem.domain.services.gateway import GatewayService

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
def sample_server() -> ServerRegistration:
    """Create a sample server registration."""
    return ServerRegistration(
        id="test-server",
        name="Test Server",
        endpoint="http://localhost:8000/mcp",
        transport=TransportType.STREAMABLE_HTTP,
        health_status=HealthStatus.HEALTHY,
    )


@pytest.fixture
def sample_tools() -> list[ToolDefinition]:
    """Create sample tool definitions."""
    return [
        ToolDefinition(
            name="ExtractCorridors",
            server_id="test-server",
            description="Extract corridors from data",
        ),
    ]


class TestDisconnectGuard:
    """Tests for _run_with_disconnect_guard helper."""

    @pytest.mark.asyncio
    async def test_completes_normally_when_client_connected(self):
        """Guard returns result when client stays connected."""
        mock_request = AsyncMock()
        mock_request.is_disconnected = AsyncMock(return_value=False)

        async def work():
            return "done"

        result = await _run_with_disconnect_guard(
            mock_request,
            work(),
            server_id="s1",
            tool_name="t1",
            workspace_id="ws-1",
        )
        assert result == "done"

    @pytest.mark.asyncio
    async def test_cancels_task_on_client_disconnect(self):
        """Guard cancels the in-flight task when client disconnects."""
        mock_request = AsyncMock()
        # Client disconnects immediately
        mock_request.is_disconnected = AsyncMock(return_value=True)

        task_started = asyncio.Event()

        async def slow_work():
            task_started.set()
            await asyncio.sleep(60)  # Simulate long MCP call
            return "should not reach"

        with patch(
            "fangorn.xylem.api.rest.routes.invoke._DISCONNECT_GRACE_PERIOD", 0.1
        ):
            with pytest.raises(ClientDisconnectedError):
                await _run_with_disconnect_guard(
                    mock_request,
                    slow_work(),
                    server_id="test-server",
                    tool_name="ExtractCorridors",
                    workspace_id="ws-123",
                )

    @pytest.mark.asyncio
    async def test_propagates_exception_from_coroutine(self):
        """Guard propagates exceptions from the wrapped coroutine."""
        mock_request = AsyncMock()
        mock_request.is_disconnected = AsyncMock(return_value=False)

        async def failing_work():
            raise ValueError("tool failed")

        with pytest.raises(ValueError, match="tool failed"):
            await _run_with_disconnect_guard(
                mock_request,
                failing_work(),
                server_id="s1",
                tool_name="t1",
                workspace_id="ws-1",
            )

    @pytest.mark.asyncio
    async def test_fast_completion_beats_disconnect(self):
        """If work finishes before grace period, result is returned."""
        call_count = 0
        mock_request = AsyncMock()

        async def delayed_disconnect():
            nonlocal call_count
            call_count += 1
            # First poll: connected. Second poll: disconnected.
            return call_count > 1

        mock_request.is_disconnected = delayed_disconnect

        async def fast_work():
            return "fast result"

        result = await _run_with_disconnect_guard(
            mock_request,
            fast_work(),
            server_id="s1",
            tool_name="t1",
            workspace_id="ws-1",
        )
        assert result == "fast result"


class TestInvokeToolCancellationSafety:
    """Tests that invoke_tool skips persistence when cancelled."""

    @pytest.mark.asyncio
    async def test_cancelled_invocation_skips_persistence(
        self,
        mock_server_registry: MockServerRegistry,
        sample_server: ServerRegistration,
        sample_tools: list[ToolDefinition],
        request_context: RequestContext,
    ):
        """When the task is cancelled mid-invocation, persistence is skipped."""
        mock_connector = MagicMock()
        mock_datastore = AsyncMock()
        mock_datastore.register_output = AsyncMock()
        mock_datastore.get_meta = AsyncMock(return_value=None)

        # Connector returns a labeled WorkspaceObject that would normally persist
        dataset_output = {
            "id": "orphan-dataset",
            "workspace_id": "ws-123",
            "structure": "structured",
            "mime_type": "application/vnd.apache.parquet",
            "location": "s3://bucket/orphan.parquet",
            "title": "Orphan Dataset",
            "size": 100,
            "provenance": {"source": "test-server"},
        }
        mock_result = MagicMock()
        mock_result.content = [
            types.TextContent(
                type="text",
                text=str(dataset_output).replace("'", '"'),
                annotations=types.Annotations(label="dataset"),
            ),
        ]
        mock_result.isError = False

        cancel_event = asyncio.Event()

        async def slow_invoke(*args, **kwargs):
            cancel_event.set()
            await asyncio.sleep(60)
            return mock_result

        mock_connector.invoke_tool = slow_invoke
        mock_connector.list_tools = AsyncMock(return_value=sample_tools)
        mock_connector.health_check = AsyncMock(return_value=HealthStatus.HEALTHY)

        service = GatewayService(
            registry=mock_server_registry,
            connector=mock_connector,
            datastore=mock_datastore,
        )

        await mock_server_registry.put_server(sample_server)
        await mock_server_registry.put_tools("test-server", sample_tools)

        task = asyncio.create_task(
            service.invoke_tool(
                qualified_name="test-server_ExtractCorridors",
                arguments={},
                context=request_context,
            )
        )

        # Wait for invoke to start, then cancel
        await cancel_event.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        # Persistence should NOT have been called
        mock_datastore.register_output.assert_not_called()
