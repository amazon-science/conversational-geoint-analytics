"""Integration tests for Roots Location MCP server tools.

Tests geocoding, reverse geocoding, place search, and routing functionality
against the live Amazon Location Service, through Xylem's passthrough gateway
MCP.

All tools should return DatasetOutput format with S3 persistence. That JSON does
not reach the caller through the gateway: Xylem registers it and returns a
receipt, so each output is checked via its catalogue record
(``fetch_persisted_object``) and deleted after the test.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/roots/location/ -v
"""

from collections.abc import Awaitable, Callable

import httpx
import pytest
from conftest import (
    MCP_TIMEOUT_STANDARD,
    DatasetTracker,
    create_mcp_session,
    fetch_persisted_object,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


@pytest.fixture
async def persisted_output(
    authenticated_client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    tracked_datasets: DatasetTracker,
) -> Callable[[object], Awaitable[dict]]:
    """Fetch a tool output's catalogue record; ``tracked_datasets`` deletes it.

    Returns:
        ``await persisted_output(result)`` -> the ``GET /datasets/{id}`` body of
        the dataset Xylem registered the tool's output under.
    """

    async def _fetch(result) -> dict:
        tracked_datasets.track_output(workspace_id, result)
        return await fetch_persisted_object(
            authenticated_client, xylem_url, workspace_id, result
        )

    return _fetch


def _assert_dataset_output(
    dataset_output: dict,
    workspace_id: str,
    source: str = "roots-geospatial-location",
    min_size: int = 1,
) -> None:
    """Assert that a WorkspaceObject dict has all required fields and values."""
    assert "id" in dataset_output
    assert "workspace_id" in dataset_output
    assert "location" in dataset_output
    assert "provenance" in dataset_output
    assert "size" in dataset_output
    assert "title" in dataset_output
    assert "dimensions" in dataset_output

    assert dataset_output["provenance"]["source"] == source
    assert dataset_output["workspace_id"] == workspace_id
    assert dataset_output["location"].startswith("s3://")
    assert dataset_output["size"] >= min_size
    assert dataset_output["dimensions"]["spatial"]["crs"] == "EPSG:4326"


class TestLocationMcpSession:
    """Tests for Location MCP session initialization."""

    async def test_session_initializes(
        self,
        require_roots_geospatial_location: None,
        roots_location_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """Location MCP session initializes successfully."""
        mcp_url = f"{roots_location_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            assert session is not None


class TestLocationToolDiscovery:
    """Tests for Location tool discovery."""

    async def test_lists_expected_tools(
        self,
        require_roots_geospatial_location: None,
        roots_location_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """Location server lists expected geocoding and routing tools."""
        mcp_url = f"{roots_location_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            tools_result = await session.list_tools()

            assert tools_result.tools, "Location server should expose tools"

            tool_names = {t.name for t in tools_result.tools}
            expected_tools = {
                "Geocode",
                "ReverseGeocode",
                "SearchPlaces",
                "SearchNearby",
                "CalculateRoute",
                "OptimizeWaypoints",
            }
            assert expected_tools.issubset(tool_names), (
                f"Missing tools: {expected_tools - tool_names}"
            )

            # Verify tools have descriptions
            for tool in tools_result.tools:
                assert tool.description, f"Tool {tool.name} should have a description"
                assert tool.inputSchema, f"Tool {tool.name} should have an input schema"


class TestGeocodeTool:
    """Tests for the Geocode tool DatasetOutput format."""

    @pytest.mark.flaky(reruns=2, reruns_delay=5)
    async def test_geocode_returns_dataset_output(
        self,
        require_roots_geospatial_location: None,
        roots_location_url: str,
        workspace_id: str,
        auth_token: str,
        persisted_output: Callable[[object], Awaitable[dict]],
        tracked_datasets: DatasetTracker,
    ) -> None:
        """Geocode returns DatasetOutput JSON with S3 location.

        Verifies the worker produces a two-part response:
        1. Summary text for the assistant
        2. DatasetOutput JSON with id, location, size, extent, crs, source —
           which Xylem registers, so it is read back from the catalogue
        """
        mcp_url = f"{roots_location_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool(
                name="Geocode",
                arguments={
                    "query_text": "White House, Washington DC",
                    "output_title": "White House Geocode",
                    "max_results": 3,
                },
            )
            tracked_datasets.track_output(workspace_id, result)

            assert not result.isError, f"Geocode failed: {result.content}"
            assert len(result.content) >= 2, (
                f"Geocode should return 2 content items "
                f"(summary + receipt), got {len(result.content)}"
            )

            dataset_output = await persisted_output(result)

            _assert_dataset_output(dataset_output, workspace_id)

            # Verify extent (bounding box) is present
            extent = dataset_output["dimensions"]["spatial"].get("extent")
            assert isinstance(extent, list) and len(extent) == 4


class TestReverseGeocodeTool:
    """Tests for the ReverseGeocode tool DatasetOutput format."""

    @pytest.mark.flaky(reruns=2, reruns_delay=5)
    async def test_reverse_geocode_returns_dataset_output(
        self,
        require_roots_geospatial_location: None,
        roots_location_url: str,
        workspace_id: str,
        auth_token: str,
        persisted_output: Callable[[object], Awaitable[dict]],
        tracked_datasets: DatasetTracker,
    ) -> None:
        """ReverseGeocode returns DatasetOutput JSON with S3 location."""
        mcp_url = f"{roots_location_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            # White House coordinates
            result = await session.call_tool(
                name="ReverseGeocode",
                arguments={
                    "longitude": -77.0365,
                    "latitude": 38.8977,
                    "output_title": "Reverse Geocode Test",
                    "max_results": 3,
                },
            )
            tracked_datasets.track_output(workspace_id, result)

            assert not result.isError, f"ReverseGeocode failed: {result.content}"
            assert len(result.content) >= 2, (
                f"ReverseGeocode should return 2 content items, "
                f"got {len(result.content)}"
            )

            dataset_output = await persisted_output(result)

            _assert_dataset_output(dataset_output, workspace_id)


class TestSearchPlacesDatasetOutput:
    """Tests for SearchPlaces and SearchNearby DatasetOutput format."""

    @pytest.mark.flaky(reruns=2, reruns_delay=5)
    async def test_search_places_returns_dataset_output(
        self,
        require_roots_geospatial_location: None,
        roots_location_url: str,
        workspace_id: str,
        auth_token: str,
        persisted_output: Callable[[object], Awaitable[dict]],
        tracked_datasets: DatasetTracker,
    ) -> None:
        """SearchPlaces returns DatasetOutput JSON with required fields."""
        mcp_url = f"{roots_location_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool(
                name="SearchPlaces",
                arguments={
                    "query_text": "hotels in Washington DC",
                    "output_title": "DC Hotels Test",
                    "bias_position": [-77.0369, 38.8977],
                    "max_results": 5,
                },
            )
            tracked_datasets.track_output(workspace_id, result)

            assert not result.isError, f"SearchPlaces failed: {result.content}"
            assert len(result.content) >= 2, (
                f"SearchPlaces should return 2 content items "
                f"(summary + receipt), got {len(result.content)}"
            )

            dataset_output = await persisted_output(result)

            _assert_dataset_output(dataset_output, workspace_id)

            # Verify extent (bounding box)
            extent = dataset_output["dimensions"]["spatial"]["extent"]
            assert isinstance(extent, list) and len(extent) == 4

    @pytest.mark.flaky(reruns=2, reruns_delay=5)
    async def test_search_nearby_returns_dataset_output(
        self,
        require_roots_geospatial_location: None,
        roots_location_url: str,
        workspace_id: str,
        auth_token: str,
        persisted_output: Callable[[object], Awaitable[dict]],
        tracked_datasets: DatasetTracker,
    ) -> None:
        """SearchNearby returns DatasetOutput JSON with required fields."""
        mcp_url = f"{roots_location_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool(
                name="SearchNearby",
                arguments={
                    "longitude": -77.0558,
                    "latitude": 38.8711,
                    "radius_meters": 2000,
                    "output_title": "Pentagon Nearby Test",
                    "max_results": 5,
                },
            )
            tracked_datasets.track_output(workspace_id, result)

            assert not result.isError, f"SearchNearby failed: {result.content}"
            assert len(result.content) >= 2, (
                f"SearchNearby should return 2 content items, got {len(result.content)}"
            )

            dataset_output = await persisted_output(result)

            _assert_dataset_output(dataset_output, workspace_id)


