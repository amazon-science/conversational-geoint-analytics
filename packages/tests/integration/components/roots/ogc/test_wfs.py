"""Integration tests for OGC WFS MCP servers.

Tests OGC MCP server functionality including session initialization,
tool discovery, feature queries, and DatasetOutput format against
real WFS endpoints, reached through Xylem's passthrough gateway MCP. A layer
tool's WorkspaceObject JSON does not reach the caller there: Xylem registers it
and returns a receipt, so the output is checked via its catalogue record
(``fetch_persisted_object``) and deleted after the test (``tracked_datasets``).

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/roots/ogc/ -v
"""

import json
import re

import httpx
import pytest
from conftest import (
    MCP_TIMEOUT_EXTERNAL,
    DatasetTracker,
    create_mcp_session,
    fetch_persisted_object,
    get_all_mcp_text,
)
from fixtures.live_feed import MAX_LIVE_FEED_ATTEMPTS, warn_if_retried

from fangorn.heartwood.models import IngestCursor

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


class TestOgcMcpSession:
    """Tests for OGC MCP session initialization."""

    async def test_usgs_session_initializes(
        self,
        require_ogc_usgs: None,
        ogc_usgs_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """USGS OGC MCP session initializes successfully."""
        mcp_url = f"{ogc_usgs_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_EXTERNAL
        ) as session:
            assert session is not None

    async def test_noaa_session_initializes(
        self,
        require_ogc_noaa: None,
        ogc_noaa_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """NOAA OGC MCP session initializes successfully."""
        mcp_url = f"{ogc_noaa_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_EXTERNAL
        ) as session:
            assert session is not None


class TestOgcToolDiscovery:
    """Tests for OGC tool discovery via MCP."""

    async def test_usgs_lists_tools_with_metadata(
        self,
        require_ogc_usgs: None,
        ogc_usgs_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """USGS server lists tools with proper metadata."""
        mcp_url = f"{ogc_usgs_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_EXTERNAL
        ) as session:
            tools_result = await session.list_tools()

            tool_names = [t.name for t in tools_result.tools]

            # Should have tools
            assert len(tool_names) > 0, "Expected at least one tool"

            # Should have GetLayerInfo utility tool
            assert "GetLayerInfo" in tool_names

            # In per-layer mode, should have many layer tools (not generic GetFeatures)
            layer_tools = [n for n in tool_names if n != "GetLayerInfo"]
            assert len(layer_tools) > 5, (
                f"Expected many layer tools, got {len(layer_tools)}"
            )

            # Generic tools should NOT be present in per-layer mode
            assert "ListLayers" not in tool_names
            assert "GetFeatures" not in tool_names

            # Tools should have descriptions
            for tool in tools_result.tools[:3]:
                assert tool.description, f"Tool {tool.name} missing description"

    async def test_noaa_lists_tools(
        self,
        require_ogc_noaa: None,
        ogc_noaa_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """NOAA server lists available tools with proper structure."""
        mcp_url = f"{ogc_noaa_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_EXTERNAL
        ) as session:
            tools_result = await session.list_tools()

            assert tools_result.tools, "NOAA server should expose tools"

            # Verify tools have required structure
            for tool in tools_result.tools[:3]:
                assert tool.name, "Tool should have a name"
                assert tool.description, f"Tool {tool.name} should have description"


