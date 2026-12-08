"""Unit tests for DiscoveryService.enumerate_tools caching.

enumerate_tools is the default discovery path (``data.sources`` /
``capabilities`` introspection) and is called repeatedly per session with
identical structural filters — each call otherwise a tool+server JOIN. These
tests pin the cache's three load-bearing properties:

- a repeat call within the TTL is served from cache (no second registry hit),
- the cache key is scoped by ``(tool_group, server_id, workspace_id)`` so a
  different workspace can never be served another workspace's cached result
  (isolation), and
- ``invalidate_cache`` (wired to the registry's tools-changed signal) forces
  the next call back to the registry, so a newly-registered source is visible
  immediately rather than after the TTL.

The no-``LIMIT`` contract is unchanged: the cache stores the full result set.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from fangorn.heartwood.models import (
    ServerRegistration,
    ServerToolGroup,
    ToolDefinition,
    ToolSearchResult,
    TransportType,
)
from fangorn.xylem.domain.services.discovery import DiscoveryService


def _result(server_id: str, tool_name: str, tool_group: ServerToolGroup | None):
    server = ServerRegistration(
        id=server_id,
        name=server_id,
        endpoint=f"http://{server_id}:8000/mcp",
        transport=TransportType.STREAMABLE_HTTP,
        tool_group=tool_group,
    )
    tool = ToolDefinition(name=tool_name, server_id=server_id, description="d")
    return ToolSearchResult(tool=tool, server=server, relevance_score=1.0)


def _registry(return_value: list[ToolSearchResult]) -> AsyncMock:
    reg = AsyncMock()
    reg.enumerate_tools = AsyncMock(return_value=return_value)
    return reg


class TestEnumerateToolsCache:
    @pytest.mark.asyncio
    async def test_second_call_within_ttl_is_served_from_cache(self):
        """A repeat call with the same scope hits the cache — the registry is
        queried exactly once."""
        rows = [_result("esri-1", "GetFeatures", ServerToolGroup.DATA_LAYERS)]
        reg = _registry(rows)
        svc = DiscoveryService(reg)

        first = await svc.enumerate_tools(
            tool_group=ServerToolGroup.DATA_LAYERS.value, workspace_id="ws-1"
        )
        second = await svc.enumerate_tools(
            tool_group=ServerToolGroup.DATA_LAYERS.value, workspace_id="ws-1"
        )

        assert first == rows
        assert second == rows
        reg.enumerate_tools.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_expired_entry_requeries(self, monkeypatch):
        """Once the TTL lapses, the next call goes back to the registry."""
        rows = [_result("esri-1", "GetFeatures", ServerToolGroup.DATA_LAYERS)]
        reg = _registry(rows)
        svc = DiscoveryService(reg)

        clock = {"t": 1000.0}
        monkeypatch.setattr(
            "fangorn.xylem.domain.services.discovery.time.monotonic", lambda: clock["t"]
        )

        await svc.enumerate_tools(tool_group=ServerToolGroup.DATA_LAYERS.value)
        # Jump past the TTL.
        clock["t"] += 31.0
        await svc.enumerate_tools(tool_group=ServerToolGroup.DATA_LAYERS.value)

        assert reg.enumerate_tools.await_count == 2

    @pytest.mark.asyncio
    async def test_cache_key_isolates_workspaces(self):
        """A different workspace must NOT be served another workspace's cached
        entry — the workspace_id is part of the key, so it re-queries."""
        reg = _registry([])
        reg.enumerate_tools = AsyncMock(
            side_effect=[
                [_result("esri-1", "GetFeatures", ServerToolGroup.DATA_LAYERS)],
                [_result("esri-2", "GetMap", ServerToolGroup.DATA_LAYERS)],
            ]
        )
        svc = DiscoveryService(reg)

        ws1 = await svc.enumerate_tools(
            tool_group=ServerToolGroup.DATA_LAYERS.value, workspace_id="ws-1"
        )
        ws2 = await svc.enumerate_tools(
            tool_group=ServerToolGroup.DATA_LAYERS.value, workspace_id="ws-2"
        )

        assert reg.enumerate_tools.await_count == 2
        assert ws1[0].tool.name == "GetFeatures"
        assert ws2[0].tool.name == "GetMap"

    @pytest.mark.asyncio
    async def test_distinct_tool_groups_do_not_share_entry(self):
        """data-layers and capabilities are different keys — no cross-serving."""
        reg = _registry([])
        reg.enumerate_tools = AsyncMock(
            side_effect=[
                [_result("esri-1", "GetFeatures", ServerToolGroup.DATA_LAYERS)],
                [_result("cap-1", "PredictModel", ServerToolGroup.CAPABILITIES)],
            ]
        )
        svc = DiscoveryService(reg)

        await svc.enumerate_tools(tool_group=ServerToolGroup.DATA_LAYERS.value)
        await svc.enumerate_tools(tool_group=ServerToolGroup.CAPABILITIES.value)

        assert reg.enumerate_tools.await_count == 2

    @pytest.mark.asyncio
    async def test_invalidate_forces_requery(self):
        """invalidate_cache (the tools-changed hook) drops the entry so the next
        call reflects a just-registered server."""
        rows = [_result("esri-1", "GetFeatures", ServerToolGroup.DATA_LAYERS)]
        reg = _registry(rows)
        svc = DiscoveryService(reg)

        await svc.enumerate_tools(tool_group=ServerToolGroup.DATA_LAYERS.value)
        svc.invalidate_cache()
        await svc.enumerate_tools(tool_group=ServerToolGroup.DATA_LAYERS.value)

        assert reg.enumerate_tools.await_count == 2
