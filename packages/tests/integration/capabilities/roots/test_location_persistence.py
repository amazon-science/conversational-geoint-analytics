"""End-to-end tests for Location MCP data persistence.

Tests the complete pipeline: invoke SearchPlaces/SearchNearby through the
Xylem gateway → data written to S3 → dataset registered in Xylem catalogue
→ data queryable via SQL.

This validates that the location server's DatasetOutput responses are
correctly intercepted by the gateway and persisted to the workspace.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/test_location_persistence.py -v
"""

import re

import httpx
import pytest
from conftest import (
    POLL_INTERVAL_SECONDS,
    create_mcp_session,
    get_all_mcp_text,
    get_mcp_text,
    persisted_dataset_id,
    poll_for_dataset_completion,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]

MAX_POLL_ATTEMPTS = 15  # 30 seconds max wait


def _find_qualified_tool_name(search_text: str, tool_name: str) -> str | None:
    """Extract qualified tool name from SearchTools results.

    Looks for **roots-geospatial-location_ToolName** pattern in search results.

    Args:
        search_text: Text output from SearchTools call.
        tool_name: Unqualified tool name to find (e.g., "SearchPlaces").

    Returns:
        Qualified tool name (e.g., "roots-geospatial-location_SearchPlaces"), or None.
    """
    # Look for the specific tool in qualified format
    pattern = rf"\*\*([^*]*_{re.escape(tool_name)})\*\*"
    match = re.search(pattern, search_text)
    if match:
        return match.group(1).strip()

    # Fallback: any tool matching the name
    pattern = rf"\*\*([^*]+_[^*]*{re.escape(tool_name)}[^*]*)\*\*"
    match = re.search(pattern, search_text, re.IGNORECASE)
    if match:
        return match.group(1).strip()

    return None


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures("require_xylem", "require_roots_geospatial_location")
class TestLocationSearchPlacesPersistence:
    """Tests that SearchPlaces results persist through the gateway pipeline."""

    async def test_search_places_persisted_via_gateway(
        self,
        xylem_mcp_url: str,
        xylem_url: str,
        authenticated_client: httpx.AsyncClient,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_external: float,
    ) -> None:
        """SearchPlaces via gateway persists dataset and registers in catalogue.

        Verifies the full persistence pipeline:
        1. Invoke SearchPlaces through gateway
        2. Gateway intercepts DatasetOutput with label="dataset"
        3. Response includes "Result persisted to datastore: {id}"
        4. Dataset appears in Xylem catalogue via REST API
        5. Dataset metadata is correct (status=complete, s3 location, source)
        """
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        dataset_id = None

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_external
        ) as session:
            # Step 1: Discover SearchPlaces tool
            search_result = await session.call_tool(
                name="SearchTools",
                arguments={"query": "search places location", "limit": 10},
            )

            assert not search_result.isError, (
                f"SearchTools failed: {search_result.content}"
            )

            search_text = get_mcp_text(search_result)
            tool_name = _find_qualified_tool_name(search_text, "SearchPlaces")

            if not tool_name:
                pytest.fail(
                    f"SearchPlaces tool not found in gateway. "
                    f"Check roots-geospatial-location server registration. "
                    f"SearchTools returned: {search_text[:300]}"
                )

            # Step 2: Invoke SearchPlaces through gateway
            invoke_result = await session.call_tool(
                name=tool_name,
                arguments={
                    "query_text": "hospitals in Arlington, VA",
                    "output_title": "Arlington Hospitals",
                    "bias_position": [-77.0872, 38.8816],
                    "max_results": 5,
                },
            )

            assert not invoke_result.isError, (
                f"SearchPlaces invocation failed: {invoke_result.content}"
            )

            # Step 3: Extract dataset ID from persistence message
            dataset_id = persisted_dataset_id(invoke_result)
            assert dataset_id is not None, (
                f"SearchPlaces response missing dataset ID. "
                f"Expected 'Result persisted to datastore: {{id}}'. "
                f"Content: {[c[:200] for c in get_all_mcp_text(invoke_result)]}"
            )

            # Step 4: Poll for dataset to appear in workspace listing
            found_id, found_location, elapsed = await poll_for_dataset_completion(
                authenticated_client,
                xylem_url,
                dataset_id,
                workspace_id,
                MAX_POLL_ATTEMPTS,
            )

            if not found_location:
                pytest.fail(
                    f"Dataset {dataset_id} not registered in catalogue "
                    f"after {MAX_POLL_ATTEMPTS * POLL_INTERVAL_SECONDS}s."
                )

        # Step 5: Verify via REST API (outside MCP session)
        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200, (
            f"Dataset {dataset_id} not found via REST API: {meta_response.text}"
        )

        metadata = meta_response.json()
        assert metadata["status"] == "complete", (
            f"Expected status=complete, got {metadata['status']}"
        )
        assert metadata["location"].startswith("s3://"), (
            f"Location should be S3 URI: {metadata['location']}"
        )
        assert metadata["source"] == "roots-geospatial-location"
        assert metadata["current_count"] > 0, (
            f"Expected rows, got current_count={metadata['current_count']}"
        )

        # Cleanup
        await authenticated_client.delete(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures("require_xylem", "require_roots_geospatial_location")
class TestLocationSearchPlacesQueryable:
    """Tests that SearchPlaces results are queryable after persistence."""

    async def test_search_places_data_readable_via_rest(
        self,
        xylem_mcp_url: str,
        xylem_url: str,
        authenticated_client: httpx.AsyncClient,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_external: float,
    ) -> None:
        """SearchPlaces persisted data is readable via Xylem REST API.

        Verifies end-to-end data pipeline:
        1. Invoke SearchPlaces through gateway
        2. Wait for dataset to appear in catalogue
        3. Read dataset data via GET /datasets/{id}/data
        4. Data contains GeoJSON features with expected columns
        5. Feature count matches catalogue current_count
        """
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        dataset_id = None

        # Phase 1: Invoke SearchPlaces and wait for persistence
        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_external
        ) as session:
            search_result = await session.call_tool(
                name="SearchTools",
                arguments={"query": "search places location", "limit": 10},
            )
            tool_name = _find_qualified_tool_name(
                get_mcp_text(search_result), "SearchPlaces"
            )
            if not tool_name:
                pytest.fail(
                    "SearchPlaces tool not found - "
                    "check roots-geospatial-location server registration"
                )

            invoke_result = await session.call_tool(
                name=tool_name,
                arguments={
                    "query_text": "restaurants in Crystal City, VA",
                    "output_title": "Crystal City Restaurants",
                    "bias_position": [-77.0509, 38.8561],
                    "max_results": 10,
                },
            )

            assert not invoke_result.isError, (
                f"SearchPlaces failed: {invoke_result.content}"
            )

            dataset_id = persisted_dataset_id(invoke_result)
            assert dataset_id is not None, "SearchPlaces response missing dataset ID"

            # Wait for catalogue registration
            found_id, found_location, _ = await poll_for_dataset_completion(
                authenticated_client,
                xylem_url,
                dataset_id,
                workspace_id,
                MAX_POLL_ATTEMPTS,
            )

            if not found_location:
                pytest.fail(
                    f"Dataset {dataset_id} not registered in catalogue. "
                    "Gateway did not persist the DatasetOutput."
                )

        # Phase 2: Verify data is readable via REST API
        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200
        expected_count = meta_response.json()["current_count"]

        data_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}/data",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert data_response.status_code == 200, (
            f"Failed to read dataset data: {data_response.text[:300]}"
        )

        response_data = data_response.json()
        assert response_data["is_spatial"] is True, (
            f"Expected spatial dataset, got: {response_data}"
        )

        geojson = response_data["data"]
        assert geojson["type"] == "FeatureCollection", (
            f"Expected GeoJSON FeatureCollection, got: {geojson.get('type')}"
        )

        features = geojson["features"]
        assert len(features) == expected_count, (
            f"Feature count ({len(features)}) does not match "
            f"catalogue current_count ({expected_count})"
        )

        # Verify features have geometry and expected properties
        for feature in features:
            assert feature["type"] == "Feature"
            assert feature["geometry"] is not None, "Feature missing geometry"
            props = feature["properties"]
            assert "place_id" in props or "title" in props, (
                f"Feature missing expected properties: {list(props.keys())}"
            )

        # Cleanup
        await authenticated_client.delete(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures("require_xylem", "require_roots_geospatial_location")
class TestLocationSearchNearbyPersistence:
    """Tests that SearchNearby results persist through the gateway pipeline."""

    async def test_search_nearby_dataset_registered_in_catalogue(
        self,
        xylem_mcp_url: str,
        xylem_url: str,
        authenticated_client: httpx.AsyncClient,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_external: float,
    ) -> None:
        """SearchNearby dataset is registered in Xylem catalogue.

        Uses Pentagon coordinates as the center point with a 2km radius.
        Verifies dataset is persisted with correct metadata.
        """
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        dataset_id = None

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_external
        ) as session:
            # Discover SearchNearby tool
            search_result = await session.call_tool(
                name="SearchTools",
                arguments={"query": "search nearby location", "limit": 10},
            )
            tool_name = _find_qualified_tool_name(
                get_mcp_text(search_result), "SearchNearby"
            )
            if not tool_name:
                pytest.fail(
                    "SearchNearby tool not found - "
                    "check roots-geospatial-location server registration"
                )

            # Invoke SearchNearby near the Pentagon
            invoke_result = await session.call_tool(
                name=tool_name,
                arguments={
                    "longitude": -77.0558,
                    "latitude": 38.8711,
                    "radius_meters": 2000,
                    "output_title": "Pentagon Nearby Places",
                    "max_results": 10,
                },
            )

            assert not invoke_result.isError, (
                f"SearchNearby failed: {invoke_result.content}"
            )

            # Extract dataset ID from persistence message
            dataset_id = persisted_dataset_id(invoke_result)
            assert dataset_id is not None, (
                f"SearchNearby response missing dataset ID. "
                f"Content: {[c[:200] for c in get_all_mcp_text(invoke_result)]}"
            )

            # Poll for dataset registration
            found_id, found_location, elapsed = await poll_for_dataset_completion(
                authenticated_client,
                xylem_url,
                dataset_id,
                workspace_id,
                MAX_POLL_ATTEMPTS,
            )

            if not found_location:
                list_result = await session.call_tool(
                    name="ListWorkspaceDatasets",
                    arguments={},
                )
                pytest.fail(
                    f"SearchNearby dataset {dataset_id} not registered in catalogue "
                    f"after {MAX_POLL_ATTEMPTS * POLL_INTERVAL_SECONDS}s. "
                    f"Current datasets: {get_mcp_text(list_result)[:500]}"
                )

        # Verify via REST API
        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200, (
            f"SearchNearby dataset not found via REST: {meta_response.text}"
        )

        metadata = meta_response.json()
        assert metadata["status"] == "complete"
        assert metadata["location"].startswith("s3://")
        assert metadata["source"] == "roots-geospatial-location"
        assert metadata["current_count"] > 0, (
            f"Expected rows, got current_count={metadata['current_count']}"
        )

        # Cleanup - SearchNearby
        await authenticated_client.delete(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures("require_xylem", "require_roots_geospatial_location")
class TestLocationGeocodePersistence:
    """Tests that Geocode results persist through the gateway pipeline."""

    async def test_geocode_persisted_via_gateway(
        self,
        xylem_mcp_url: str,
        xylem_url: str,
        authenticated_client: httpx.AsyncClient,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_external: float,
    ) -> None:
        """Geocode via gateway persists dataset and registers in catalogue.

        Verifies the full persistence pipeline:
        1. Invoke Geocode through gateway
        2. Gateway intercepts DatasetOutput with label="dataset"
        3. Response includes "Result persisted to datastore: {id}"
        4. Dataset appears in Xylem catalogue via REST API
        5. Dataset metadata is correct (status=complete, s3 location, source)
        """
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        dataset_id = None

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_external
        ) as session:
            # Discover Geocode tool
            search_result = await session.call_tool(
                name="SearchTools",
                arguments={"query": "geocode address location", "limit": 10},
            )

            assert not search_result.isError, (
                f"SearchTools failed: {search_result.content}"
            )

            search_text = get_mcp_text(search_result)
            tool_name = _find_qualified_tool_name(search_text, "Geocode")

            if not tool_name:
                pytest.fail(
                    f"Geocode tool not found in gateway. "
                    f"Check roots-geospatial-location server registration. "
                    f"SearchTools returned: {search_text[:300]}"
                )

            # Invoke Geocode through gateway
            invoke_result = await session.call_tool(
                name=tool_name,
                arguments={
                    "query_text": "Pentagon, Arlington, VA",
                    "output_title": "Pentagon Geocode",
                    "max_results": 3,
                },
            )

            assert not invoke_result.isError, (
                f"Geocode invocation failed: {invoke_result.content}"
            )

            # Extract dataset ID from persistence message
            dataset_id = persisted_dataset_id(invoke_result)
            assert dataset_id is not None, (
                f"Geocode response missing dataset ID. "
                f"Expected 'Result persisted to datastore: {{id}}'. "
                f"Content: {[c[:200] for c in get_all_mcp_text(invoke_result)]}"
            )

            # Poll for dataset to appear in workspace listing
            found_id, found_location, elapsed = await poll_for_dataset_completion(
                authenticated_client,
                xylem_url,
                dataset_id,
                workspace_id,
                MAX_POLL_ATTEMPTS,
            )

            if not found_location:
                list_result = await session.call_tool(
                    name="ListWorkspaceDatasets",
                    arguments={},
                )
                pytest.fail(
                    f"Geocode dataset {dataset_id} not registered in catalogue "
                    f"after {MAX_POLL_ATTEMPTS * POLL_INTERVAL_SECONDS}s. "
                    f"Current datasets: {get_mcp_text(list_result)[:500]}"
                )

        # Verify via REST API
        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200, (
            f"Geocode dataset not found via REST: {meta_response.text}"
        )

        metadata = meta_response.json()
        assert metadata["status"] == "complete"
        assert metadata["location"].startswith("s3://")
        assert metadata["source"] == "roots-geospatial-location"
        assert metadata["current_count"] > 0

        await authenticated_client.delete(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures("require_xylem", "require_roots_geospatial_location")
class TestLocationReverseGeocodePersistence:
    """Tests that ReverseGeocode results persist through the gateway pipeline."""

    async def test_reverse_geocode_persisted_via_gateway(
        self,
        xylem_mcp_url: str,
        xylem_url: str,
        authenticated_client: httpx.AsyncClient,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_external: float,
    ) -> None:
        """ReverseGeocode via gateway persists dataset and registers in catalogue."""
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        dataset_id = None

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_external
        ) as session:
            search_result = await session.call_tool(
                name="SearchTools",
                arguments={"query": "reverse geocode coordinates", "limit": 10},
            )
            search_text = get_mcp_text(search_result)
            tool_name = _find_qualified_tool_name(search_text, "ReverseGeocode")

            if not tool_name:
                pytest.fail(
                    "ReverseGeocode tool not found - "
                    "check roots-geospatial-location server registration"
                )

            invoke_result = await session.call_tool(
                name=tool_name,
                arguments={
                    "longitude": -77.0558,
                    "latitude": 38.8711,
                    "output_title": "Pentagon Reverse Geocode",
                    "max_results": 3,
                },
            )

            assert not invoke_result.isError, (
                f"ReverseGeocode failed: {invoke_result.content}"
            )

            dataset_id = persisted_dataset_id(invoke_result)
            assert dataset_id is not None, (
                f"ReverseGeocode response missing dataset ID. "
                f"Content: {[c[:200] for c in get_all_mcp_text(invoke_result)]}"
            )

            found_id, found_location, elapsed = await poll_for_dataset_completion(
                authenticated_client,
                xylem_url,
                dataset_id,
                workspace_id,
                MAX_POLL_ATTEMPTS,
            )

            if not found_location:
                pytest.fail(
                    f"ReverseGeocode dataset {dataset_id} not registered "
                    f"in catalogue after {MAX_POLL_ATTEMPTS * POLL_INTERVAL_SECONDS}s."
                )

        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200
        metadata = meta_response.json()
        assert metadata["status"] == "complete"
        assert metadata["location"].startswith("s3://")
        assert metadata["source"] == "roots-geospatial-location"
        assert metadata["current_count"] > 0

        await authenticated_client.delete(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures("require_xylem", "require_roots_geospatial_location")
class TestLocationRoutePersistence:
    """Tests that routing tool results persist through the gateway pipeline."""

    async def test_calculate_route_persisted_via_gateway(
        self,
        xylem_mcp_url: str,
        xylem_url: str,
        authenticated_client: httpx.AsyncClient,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_external: float,
    ) -> None:
        """CalculateRoute via gateway persists dataset and registers in catalogue.

        Verifies route geometry (LineString + Point waypoints) is persisted
        and readable via the Xylem REST API.
        """
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        dataset_id = None

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_external
        ) as session:
            search_result = await session.call_tool(
                name="SearchTools",
                arguments={"query": "calculate route directions", "limit": 10},
            )
            search_text = get_mcp_text(search_result)
            tool_name = _find_qualified_tool_name(search_text, "CalculateRoute")

            if not tool_name:
                pytest.fail(
                    "CalculateRoute tool not found - "
                    "check roots-geospatial-location server registration"
                )

            invoke_result = await session.call_tool(
                name=tool_name,
                arguments={
                    "origin_longitude": -77.0365,
                    "origin_latitude": 38.8977,
                    "destination_longitude": -77.009,
                    "destination_latitude": 38.8899,
                    "output_title": "DC Route Persistence Test",
                    "travel_mode": "Car",
                },
            )

            assert not invoke_result.isError, (
                f"CalculateRoute failed: {invoke_result.content}"
            )

            dataset_id = persisted_dataset_id(invoke_result)
            assert dataset_id is not None, (
                f"CalculateRoute response missing dataset ID. "
                f"Content: {[c[:200] for c in get_all_mcp_text(invoke_result)]}"
            )

            found_id, found_location, elapsed = await poll_for_dataset_completion(
                authenticated_client,
                xylem_url,
                dataset_id,
                workspace_id,
                MAX_POLL_ATTEMPTS,
            )

            if not found_location:
                pytest.fail(
                    f"CalculateRoute dataset {dataset_id} not registered "
                    f"in catalogue after {MAX_POLL_ATTEMPTS * POLL_INTERVAL_SECONDS}s."
                )

        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200
        metadata = meta_response.json()
        assert metadata["status"] == "complete"
        assert metadata["location"].startswith("s3://")
        assert metadata["source"] == "roots-geospatial-location"
        assert metadata["current_count"] >= 2, (
            f"Route dataset should have at least 2 rows, "
            f"got {metadata['current_count']}"
        )

        await authenticated_client.delete(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )

    async def test_optimize_waypoints_persisted_via_gateway(
        self,
        xylem_mcp_url: str,
        xylem_url: str,
        authenticated_client: httpx.AsyncClient,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_external: float,
    ) -> None:
        """OptimizeWaypoints via gateway persists dataset with optimized route."""
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        dataset_id = None

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_external
        ) as session:
            search_result = await session.call_tool(
                name="SearchTools",
                arguments={"query": "optimize waypoints route", "limit": 10},
            )
            search_text = get_mcp_text(search_result)
            tool_name = _find_qualified_tool_name(search_text, "OptimizeWaypoints")

            if not tool_name:
                pytest.fail(
                    "OptimizeWaypoints tool not found - "
                    "check roots-geospatial-location server registration"
                )

            invoke_result = await session.call_tool(
                name=tool_name,
                arguments={
                    "origin_longitude": -77.0365,
                    "origin_latitude": 38.8977,
                    "destination_longitude": -77.009,
                    "destination_latitude": 38.8899,
                    "waypoints": [
                        [-77.0353, 38.8895],
                        [-77.0502, 38.8893],
                    ],
                    "output_title": "DC Optimized Route Persistence Test",
                    "travel_mode": "Car",
                },
            )

            assert not invoke_result.isError, (
                f"OptimizeWaypoints failed: {invoke_result.content}"
            )

            dataset_id = persisted_dataset_id(invoke_result)
            assert dataset_id is not None, (
                f"OptimizeWaypoints response missing dataset ID. "
                f"Content: {[c[:200] for c in get_all_mcp_text(invoke_result)]}"
            )

            found_id, found_location, elapsed = await poll_for_dataset_completion(
                authenticated_client,
                xylem_url,
                dataset_id,
                workspace_id,
                MAX_POLL_ATTEMPTS,
            )

            if not found_location:
                pytest.fail(
                    f"OptimizeWaypoints dataset {dataset_id} not registered "
                    f"in catalogue after {MAX_POLL_ATTEMPTS * POLL_INTERVAL_SECONDS}s."
                )

        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200
        metadata = meta_response.json()
        assert metadata["status"] == "complete"
        assert metadata["location"].startswith("s3://")
        assert metadata["source"] == "roots-geospatial-location"
        assert metadata["current_count"] >= 3, (
            f"Optimized route should have at least 3 rows, "
            f"got {metadata['current_count']}"
        )

        await authenticated_client.delete(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