class TestOgcToolInvocation:
    """Tests for OGC tool invocation.

    These tests require authentication because OGC layer query tools need
    workspace context for dataset storage. GetLayerInfo is a read-only
    metadata tool that doesn't require auth.
    """

    @pytest.mark.flaky(reruns=2, reruns_delay=5)
    async def test_get_layer_info_reports_identity_column(
        self,
        require_ogc_usgs: None,
        ogc_usgs_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """GetLayerInfo returns real layer metadata and names the identity column.

        USGS is served over WFS 2.0.0, whose feature identifier (gml:id) is read
        from the DescribeFeatureType schema and materialized as the ``feature_id``
        column — GetLayerInfo must call this out.
        """
        mcp_url = f"{ogc_usgs_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_EXTERNAL
        ) as session:
            tools_result = await session.list_tools()

            get_layer_info = next(
                (t for t in tools_result.tools if t.name == "GetLayerInfo"),
                None,
            )
            assert get_layer_info is not None, "GetLayerInfo tool missing"

            # GetLayerInfo advertises real layer typenames in its description
            # ("Available layers: ns:layer1, ns:layer2, ..."). Use a real one so
            # we exercise the info path, not the not-found branch — GetLayerInfo
            # matches on typename, so passing the sanitized tool name (as the old
            # test did) silently hit "layer not found" and asserted nothing.
            match = re.search(
                r"Available layers:\s*([^,]+?)(?:,| and \d+ more|$)",
                get_layer_info.description or "",
            )
            assert match, (
                f"GetLayerInfo should advertise layer typenames: "
                f"{get_layer_info.description!r}"
            )
            typename = match.group(1).strip()

            result = await session.call_tool(
                name="GetLayerInfo",
                arguments={"typename": typename},
            )
            assert not result.isError, f"GetLayerInfo failed: {result.content}"

            text = "\n".join(get_all_mcp_text(result))
            # Real info path (not the not-found branch): the layer is named.
            assert typename in text, f"GetLayerInfo should name the layer: {text}"
            # Spec-derived identity callout for a WFS 2.0.0 server: gml:id → feature_id.
            assert "Identity column: feature_id" in text, (
                f"GetLayerInfo should name the feature_id identity column: {text}"
            )
            assert "gml:id" in text, (
                f"WFS 2.0.0 identity source should be gml:id: {text}"
            )

    @pytest.mark.flaky(reruns=2, reruns_delay=5)
    async def test_invoke_layer_tool(
        self,
        require_ogc_noaa: None,
        ogc_noaa_url: str,
        auth_token: str,
        workspace_id: str,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """Per-layer tool returns features.

        Layer query tools require authentication because they write results
        to S3 storage in the user's workspace.
        """
        mcp_url = f"{ogc_noaa_url}/mcp"
        mcp_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_EXTERNAL
        ) as session:
            tools_result = await session.list_tools()

            # Find a layer tool
            layer_tool = next(
                (t for t in tools_result.tools if t.name != "GetLayerInfo"),
                None,
            )
            assert layer_tool is not None, (
                f"No layer tools found. Available: {[t.name for t in tools_result.tools]}"
            )

            # Invoke the layer tool
            result = await session.call_tool(
                name=layer_tool.name,
                arguments={"max_features": 5},
            )
            tracked_datasets.track_output(workspace_id, result)
            assert not result.isError, f"Layer tool failed: {result}"

    @pytest.mark.flaky(reruns=2, reruns_delay=5)
    async def test_spatial_filter_query(
        self,
        require_ogc_noaa: None,
        ogc_noaa_url: str,
        auth_token: str,
        workspace_id: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """Layer tool accepts spatial filter.

        Layer query tools require authentication because they write results
        to S3 storage in the user's workspace.
        """
        mcp_url = f"{ogc_noaa_url}/mcp"
        # Continental US bounding box
        us_bbox = "POLYGON((-125 24, -125 50, -66 50, -66 24, -125 24))"
        mcp_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_EXTERNAL
        ) as session:
            tools_result = await session.list_tools()

            layer_tool = next(
                (t for t in tools_result.tools if t.name != "GetLayerInfo"),
                None,
            )
            assert layer_tool is not None

            # Query with spatial filter
            result = await session.call_tool(
                name=layer_tool.name,
                arguments={
                    "location": us_bbox,
                    "max_features": 10,
                },
            )
            tracked_datasets.track_output(workspace_id, result)
            assert not result.isError, (
                f"Spatial-filter query failed: {get_all_mcp_text(result)}"
            )

            # The spatial filter must produce a real dataset whose extent
            # intersects the requested US bbox, not just "the call didn't error".
            # Empty is acceptable (no features in bbox).
            dataset_output = await fetch_persisted_object(
                authenticated_client, xylem_url, workspace_id, result
            )
            # The query is spatially scoped, so it must be a workspace-scoped,
            # WGS84 spatial dataset regardless of how many features matched.
            assert dataset_output["workspace_id"] == workspace_id
            assert dataset_output["dimensions"]["spatial"]["crs"] == "EPSG:4326"

            size = dataset_output.get("size") or 0
            if size > 0:
                # Non-empty result: it is persisted to S3 and its extent meets
                # the requested US bbox. A WFS BBOX filter returns features that
                # intersect the box, so a coastal zone may extend past its edge.
                assert dataset_output["location"].startswith("s3://"), (
                    f"Non-empty result has no S3 location: {dataset_output}"
                )
                extent = dataset_output["dimensions"]["spatial"].get("extent")
                assert extent, (
                    f"Non-empty spatial result has no extent: {dataset_output}"
                )
                min_lon, min_lat, max_lon, max_lat = extent
                assert min_lon <= -66 and max_lon >= -125, (
                    f"Result extent lon {min_lon}..{max_lon} does not intersect the "
                    f"US bbox: {extent}"
                )
                assert min_lat <= 50 and max_lat >= 24, (
                    f"Result extent lat {min_lat}..{max_lat} does not intersect the "
                    f"US bbox: {extent}"
                )
            else:
                # Empty result is a legitimate outcome (no features in bbox at
                # query time — external data is time-varying). The server signals
                # it explicitly rather than erroring.
                summary = " ".join(get_all_mcp_text(result)).lower()
                assert "no features" in summary or "no results" in summary, (
                    f"Empty result not clearly signalled: {summary[:200]}"
                )

    @pytest.mark.flaky(reruns=2, reruns_delay=5)
    async def test_layer_tool_returns_dataset_output(
        self,
        require_ogc_noaa: None,
        ogc_noaa_url: str,
        auth_token: str,
        workspace_id: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """Per-layer tool returns DatasetOutput JSON with DATASET label.

        Verifies the fix for the missing ContentLabels.DATASET annotation.
        Without the label, the gateway skips dataset registration for
        internal servers and data written to S3 becomes orphaned — so the
        output must come back registered in the catalogue.
        """
        mcp_url = f"{ogc_noaa_url}/mcp"
        mcp_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_EXTERNAL
        ) as session:
            tools_result = await session.list_tools()

            layer_tool = next(
                (t for t in tools_result.tools if t.name != "GetLayerInfo"),
                None,
            )
            assert layer_tool is not None, (
                f"No layer tools found. "
                f"Available: {[t.name for t in tools_result.tools]}"
            )

            result = await session.call_tool(
                name=layer_tool.name,
                arguments={"max_features": 5},
            )
            tracked_datasets.track_output(workspace_id, result)
            assert not result.isError, f"Layer tool failed: {result.content}"

            # Should return the summary plus Xylem's persistence receipt
            assert len(result.content) >= 2, (
                f"Layer tool should return 2+ content items "
                f"(summary + receipt), got {len(result.content)}"
            )

            # The DATASET-labelled output was registered in the catalogue
            dataset_output = await fetch_persisted_object(
                authenticated_client, xylem_url, workspace_id, result
            )

            # Verify required WorkspaceObject fields
            assert dataset_output["provenance"]["source"] == "roots-geospatial-ogc"
            assert dataset_output["workspace_id"] == workspace_id
            assert dataset_output["location"].startswith("s3://")
            assert dataset_output["dimensions"]["spatial"]["crs"] == "EPSG:4326"
            assert dataset_output["size"] >= 0


