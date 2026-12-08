"""Integration tests for Roots Geospatial Analytics MCP server.

Tests geospatial analytics functionality including buffer operations,
spatial joins, and coordinate transformations, reached through Xylem's
passthrough gateway MCP the way agents reach them.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/roots/geospatial/ -v -m integration
"""

import pytest
from conftest import (
    MCP_TIMEOUT_STANDARD,
    create_mcp_session,
    fetch_persisted_object,
    get_all_mcp_text,
    persisted_dataset_id,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


class TestGeospatialMcpSession:
    """Tests for Geospatial MCP session initialization."""

    async def test_session_initializes(
        self,
        require_roots_geospatial_geoprocessing: None,
        roots_geospatial_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """Geospatial MCP session initializes successfully."""
        mcp_url = f"{roots_geospatial_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            assert session is not None


class TestGeospatialToolDiscovery:
    """Tests for Geospatial tool discovery."""

    async def test_lists_analytics_tools(
        self,
        require_roots_geospatial_geoprocessing: None,
        roots_geospatial_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """Geospatial server lists analytics tools with proper structure."""
        mcp_url = f"{roots_geospatial_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            tools_result = await session.list_tools()

            assert tools_result.tools, "Geospatial server should expose tools"

            # Verify tools have required structure
            for tool in tools_result.tools:
                assert tool.name, "Tool should have a name"
                assert tool.description, f"Tool {tool.name} should have description"


class TestGeospatialOperations:
    """Tests for geospatial operations.

    Tests Buffer and Centroid tools which operate on datasets. The input is
    passed as a bare dataset id, which Xylem resolves against the caller's
    workspace (the authorized path); the output is registered in the catalogue.
    """

    async def test_buffer_operation(
        self,
        require_roots_geospatial_geoprocessing: None,
        require_core_stack: None,
        roots_geospatial_url: str,
        authenticated_client,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        auth_token: str,
    ) -> None:
        """Buffer operation creates buffered geometries from input dataset."""
        # Create input dataset with point geometries
        input_dataset_id = f"buffer-test-{unique_id}"
        geojson_data = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"name": "Test Point"},
                    "geometry": {
                        "type": "Point",
                        "coordinates": [-122.4194, 37.7749],
                    },
                }
            ],
        }

        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": input_dataset_id,
                "source": "buffer-test",
                "title": "Buffer Test Input",
                "data": geojson_data,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert create_response.status_code in [201, 409], (
            f"Failed to create input dataset: {create_response.text}"
        )

        # The gateway resolves the id against the catalogue, so the input
        # must be stored before the call.
        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{input_dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200
        assert meta_response.json().get("location"), "Input dataset has no location"

        mcp_url = f"{roots_geospatial_url}/mcp"
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        # try/finally so the input-dataset cleanup runs even when the tightened
        # assertions below fail — matches the sibling test_centroid_operation and
        # the integration CLAUDE.md "clean up everything you create" rule.
        output_id: str | None = None
        try:
            async with create_mcp_session(
                mcp_url, auth_headers, MCP_TIMEOUT_STANDARD
            ) as session:
                tools_result = await session.list_tools()
                available_tools = [t.name for t in tools_result.tools]

                assert "Buffer" in available_tools, (
                    f"Buffer tool not found. Available: {available_tools}"
                )

                result = await session.call_tool(
                    name="Buffer",
                    arguments={
                        "dataset": input_dataset_id,
                        "distance_meters": 1000,
                        "output_title": f"Buffered Points {unique_id}",
                    },
                )
                assert not result.isError, f"Buffer operation failed: {result.content}"

                # Buffer must PRODUCE a real output dataset, not merely "not
                # error". Xylem registers the tool's WorkspaceObject in the
                # catalogue, so we assert on that record + the summary: it
                # persisted to S3, is a spatial dataset, and the summary reports
                # exactly the expected feature count (1 input point -> 1 buffer
                # polygon).
                output_id = persisted_dataset_id(result)
                wo = await fetch_persisted_object(
                    authenticated_client, xylem_url, workspace_id, result
                )
                assert wo.get("location"), f"Buffer output has no S3 location: {wo}"
                dims = wo.get("dimensions") or {}
                assert dims.get("spatial"), (
                    f"Buffer output is not spatial — dimensions missing spatial: {wo}"
                )
                summary_text = " ".join(get_all_mcp_text(result))
                assert "1 feature" in summary_text, (
                    f"Buffer summary does not report 1 output feature: {summary_text}"
                )
        finally:
            for dataset_id in (output_id, input_dataset_id):
                if dataset_id:
                    await authenticated_client.delete(
                        f"{xylem_url}/datasets/{dataset_id}",
                        headers={"X-Fangorn-Workspace": workspace_id},
                    )

    async def test_centroid_operation(
        self,
        require_roots_geospatial_geoprocessing: None,
        require_core_stack: None,
        roots_geospatial_url: str,
        authenticated_client,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        auth_token: str,
    ) -> None:
        """Centroid operation computes centroids from polygon dataset."""
        # Create input dataset with polygon geometries
        input_dataset_id = f"centroid-test-{unique_id}"
        geojson_data = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"name": "Test Polygon"},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [-122.4, 37.8],
                                [-122.4, 37.7],
                                [-122.3, 37.7],
                                [-122.3, 37.8],
                                [-122.4, 37.8],
                            ]
                        ],
                    },
                }
            ],
        }

        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": input_dataset_id,
                "source": "centroid-test",
                "title": "Centroid Test Input",
                "data": geojson_data,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert create_response.status_code in [201, 409], (
            f"Failed to create input dataset: {create_response.text}"
        )

        # The gateway resolves the id against the catalogue, so the input
        # must be stored before the call.
        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{input_dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200
        assert meta_response.json().get("location"), "Input dataset has no location"

        mcp_url = f"{roots_geospatial_url}/mcp"
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        output_id: str | None = None
        try:
            async with create_mcp_session(
                mcp_url, auth_headers, MCP_TIMEOUT_STANDARD
            ) as session:
                tools_result = await session.list_tools()
                available_tools = [t.name for t in tools_result.tools]

                assert "Centroid" in available_tools, (
                    f"Centroid tool not found. Available: {available_tools}"
                )

                result = await session.call_tool(
                    name="Centroid",
                    arguments={
                        "dataset": input_dataset_id,
                        "output_title": f"Centroids {unique_id}",
                    },
                )
                assert not result.isError, (
                    f"Centroid operation failed: {result.content}"
                )

                # Centroid must produce a spatial output dataset with one point
                # per input polygon (1 input polygon -> 1 centroid point).
                output_id = persisted_dataset_id(result)
                wo = await fetch_persisted_object(
                    authenticated_client, xylem_url, workspace_id, result
                )
                assert wo.get("location"), f"Centroid output has no location: {wo}"
                dims = wo.get("dimensions") or {}
                assert dims.get("spatial"), f"Centroid output is not spatial: {wo}"
                summary_text = " ".join(get_all_mcp_text(result))
                assert "1 point" in summary_text or "1 feature" in summary_text, (
                    f"Centroid summary does not report 1 output point: {summary_text}"
                )
        finally:
            for dataset_id in (output_id, input_dataset_id):
                if dataset_id:
                    await authenticated_client.delete(
                        f"{xylem_url}/datasets/{dataset_id}",
                        headers={"X-Fangorn-Workspace": workspace_id},
                    )
