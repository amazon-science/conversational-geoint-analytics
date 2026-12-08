"""Integration tests for ESRI/ArcGIS MCP servers.

Tests ESRI MCP server functionality including session initialization,
tool discovery, and feature queries against real ArcGIS REST endpoints.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/roots/esri/ -v
"""

import re
from pathlib import Path

import pytest
from conftest import MCP_TIMEOUT_EXTERNAL, DatasetTracker, create_mcp_session
from fixtures.mcp import assert_tool_success

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

_SCRIPT_SKILL = (
    Path(__file__).resolve().parents[6]
    / "src/entmoot/fangorn/entmoot/skills/script-authoring/SKILL.md"
)


def _taught_seismic_filters() -> list[str]:
    """Each where= the script skill teaches for usgs_seismic_data, $params filled."""
    taught = re.findall(
        r'usgs_seismic_data\(where=f?"([^"]+)"', _SCRIPT_SKILL.read_text()
    )
    filled = [re.sub(r"\{\$params\.\w+\}|\{floor\}", "24", where) for where in taught]
    assert filled, f"no usgs_seismic_data where= example in {_SCRIPT_SKILL}"
    return filled


class TestEsriMcpSession:
    """Tests for ESRI MCP session initialization."""

    async def test_server_1_session_initializes(
        self,
        require_roots_geospatial_esri_1: None,
        esri_server_1_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """ESRI Server 1 MCP session initializes successfully."""
        mcp_url = f"{esri_server_1_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_EXTERNAL
        ) as session:
            assert session is not None


class TestEsriToolDiscovery:
    """Tests for ESRI tool discovery via MCP."""

    async def test_server_lists_tools_with_descriptions(
        self,
        require_roots_geospatial_esri_1: None,
        esri_server_1_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """ESRI server lists tools with meaningful descriptions."""
        mcp_url = f"{esri_server_1_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_EXTERNAL
        ) as session:
            tools_result = await session.list_tools()

            tool_names = [t.name for t in tools_result.tools]
            assert len(tool_names) > 0, "Expected at least one tool"

            # Check first few tools have descriptions
            for tool in tools_result.tools[:5]:
                assert tool.description, f"Tool {tool.name} missing description"
                assert len(tool.description) > 10, (
                    f"Tool {tool.name} has trivial description"
                )


class TestEsriToolInvocation:
    """Tests for ESRI tool invocation."""

    @pytest.mark.flaky(reruns=2, reruns_delay=5)
    async def test_spatial_query_returns_results(
        self,
        require_roots_geospatial_esri_1: None,
        esri_server_1_url: str,
        workspace_id: str,
        auth_token: str,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """A real ESRI feature query executes and returns content (no error).

        Targets ASAMeventsV1 (a stable layer on roots-geospatial-esri-1) with the
        arguments it actually requires ({layer, location}). The previous
        version picked tools[0] with guessed args and accepted success OR
        error — so it passed even when the tool failed. Now a tool error is
        a real failure.
        """
        mcp_url = f"{esri_server_1_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }

        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_EXTERNAL
        ) as session:
            tools_result = await session.list_tools()
            tool_names = {t.name for t in tools_result.tools}
            assert "ASAMeventsV1" in tool_names, (
                f"roots-geospatial-esri-1 should expose ASAMeventsV1; got {sorted(tool_names)}"
            )

            result = await session.call_tool(
                name="ASAMeventsV1",
                arguments={
                    "layer": 0,
                    "location": (
                        "POLYGON((-180 -60, -180 60, 180 60, 180 -60, -180 -60))"
                    ),
                },
            )
            tracked_datasets.track_output(workspace_id, result)

            assert result is not None and result.content is not None
            assert not result.isError, (
                "ESRI spatial query should succeed, got error: "
                f"{getattr(result.content[0], 'text', '')[:300]}"
            )
            text = getattr(result.content[0], "text", "") if result.content else ""
            assert text, "Successful query should return non-empty content"

    @pytest.mark.flaky(reruns=2, reruns_delay=5)
    async def test_a_bare_fetch_uses_the_services_first_queryable_layer(
        self,
        require_roots_geospatial_esri_1: None,
        esri_server_1_url: str,
        isolated_workspace_id: str,
        auth_token: str,
    ) -> None:
        """NWS Watches & Warnings has no layer 0, so a call naming no layer
        must land on a layer the service has rather than ArcGIS's 400."""
        mcp_headers = {
            "X-Fangorn-Workspace": isolated_workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }

        async with create_mcp_session(
            f"{esri_server_1_url}/mcp", mcp_headers, MCP_TIMEOUT_EXTERNAL
        ) as session:
            tools = {t.name: t for t in (await session.list_tools()).tools}
            nws = [name for name in tools if name.startswith("NWSWatches")]
            assert nws, (
                f"roots-geospatial-esri-1 should expose NWS warnings; got {sorted(tools)}"
            )
            schema = tools[nws[0]].inputSchema
            assert "layer" not in schema.get("required", [])
            assert schema["properties"]["layer"]["default"] != 0

            result = await session.call_tool(name=nws[0], arguments={})

        assert_tool_success(result, nws[0])

    @pytest.mark.flaky(reruns=2, reruns_delay=5)
    @pytest.mark.parametrize("where", _taught_seismic_filters())
    async def test_the_skills_seismic_filters_are_valid_queries(
        self,
        require_roots_geospatial_esri_1: None,
        esri_server_1_url: str,
        isolated_workspace_id: str,
        auth_token: str,
        where: str,
    ) -> None:
        """The script skill teaches a time window as a where= on the source's
        own columns; ArcGIS refuses a filter naming a column it lacks."""
        mcp_headers = {
            "X-Fangorn-Workspace": isolated_workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }

        async with create_mcp_session(
            f"{esri_server_1_url}/mcp", mcp_headers, MCP_TIMEOUT_EXTERNAL
        ) as session:
            result = await session.call_tool(
                name="USGSSeismicDatav1", arguments={"where_clause": where}
            )

        assert_tool_success(result, f"USGSSeismicDatav1 where {where!r}")
