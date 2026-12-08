"""Concurrent refreshes of one server must not resurrect a dropped tool.

``put_tools`` replaces a server's projection with a snapshot read earlier. A
refresh that read the server before a ``DeleteCapability`` and committed after
the delete's own refresh put the deleted tool back.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.heartwood.models import ServerRegistration, ToolDefinition, TransportType
from fangorn.heartwood.utils.context import RequestContext
from fangorn.xylem.domain.services.registry import RegistryService

_SERVER_ID = "roots-mlops-capabilities"


def _context() -> RequestContext:
    return RequestContext(
        principal_id="user-1",
        workspace_id="ws-1",
        auth_token="tok",
        execution_id="exec-1",
    )


def _tool(name: str) -> ToolDefinition:
    return ToolDefinition(name=name, server_id=_SERVER_ID, description="d")


class _Server:
    """A server whose tools/list answer is a snapshot taken at call time."""

    def __init__(self) -> None:
        self.live: list[ToolDefinition] = [_tool("cap_a")]
        self.stored: list[ToolDefinition] = []
        self.first_read = asyncio.Event()
        self.release_first = asyncio.Event()
        self.reads = 0
        self.claims = 0
        self.committed = 0

    async def list_tools(self, registration, context):
        self.reads += 1
        snapshot = list(self.live)
        if self.reads == 1:
            self.first_read.set()
            await self.release_first.wait()
        return snapshot

    async def claim_tools_snapshot(self, server_id):
        self.claims += 1
        return self.claims

    async def put_tools(self, server_id, tools, *, snapshot=None) -> bool:
        if snapshot is not None and snapshot < self.committed:
            return False
        self.committed = snapshot or self.committed
        self.stored = list(tools)
        return True


def _service(server: _Server) -> RegistryService:
    registration = ServerRegistration(
        id=_SERVER_ID,
        name="Capabilities",
        endpoint="http://localhost:8000/mcp",
        transport=TransportType.STREAMABLE_HTTP,
    )
    registry = MagicMock()
    registry.get_server = AsyncMock(return_value=registration)
    registry.put_server = AsyncMock()
    registry.claim_tools_snapshot = AsyncMock(side_effect=server.claim_tools_snapshot)
    registry.put_tools = AsyncMock(side_effect=server.put_tools)
    registry.list_tools = AsyncMock(side_effect=lambda **_: list(server.stored))
    connector = MagicMock()
    connector.list_tools = AsyncMock(side_effect=server.list_tools)
    return RegistryService(registry=registry, connector=connector)


class TestRefreshOrdering:
    @pytest.mark.asyncio
    async def test_stale_refresh_cannot_overwrite_a_later_delete_publish(self):
        server = _Server()
        service = _service(server)

        # Refresh A reads the server while the capability still exists.
        stale = asyncio.create_task(service.refresh_server(_SERVER_ID, _context()))
        await server.first_read.wait()

        # The capability is deleted and the delete's own refresh (B) starts.
        server.live = []
        await service.refresh_server(_SERVER_ID, _context())
        assert server.stored == []

        # The stale read commits last.
        server.release_first.set()
        await stale

        assert server.stored == []