def _ingest_status(result) -> dict:
    """The ``Ingest status`` line the gateway keeps on the preview."""
    for text in get_all_mcp_text(result):
        for line in text.splitlines():
            if line.startswith("Ingest status: "):
                return json.loads(line.removeprefix("Ingest status: "))
    raise AssertionError(f"no Ingest status line in {get_all_mcp_text(result)}")


class TestOgcContinuationThroughTheGateway:
    """A capped NOAA query continues by ``ingest_cursor`` into one dataset,
    through Xylem: the status line survives the receipt substitution, the cursor
    reaches the connector unchanged, and the gateway refuses a foreign cursor
    before dispatch."""

    # ~1,000 active flood warnings — well under the dataset limit, well over 5.
    FILTER = "phenom = 'FL'"

    async def _layer_tool(self, session) -> str:
        tools = await session.list_tools()
        return next(t.name for t in tools.tools if t.name != "GetLayerInfo")

    async def test_a_cursor_appends_to_the_first_calls_dataset(
        self,
        require_ogc_noaa: None,
        ogc_noaa_url: str,
        auth_token: str,
        workspace_id: str,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """NOAA can change between the two calls. The continuation then stops
        with ``source_changed``: nothing added, no cursor, and the same dataset.
        The append check waits for a quiet pair of calls.

        The OGC server's 100-feature page is larger than either call's 5, so
        each call reads one page and a change shows on the continuation's
        anchored first page (rows 0), never on the first call."""
        mcp_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }
        async with create_mcp_session(
            f"{ogc_noaa_url}/mcp", mcp_headers, MCP_TIMEOUT_EXTERNAL
        ) as session:
            tool = await self._layer_tool(session)

            for attempt in range(1, MAX_LIVE_FEED_ATTEMPTS + 1):
                first = await session.call_tool(
                    name=tool,
                    arguments={"filter_expression": self.FILTER, "max_features": 5},
                )
                tracked_datasets.track_output(workspace_id, first)
                assert not first.isError, first.content
                status = _ingest_status(first)
                if status["status"] == "complete":
                    pytest.skip("Fewer than 6 active flood warnings right now")
                assert status["status"] == "partial"
                assert status.get("reason") == "row_cap"
                assert (status["rows"], status["total_rows"]) == (5, 5)

                second = await session.call_tool(
                    name=tool,
                    arguments={"ingest_cursor": status["cursor"], "max_features": 5},
                )
                tracked_datasets.track_output(workspace_id, second)
                assert not second.isError, second.content
                status = _ingest_status(second)

                record = await fetch_persisted_object(
                    authenticated_client, xylem_url, workspace_id, first
                )
                continued = await fetch_persisted_object(
                    authenticated_client, xylem_url, workspace_id, second
                )
                assert continued["id"] == record["id"], (
                    "the continuation must update the first call's dataset"
                )

                if status.get("reason") == "source_changed":
                    assert status["status"] == "partial"
                    assert (status["rows"], status["total_rows"]) == (0, 5), (
                        "a changed source must add nothing"
                    )
                    assert "cursor" not in status, "a changed source ends paging"
                    continue
                assert (status["rows"], status["total_rows"]) == (5, 10)
                break
            else:
                pytest.fail(
                    f"NOAA changed during all {MAX_LIVE_FEED_ATTEMPTS} attempts, "
                    "or the anchor check reports a change on every read"
                )
            warn_if_retried(attempt)

    async def test_a_cursor_from_another_workspace_is_refused_before_dispatch(
        self,
        require_ogc_noaa: None,
        ogc_noaa_url: str,
        auth_token: str,
        workspace_id: str,
    ) -> None:
        forged = IngestCursor(
            server="roots-geospatial-ogc",
            layer="wwa:hazards",
            offset=5,
            workspace_id=f"{workspace_id}-other",
            dataset_id="not-yours",
            snapshot_at="2026-11-05T00:00:00Z",
        )
        mcp_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }
        async with create_mcp_session(
            f"{ogc_noaa_url}/mcp", mcp_headers, MCP_TIMEOUT_EXTERNAL
        ) as session:
            result = await session.call_tool(
                name=await self._layer_tool(session),
                arguments={"ingest_cursor": forged.encode()},
            )

        assert result.isError
        assert "workspace" in " ".join(get_all_mcp_text(result)).lower()
