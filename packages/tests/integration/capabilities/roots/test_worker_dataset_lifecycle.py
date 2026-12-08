"""Integration tests for worker dataset lifecycle pattern.

Tests verify that Roots workers, called through Xylem's passthrough gateway:
1. Write results directly to S3 (the gateway never carries the data)
2. Return a dataset reference (not raw GeoJSON), which the gateway registers
3. Leave a catalogue entry with location/size/extent

The worker's WorkspaceObject JSON does not reach the caller through the
gateway: Xylem registers it and returns a receipt, so the output is checked via
the catalogue record (``fetch_persisted_object``).

This validates the architecture described in docs/architecture/dataset-lifecycle.md.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/roots/test_worker_dataset_lifecycle.py -v
"""

import httpx
import pytest
from conftest import (
    create_mcp_session,
    fetch_persisted_object,
    get_mcp_text,
    persisted_dataset_id,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]


class TestWorkerDatasetLifecycle:
    """Tests for worker dataset lifecycle pattern."""

    async def test_geospatial_centroid_returns_dataset_output(
        self,
        require_core_stack: None,
        require_roots_geospatial_geoprocessing: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        roots_geospatial_url: str,
        workspace_id: str,
        unique_id: str,
        auth_token: str,
        mcp_timeout_standard: float,
    ) -> None:
        """Centroid tool writes to S3 and returns a dataset reference.

        Verifies:
        - Worker writes output to S3 (not through gateway)
        - The output is registered as a dataset (not returned as raw GeoJSON)
        - The registered output has id, location, size and extent
        - S3 location follows workspace path convention
        """
        # Step 1: Create input dataset with polygon geometries
        input_dataset_id = f"lifecycle-input-{unique_id}"
        geojson_data = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"name": "Area A"},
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
                },
                {
                    "type": "Feature",
                    "properties": {"name": "Area B"},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [-122.5, 37.9],
                                [-122.5, 37.85],
                                [-122.45, 37.85],
                                [-122.45, 37.9],
                                [-122.5, 37.9],
                            ]
                        ],
                    },
                },
            ],
        }

        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": input_dataset_id,
                "source": "lifecycle-test",
                "title": "Lifecycle Test Input",
                "data": geojson_data,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert create_response.status_code in [201, 409], (
            f"Failed to create input dataset: {create_response.text}"
        )

        # Get input dataset location
        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{input_dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200
        assert meta_response.json().get("location"), "Input dataset has no location"

        output_dataset_id = None
        try:
            # Step 2: Call Centroid tool via MCP
            mcp_url = f"{roots_geospatial_url}/mcp"
            auth_headers = {
                "Authorization": f"Bearer {auth_token}",
                "X-Fangorn-Workspace": workspace_id,
            }

            async with create_mcp_session(
                mcp_url, auth_headers, mcp_timeout_standard
            ) as session:
                result = await session.call_tool(
                    name="Centroid",
                    arguments={
                        # A bare id: the gateway resolves it against this
                        # workspace (a WorkspaceObject param takes a string).
                        "dataset": input_dataset_id,
                        "output_title": f"Centroids {unique_id}",
                    },
                )

                # Registered as soon as the call returns; capture it before any
                # assert so the finally reaps it on failure.
                output_dataset_id = persisted_dataset_id(result)
                assert not result.isError, f"Centroid tool failed: {result.content}"

                # Step 3: Verify tool returns DatasetOutput (not raw GeoJSON)
                result_text = get_mcp_text(result)
                assert result_text, "No result text from Centroid tool"

                # Step 4: The gateway registered the output dataset
                dataset_output = await fetch_persisted_object(
                    authenticated_client, xylem_url, workspace_id, result
                )

                # Verify the registered output's structure
                assert dataset_output.get("location"), "Output missing 'location'"
                assert dataset_output["size"] == 2, (
                    f"Expected 2 centroids, got {dataset_output['size']}"
                )

                output_location = dataset_output["location"]

                # Verify location follows S3 path convention
                assert output_location.startswith("s3://"), (
                    f"Location should be S3 URI: {output_location}"
                )
                # Iceberg tables use underscored workspace IDs in the path
                ws_id_underscored = workspace_id.replace("-", "_")
                assert (
                    workspace_id in output_location
                    or ws_id_underscored in output_location
                ), f"Location should contain workspace_id: {output_location}"

                # Verify extent is present (bounding box)
                spatial = dataset_output["dimensions"]["spatial"]
                assert "extent" in spatial, "spatial dimension missing 'extent'"
                extent = spatial["extent"]
                assert len(extent) == 4, f"Extent should have 4 values: {extent}"

                # Verify CRS is present
                assert "crs" in spatial, "spatial dimension missing 'crs'"

        finally:
            # Cleanup input and output datasets
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{input_dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            if output_dataset_id:
                await authenticated_client.delete(
                    f"{xylem_url}/datasets/{output_dataset_id}",
                    headers={"X-Fangorn-Workspace": workspace_id},
                )

    async def test_geospatial_buffer_returns_dataset_reference(
        self,
        require_core_stack: None,
        require_roots_geospatial_geoprocessing: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        roots_geospatial_url: str,
        workspace_id: str,
        unique_id: str,
        auth_token: str,
        mcp_timeout_standard: float,
    ) -> None:
        """Buffer tool returns a dataset reference, not raw GeoJSON.

        This test specifically verifies that large results don't overflow
        LLM context - the tool returns a reference, not the full data.
        """
        # Create input dataset with point geometries
        input_dataset_id = f"buffer-input-{unique_id}"
        geojson_data = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"name": f"Point {i}"},
                    "geometry": {
                        "type": "Point",
                        "coordinates": [-122.4 + (i * 0.01), 37.8 + (i * 0.01)],
                    },
                }
                for i in range(10)  # 10 points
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
        assert create_response.status_code in [201, 409]

        # Get input location
        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{input_dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200
        assert meta_response.json()["location"], "Input dataset has no location"

        output_dataset_id = None
        try:
            # Call Buffer tool
            mcp_url = f"{roots_geospatial_url}/mcp"
            auth_headers = {
                "Authorization": f"Bearer {auth_token}",
                "X-Fangorn-Workspace": workspace_id,
            }

            async with create_mcp_session(
                mcp_url, auth_headers, mcp_timeout_standard
            ) as session:
                result = await session.call_tool(
                    name="Buffer",
                    arguments={
                        "dataset": input_dataset_id,
                        "distance_meters": 1000,
                        "output_title": f"Buffered Points {unique_id}",
                    },
                )

                # Registered as soon as the call returns; capture it before any
                # assert so the finally reaps it on failure.
                output_dataset_id = persisted_dataset_id(result)
                assert not result.isError, f"Buffer tool failed: {result.content}"

                # Verify response is compact (a summary, not full GeoJSON)
                result_text = get_mcp_text(result)
                total_response_size = len(result_text)

                # The PREVIEW summary should be small (< 1KB typically)
                # Full GeoJSON for 10 buffered polygons would be much larger
                assert total_response_size < 2000, (
                    f"Response too large ({total_response_size} bytes). "
                    "Tool may be returning raw GeoJSON instead of a reference."
                )

                # The gateway registered the buffered output as a dataset
                dataset_output = await fetch_persisted_object(
                    authenticated_client, xylem_url, workspace_id, result
                )
                assert dataset_output.get("location"), "Output missing 'location'"
                assert dataset_output["size"] == 10

        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{input_dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            if output_dataset_id:
                await authenticated_client.delete(
                    f"{xylem_url}/datasets/{output_dataset_id}",
                    headers={"X-Fangorn-Workspace": workspace_id},
                )
