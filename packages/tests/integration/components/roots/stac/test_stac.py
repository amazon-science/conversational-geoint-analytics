"""Integration tests for Roots STAC MCP server tools.

Tests dataset discovery and per-collection query invocation against the live
STAC catalog (Element84 Earth Search) through Xylem's passthrough gateway MCP.
A query tool's WorkspaceObject JSON does not reach the caller there: Xylem
registers it and returns a receipt, so the output is checked via its catalogue
record (``fetch_persisted_object``) and deleted after the test
(``tracked_datasets``).

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/roots/stac/ -v
"""

import pytest
from conftest import (
    MCP_TIMEOUT_STANDARD,
    DatasetTracker,
    create_mcp_session,
    fetch_persisted_object,
    get_all_mcp_text,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


def _find_sentinel2_query_tool(tools) -> str | None:
    """Pick a Sentinel-2 per-collection query tool by name.

    Never index into ``list_tools()`` positionally. The server registers
    non-query tools too — ``DownloadAsset`` is registered unconditionally,
    before the ``tool_mode`` branch — so ``tools[0]`` is not necessarily a
    collection query tool, and sending it bbox/datetime_range args yields a
    confusing "Field required" validation error instead of a real result.

    Collection tool names are generated from the collection id at runtime
    (Sentinel2L2a, Sentinel2C1L2a, ...), so match on a marker rather than
    hardcoding one.
    """
    for tool in tools:
        if "sentinel2" in tool.name.lower():
            return tool.name
    return None


def _assert_dataset_output(
    dataset_output: dict,
    workspace_id: str,
    source: str = "roots-geospatial-stac",
) -> None:
    """Assert that a DatasetOutput dict has all required fields."""
    assert "id" in dataset_output
    assert "workspace_id" in dataset_output
    assert "location" in dataset_output
    assert "provenance" in dataset_output
    assert "size" in dataset_output
    assert "title" in dataset_output
    assert "dimensions" in dataset_output

    assert dataset_output["provenance"]["source"] == source
    assert dataset_output["workspace_id"] == workspace_id
    if dataset_output["location"]:
        assert dataset_output["location"].startswith("s3://")


class TestStacMcpSession:
    """Tests for STAC MCP session initialization."""

    async def test_session_initializes(
        self,
        require_roots_geospatial_stac: None,
        roots_stac_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """STAC MCP session initializes successfully."""
        mcp_url = f"{roots_stac_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            assert session is not None


class TestStacToolDiscovery:
    """Tests for STAC dynamic per-collection tools (default mode)."""

    async def test_has_dynamic_collection_tools(
        self,
        require_roots_geospatial_stac: None,
        roots_stac_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """STAC server registers dynamic per-collection tools from discovery."""
        mcp_url = f"{roots_stac_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            tools_result = await session.list_tools()

            assert tools_result.tools, "STAC server should expose tools"

            tool_names = {t.name for t in tools_result.tools}
            # In per-collection mode, only dynamic tools are registered
            assert len(tool_names) >= 3, (
                f"Expected dynamic collection tools but only found: {tool_names}"
            )
            # Static tools should NOT be present in per-collection mode
            static_tools = {"ListCollections", "GetCollection", "ListItems", "GetItem"}
            assert not static_tools.intersection(tool_names), (
                f"Static tools should not be registered in per-collection mode: "
                f"{static_tools.intersection(tool_names)}"
            )


class TestStacDynamicCollectionQuery:
    """Tests for per-collection tool invocation and dataset persistence.

    Exercises the primary capability: dynamic_stac_query running a STAC search,
    enriching features, and persisting a dataset via the storage backend.
    """

    @pytest.mark.flaky(reruns=2, reruns_delay=5)
    async def test_collection_query_persists_dataset(
        self,
        require_roots_geospatial_stac: None,
        roots_stac_url: str,
        workspace_id: str,
        auth_token: str,
        authenticated_client,
        xylem_url: str,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """Invoking a per-collection tool produces a persisted dataset.

        Searches Sentinel-2 L2A over a small bbox and short time window,
        asserts that results are persisted as a WorkspaceObject with correct
        spatial dimensions, provenance, and S3 location.
        """
        mcp_url = f"{roots_stac_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            # Find a Sentinel-2 tool (may be Sentinel2L2a or Sentinel2C1L2a)
            tools_result = await session.list_tools()
            tool_name = _find_sentinel2_query_tool(tools_result.tools)
            assert tool_name, (
                f"Expected at least one Sentinel-2 query tool. "
                f"Tools: {[t.name for t in tools_result.tools]}"
            )

            # Small bbox over part of Europe, recent time window
            result = await session.call_tool(
                name=tool_name,
                arguments={
                    "output_title": "STAC Integration Test",
                    "bbox": [10.0, 45.0, 11.0, 46.0],
                    "datetime_range": "2024-06-01T00:00:00Z/2024-06-07T00:00:00Z",
                    "max_items": 5,
                },
            )

            tracked_datasets.track_output(workspace_id, result)
            assert not result.isError, f"Collection query failed: {result.content}"

            dataset_output = await fetch_persisted_object(
                authenticated_client, xylem_url, workspace_id, result
            )

            _assert_dataset_output(dataset_output, workspace_id)

            # Verify dimensions are populated when available
            dimensions = dataset_output.get("dimensions") or {}
            spatial = dimensions.get("spatial")
            if spatial:
                assert spatial.get("crs") == "EPSG:4326"
                if spatial.get("extent"):
                    assert len(spatial["extent"]) == 4

            temporal = dimensions.get("temporal")
            if temporal:
                assert temporal.get("query_time_window") is not None

    @pytest.mark.flaky(reruns=2, reruns_delay=5)
    async def test_empty_result_returns_empty_dataset(
        self,
        require_roots_geospatial_stac: None,
        roots_stac_url: str,
        workspace_id: str,
        auth_token: str,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """Querying with impossible filters returns an empty result gracefully."""
        mcp_url = f"{roots_stac_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            tools_result = await session.list_tools()
            tool_name = _find_sentinel2_query_tool(tools_result.tools)
            assert tool_name, (
                f"Expected at least one Sentinel-2 query tool. "
                f"Tools: {[t.name for t in tools_result.tools]}"
            )

            # Tiny bbox in the middle of the Pacific, very old date
            result = await session.call_tool(
                name=tool_name,
                arguments={
                    "output_title": "Empty Result Test",
                    "bbox": [-170.0, -50.0, -169.9, -49.9],
                    "datetime_range": "1900-01-01T00:00:00Z/1900-01-02T00:00:00Z",
                    "max_items": 5,
                },
            )
            tracked_datasets.track_output(workspace_id, result)

            # Should not error — returns graceful empty result
            assert not result.isError, f"Empty query should not error: {result.content}"
            texts = get_all_mcp_text(result)
            combined = "\n".join(texts).lower()
            assert "no items" in combined or "0" in combined, (
                f"Expected empty result indication, got: {texts}"
            )

    async def test_invalid_bbox_returns_error(
        self,
        require_roots_geospatial_stac: None,
        roots_stac_url: str,
        workspace_id: str,
        auth_token: str,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """Invalid bbox (minLon > maxLon) returns a structured error."""
        mcp_url = f"{roots_stac_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            tools_result = await session.list_tools()
            tool_name = _find_sentinel2_query_tool(tools_result.tools)
            assert tool_name, (
                f"Expected at least one Sentinel-2 query tool. "
                f"Tools: {[t.name for t in tools_result.tools]}"
            )

            result = await session.call_tool(
                name=tool_name,
                arguments={
                    "output_title": "Invalid Bbox Test",
                    "bbox": [50.0, 45.0, 10.0, 46.0],  # minLon > maxLon
                    "max_items": 5,
                },
            )
            tracked_datasets.track_output(workspace_id, result)

            assert result.isError, "Invalid bbox should return an error"