class TestCalculateRouteDatasetOutput:
    """Tests for CalculateRoute DatasetOutput format."""

    @pytest.mark.flaky(reruns=2, reruns_delay=5)
    async def test_calculate_route_returns_dataset_output(
        self,
        require_roots_geospatial_location: None,
        roots_location_url: str,
        workspace_id: str,
        auth_token: str,
        persisted_output: Callable[[object], Awaitable[dict]],
        tracked_datasets: DatasetTracker,
    ) -> None:
        """CalculateRoute returns DatasetOutput JSON with route and waypoints.

        The GeoDataFrame should contain a LineString route row and Point
        waypoint rows for each leg endpoint.
        """
        mcp_url = f"{roots_location_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            # Route from White House to Capitol Building
            result = await session.call_tool(
                name="CalculateRoute",
                arguments={
                    "origin_longitude": -77.0365,
                    "origin_latitude": 38.8977,
                    "destination_longitude": -77.009,
                    "destination_latitude": 38.8899,
                    "output_title": "DC Route Test",
                    "travel_mode": "Car",
                },
            )
            tracked_datasets.track_output(workspace_id, result)

            assert not result.isError, f"CalculateRoute failed: {result.content}"
            assert len(result.content) >= 2, (
                f"CalculateRoute should return 2 content items, "
                f"got {len(result.content)}"
            )

            dataset_output = await persisted_output(result)

            _assert_dataset_output(dataset_output, workspace_id)

            # Route GeoDataFrame has 1 route row + N waypoint rows
            assert dataset_output["size"] >= 2, (
                f"Route dataset should have at least 2 rows "
                f"(route + waypoint), got {dataset_output['size']}"
            )


