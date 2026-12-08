"""Invocation self-heals against a stale tool catalogue.

The registry is a snapshot taken at server registration time. When a roots
server hot-reloads with NEW tools, the cached catalogue goes stale and a valid
call would 404 — driving the caller into retry thrash. These tests pin the fix:
on a registry miss, ``_resolve_tool_for_invocation`` re-introspects the one
server once and retries before raising ToolNotFoundError.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.heartwood.models import ServerRegistration, ToolDefinition, TransportType
from fangorn.heartwood.utils.context import RequestContext
from fangorn.xylem.domain.exceptions import ToolNotFoundError
from fangorn.xylem.domain.services.invocation import InvocationService


def _context() -> RequestContext:
    return RequestContext(
        principal_id="user-1",
        workspace_id="ws-1",
        auth_token="tok",
        execution_id="exec-1",
    )


def _registration() -> ServerRegistration:
    return ServerRegistration(
        id="roots-geospatial-spatial-analytics",
        name="Spatial",
        endpoint="http://localhost:8000/mcp",
        transport=TransportType.STREAMABLE_HTTP,
    )


def _tool(name: str) -> ToolDefinition:
    return ToolDefinition(
        name=name, server_id="roots-geospatial-spatial-analytics", description="d"
    )


def _service(registry_service) -> InvocationService:
    return InvocationService(
        registry_service=registry_service,
        connector=MagicMock(),
        catalogue=None,
    )


@pytest.mark.asyncio
async def test_missing_tool_triggers_reintrospect_then_resolves():
    """A tool absent from the cached catalogue is found after one re-introspect."""
    registry = MagicMock()
    registry.get_server = AsyncMock(return_value=_registration())
    # Stale snapshot: the new trajectory tool is missing.
    registry.list_tools = AsyncMock(return_value=[_tool("FindHotspots")])

    registry_service = MagicMock()
    registry_service.registry = registry
    # Re-introspection surfaces the full, fresh tool set.
    registry_service.refresh_server = AsyncMock(
        return_value=[_tool("FindHotspots"), _tool("DetectRouteDeviations")]
    )

    service = _service(registry_service)
    reg, tool, server_id, tool_name = await service._resolve_tool_for_invocation(
        "roots-geospatial-spatial-analytics_DetectRouteDeviations", _context()
    )

    registry_service.refresh_server.assert_awaited_once()
    registry.list_tools.assert_awaited_once_with(
        server_id="roots-geospatial-spatial-analytics"
    )
    assert tool.name == "DetectRouteDeviations"
    assert server_id == "roots-geospatial-spatial-analytics"
    assert tool_name == "DetectRouteDeviations"


@pytest.mark.asyncio
async def test_reintrospect_that_still_lacks_tool_raises_not_found():
    """If re-introspection still doesn't surface the tool, we 404 (genuine miss)."""
    registry = MagicMock()
    registry.get_server = AsyncMock(return_value=_registration())
    registry.list_tools = AsyncMock(return_value=[_tool("FindHotspots")])

    registry_service = MagicMock()
    registry_service.registry = registry
    registry_service.refresh_server = AsyncMock(return_value=[_tool("FindHotspots")])

    service = _service(registry_service)
    with pytest.raises(ToolNotFoundError):
        await service._resolve_tool_for_invocation(
            "roots-geospatial-spatial-analytics_NoSuchTool", _context()
        )
    registry_service.refresh_server.assert_awaited_once()


@pytest.mark.asyncio
async def test_present_tool_skips_reintrospect():
    """A cache hit must NOT pay for a re-introspection round-trip."""
    registry = MagicMock()
    registry.get_server = AsyncMock(return_value=_registration())
    registry.list_tools = AsyncMock(return_value=[_tool("FindHotspots")])

    registry_service = MagicMock()
    registry_service.registry = registry
    registry_service.refresh_server = AsyncMock()

    service = _service(registry_service)
    _reg, tool, _sid, _tn = await service._resolve_tool_for_invocation(
        "roots-geospatial-spatial-analytics_FindHotspots", _context()
    )

    assert tool.name == "FindHotspots"
    registry_service.refresh_server.assert_not_awaited()


@pytest.mark.asyncio
async def test_reintrospect_failure_raises_not_found():
    """A failing re-introspection degrades to ToolNotFoundError, not a raw crash."""
    registry = MagicMock()
    registry.get_server = AsyncMock(return_value=_registration())
    registry.list_tools = AsyncMock(return_value=[_tool("FindHotspots")])

    registry_service = MagicMock()
    registry_service.registry = registry
    registry_service.refresh_server = AsyncMock(side_effect=RuntimeError("unreachable"))

    service = _service(registry_service)
    with pytest.raises(ToolNotFoundError):
        await service._resolve_tool_for_invocation(
            "roots-geospatial-spatial-analytics_DetectRouteDeviations", _context()
        )
