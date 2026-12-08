"""Pins the write hints every built-in Xylem tool declares; see src/xylem/AGENTS.md."""

from unittest.mock import MagicMock

import pytest
from mcp import types

from fangorn.xylem.api.mcp.server import create_workspace_mcp_app
from fangorn.xylem.domain.models import CitationLimits

READ_ONLY = {
    "ListWorkspaceDatasets",
    "GetDatasetSchema",
    "SearchDatasets",
    "SearchTools",
    "ListRegisteredServers",
    "ResolveCitations",
}


@pytest.fixture
async def tools() -> dict[str, types.Tool]:
    app = create_workspace_mcp_app(
        datastore=MagicMock(),
        query_service=MagicMock(),
        metadata_store=MagicMock(),
        gateway_service=MagicMock(),
        warden_client=MagicMock(),
        citation_limits=CitationLimits(),
    )
    return {tool.name: tool for tool in await app.list_tools()}


class TestEveryToolDeclaresWhetherItWrites:
    @pytest.mark.asyncio
    async def test_no_tool_leaves_read_only_undeclared(self, tools) -> None:
        undeclared = sorted(
            name
            for name, tool in tools.items()
            if tool.annotations is None or tool.annotations.readOnlyHint is None
        )

        assert undeclared == []

    @pytest.mark.asyncio
    async def test_the_reads_are_exactly_the_read_only_tools(self, tools) -> None:
        reads = {name for name, tool in tools.items() if tool.annotations.readOnlyHint}

        assert reads == READ_ONLY

    @pytest.mark.asyncio
    async def test_no_tool_is_destructive(self, tools) -> None:
        assert not any(tool.annotations.destructiveHint for tool in tools.values())
