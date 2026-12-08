"""Tests for introspection tool name filtering in RegistryService.

Regression test for #387: xylem-workspace registration failed because
passthrough tools have qualified names exceeding 64 chars (the VARCHAR(64)
DB constraint). The registry must silently drop invalid names so the
registration of the server and its valid tools succeeds.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from fangorn.heartwood import RequestContext
from fangorn.heartwood.models import (
    HealthStatus,
    ServerRegistration,
    ToolDefinition,
    TransportType,
)

from .conftest import MockServerRegistry


def _make_context() -> RequestContext:
    return RequestContext(
        workspace_id="ws-1",
        principal_id="user-1",
        auth_token="test-token",
    )


def _make_registration(server_id: str = "xylem-workspace") -> ServerRegistration:
    return ServerRegistration(
        id=server_id,
        name="Xylem Workspace",
        endpoint="http://fangorn-xylem:8000/mcp",
        transport=TransportType.STREAMABLE_HTTP,
    )


def _make_tools(
    names: list[str], server_id: str = "xylem-workspace"
) -> list[ToolDefinition]:
    return [
        ToolDefinition(name=n, server_id=server_id, description="test", input_schema={})
        for n in names
    ]


def _make_connector(tools: list[ToolDefinition]) -> AsyncMock:
    """A connector stub whose ``list_tools`` returns ``tools``."""
    connector = AsyncMock()
    connector.list_tools = AsyncMock(return_value=tools)
    return connector


class TestIntrospectionToolNameFilter:
    @pytest.mark.asyncio
    async def test_valid_tools_are_registered(self):
        """Tools with names ≤64 chars and valid chars are stored normally."""
        from fangorn.xylem.domain.services.registry import RegistryService

        registry = MockServerRegistry()
        connector = _make_connector(
            _make_tools(["ListWorkspaceDatasets", "GetDatasetSchema"])
        )
        service = RegistryService(registry=registry, connector=connector)

        await service.register_server(
            _make_registration(), _make_context(), introspect=True
        )

        stored = await registry.list_tools("xylem-workspace")
        assert len(stored) == 2
        assert {t.name for t in stored} == {"ListWorkspaceDatasets", "GetDatasetSchema"}

    @pytest.mark.asyncio
    async def test_overlong_tool_names_are_silently_dropped(self):
        """Tools whose names exceed 64 chars are dropped; valid tools still registered."""
        from fangorn.xylem.domain.services.registry import RegistryService

        long_name = (
            "xylem-workspace_esri-server-1_EsriCommunityMapsRoadClosuresContributors"
        )
        assert len(long_name) > 64

        registry = MockServerRegistry()
        connector = _make_connector(
            _make_tools([
                "ListWorkspaceDatasets",  # valid
                long_name,  # too long — must be dropped
                "GetDatasetSchema",  # valid
            ])
        )
        service = RegistryService(registry=registry, connector=connector)

        await service.register_server(
            _make_registration(), _make_context(), introspect=True
        )

        stored = await registry.list_tools("xylem-workspace")
        stored_names = {t.name for t in stored}
        assert long_name not in stored_names, "Overlong tool name must be filtered out"
        assert "ListWorkspaceDatasets" in stored_names
        assert "GetDatasetSchema" in stored_names

    @pytest.mark.asyncio
    async def test_server_registered_even_if_all_tools_invalid(self):
        """Server registration must succeed even if every introspected tool is invalid."""
        from fangorn.xylem.domain.services.registry import RegistryService

        registry = MockServerRegistry()
        connector = _make_connector(_make_tools(["x" * 65, "y" * 70]))  # all invalid
        service = RegistryService(registry=registry, connector=connector)

        # Must not raise
        await service.register_server(
            _make_registration(), _make_context(), introspect=True
        )

        server = await registry.get_server("xylem-workspace")
        assert server is not None
        assert server.health_status == HealthStatus.HEALTHY

        stored = await registry.list_tools("xylem-workspace")
        assert stored == []

    @pytest.mark.asyncio
    async def test_invalid_characters_also_filtered(self):
        """Tool names with characters outside A-Za-z0-9_.- are dropped."""
        from fangorn.xylem.domain.services.registry import RegistryService

        registry = MockServerRegistry()
        connector = _make_connector(
            _make_tools([
                "valid_tool",
                "bad tool name",  # space is invalid
                "also/bad",  # slash is invalid
            ])
        )
        service = RegistryService(registry=registry, connector=connector)

        await service.register_server(
            _make_registration(), _make_context(), introspect=True
        )

        stored_names = {t.name for t in await registry.list_tools("xylem-workspace")}
        assert "valid_tool" in stored_names
        assert "bad tool name" not in stored_names
        assert "also/bad" not in stored_names