class TestOptimizeWaypointsDatasetOutput:
    """Tests for OptimizeWaypoints DatasetOutput format."""

    @pytest.mark.flaky(reruns=2, reruns_delay=5)
    async def test_optimize_waypoints_returns_dataset_output(
        self,
        require_roots_geospatial_location: None,
        roots_location_url: str,
        workspace_id: str,
        auth_token: str,
        persisted_output: Callable[[object], Awaitable[dict]],
        tracked_datasets: DatasetTracker,
    ) -> None:
        """OptimizeWaypoints returns DatasetOutput JSON with optimized route.

        The GeoDataFrame should contain a LineString route row and Point
        waypoint rows for each optimized stop.
        """
        mcp_url = f"{roots_location_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            # Optimize route through 3 DC landmarks
            result = await session.call_tool(
                name="OptimizeWaypoints",
                arguments={
                    "origin_longitude": -77.0365,
                    "origin_latitude": 38.8977,
                    "destination_longitude": -77.009,
                    "destination_latitude": 38.8899,
                    "waypoints": [
                        [-77.0353, 38.8895],  # Washington Monument
                        [-77.0502, 38.8893],  # Lincoln Memorial
                    ],
                    "output_title": "DC Optimized Route Test",
                    "travel_mode": "Car",
                },
            )
            tracked_datasets.track_output(workspace_id, result)

            assert not result.isError, f"OptimizeWaypoints failed: {result.content}"
            assert len(result.content) >= 2, (
                f"OptimizeWaypoints should return 2 content items, "
                f"got {len(result.content)}"
            )

            dataset_output = await persisted_output(result)

            _assert_dataset_output(dataset_output, workspace_id)

            # Optimized route has 1 route row + N waypoint rows
            assert dataset_output["size"] >= 3, (
                f"Optimized route should have at least 3 rows "
                f"(route + 2 waypoints), got {dataset_output['size']}"
            )
