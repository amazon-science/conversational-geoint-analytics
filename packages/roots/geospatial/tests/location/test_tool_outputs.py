"""Tests for Location tool WorkspaceObject and GeoDataFrame construction.

Verifies that all Location tools produce correct GeoDataFrame structures
and WorkspaceObject responses for gateway registration and downstream
geospatial composition.
"""

import json

import geopandas as gpd
from shapely.geometry import LineString, Point

from fangorn.heartwood.enums import ContentLabels, DataStructure
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.geospatial.location.models.responses import (
    Address,
    GeocodeResult,
    RouteLeg,
    RouteResult,
)

# ============================================================================
# Geocode GeoDataFrame Construction
# ============================================================================


class TestGeocodeDataFrame:
    """Tests for GeoDataFrame construction from geocode results."""

    def test_geodataframe_from_geocode_results(self):
        """Build a GeoDataFrame from GeocodeResult items."""
        results = [
            GeocodeResult(
                longitude=-77.0365,
                latitude=38.8977,
                address=Address(label="White House, Washington, DC"),
                relevance=0.95,
                place_id="place-1",
            ),
            GeocodeResult(
                longitude=-77.009,
                latitude=38.889,
                address=Address(label="Capitol Building, Washington, DC"),
                relevance=0.85,
                place_id="place-2",
            ),
        ]

        gdf = gpd.GeoDataFrame(
            [
                {
                    "address": r.address.label,
                    "relevance": r.relevance,
                    "place_id": r.place_id,
                    "longitude": r.longitude,
                    "latitude": r.latitude,
                }
                for r in results
            ],
            geometry=[Point(r.longitude, r.latitude) for r in results],
            crs="EPSG:4326",
        )

        assert len(gdf) == 2
        assert gdf.crs.to_epsg() == 4326
        assert list(gdf.columns) == [
            "address",
            "relevance",
            "place_id",
            "longitude",
            "latitude",
            "geometry",
        ]
        assert gdf.iloc[0]["address"] == "White House, Washington, DC"
        assert gdf.iloc[0]["relevance"] == 0.95
        assert gdf.iloc[0].geometry.x == -77.0365
        assert gdf.iloc[0].geometry.y == 38.8977

    def test_geodataframe_coordinate_order(self):
        """Verify lon/lat coordinate order in geometry."""
        result = GeocodeResult(
            longitude=-122.4194,
            latitude=37.7749,
            address=Address(label="San Francisco"),
            relevance=0.9,
        )

        gdf = gpd.GeoDataFrame(
            [{"address": result.address.label}],
            geometry=[Point(result.longitude, result.latitude)],
            crs="EPSG:4326",
        )

        # Shapely Point(lon, lat) -> x=lon, y=lat
        assert gdf.iloc[0].geometry.x == -122.4194
        assert gdf.iloc[0].geometry.y == 37.7749


# ============================================================================
# ReverseGeocode GeoDataFrame Construction
# ============================================================================


class TestReverseGeocodeDataFrame:
    """Tests for GeoDataFrame construction from reverse geocode results."""

    def test_geodataframe_from_reverse_geocode_results(self):
        """Build a GeoDataFrame from reverse geocode results."""
        results = [
            GeocodeResult(
                longitude=-77.0365,
                latitude=38.8977,
                address=Address(label="1600 Pennsylvania Ave NW, Washington, DC"),
                relevance=0.99,
                place_id="rev-1",
            ),
        ]

        gdf = gpd.GeoDataFrame(
            [
                {
                    "address": r.address.label,
                    "relevance": r.relevance,
                    "place_id": r.place_id,
                    "longitude": r.longitude,
                    "latitude": r.latitude,
                }
                for r in results
            ],
            geometry=[Point(r.longitude, r.latitude) for r in results],
            crs="EPSG:4326",
        )

        assert len(gdf) == 1
        assert gdf.iloc[0]["address"] == "1600 Pennsylvania Ave NW, Washington, DC"
        assert gdf.iloc[0].geometry.x == -77.0365


# ============================================================================
# CalculateRoute GeoDataFrame Construction
# ============================================================================


class TestRouteDataFrame:
    """Tests for GeoDataFrame construction from route results."""

    def test_geodataframe_with_route_and_waypoints(self):
        """Build multi-row GeoDataFrame with LineString route and Point waypoints."""
        route = RouteResult(
            distance_meters=5200.0,
            duration_seconds=420,
            legs=[
                RouteLeg(
                    distance_meters=3000.0,
                    duration_seconds=240,
                    start_position=[-77.0365, 38.8977],
                    end_position=[-77.02, 38.905],
                ),
                RouteLeg(
                    distance_meters=2200.0,
                    duration_seconds=180,
                    start_position=[-77.02, 38.905],
                    end_position=[-77.009, 38.889],
                ),
            ],
        )
        travel_mode = "Car"

        rows = []
        geometries = []

        # Route LineString
        route_coords = []
        for leg in route.legs:
            if not route_coords:
                route_coords.append(leg.start_position)
            route_coords.append(leg.end_position)

        rows.append({
            "feature_type": "route",
            "distance_meters": route.distance_meters,
            "duration_seconds": route.duration_seconds,
            "travel_mode": travel_mode,
            "leg_index": None,
        })
        geometries.append(LineString(route_coords))

        # Waypoint Points
        for i, leg in enumerate(route.legs):
            rows.append({
                "feature_type": "waypoint",
                "distance_meters": leg.distance_meters,
                "duration_seconds": leg.duration_seconds,
                "travel_mode": travel_mode,
                "leg_index": i,
            })
            geometries.append(Point(leg.end_position))

        gdf = gpd.GeoDataFrame(rows, geometry=geometries, crs="EPSG:4326")

        # Should have 1 route + 2 waypoints = 3 rows
        assert len(gdf) == 3

        # First row is the route LineString
        assert gdf.iloc[0]["feature_type"] == "route"
        assert gdf.iloc[0]["distance_meters"] == 5200.0
        assert gdf.iloc[0]["duration_seconds"] == 420
        assert gdf.iloc[0].geometry.geom_type == "LineString"
        coords = list(gdf.iloc[0].geometry.coords)
        assert len(coords) == 3  # start + 2 endpoints
        assert coords[0] == (-77.0365, 38.8977)

        # Second and third rows are waypoints
        assert gdf.iloc[1]["feature_type"] == "waypoint"
        assert gdf.iloc[1]["leg_index"] == 0
        assert gdf.iloc[1].geometry.geom_type == "Point"
        assert gdf.iloc[1].geometry.x == -77.02

        assert gdf.iloc[2]["feature_type"] == "waypoint"
        assert gdf.iloc[2]["leg_index"] == 1

    def test_geodataframe_fallback_no_legs(self):
        """Route with no legs falls back to direct origin->destination line."""
        origin = [-77.0365, 38.8977]
        destination = [-77.009, 38.889]

        route = RouteResult(distance_meters=0, duration_seconds=0, legs=[])

        route_coords = []
        for leg in route.legs:
            if not route_coords:
                route_coords.append(leg.start_position)
            route_coords.append(leg.end_position)

        if not route_coords:
            route_coords = [origin, destination]

        line = LineString(route_coords)
        assert line.geom_type == "LineString"
        coords = list(line.coords)
        assert len(coords) == 2
        assert coords[0] == (-77.0365, 38.8977)
        assert coords[1] == (-77.009, 38.889)


# ============================================================================
# OptimizeWaypoints GeoDataFrame Construction
# ============================================================================


class TestOptimizeWaypointsDataFrame:
    """Tests for GeoDataFrame construction from optimized waypoint results."""

    def test_geodataframe_with_optimized_route(self):
        """Build multi-row GeoDataFrame with optimized route and stops."""
        origin = [-77.0365, 38.8977]
        destination = [-77.009, 38.889]
        optimized = [
            {"Position": [-77.02, 38.905], "Id": 1},
            {"Position": [-77.015, 38.91], "Id": 0},
        ]
        travel_mode = "Car"
        total_distance = 8500.0
        total_duration = 720.0

        rows = []
        geometries = []

        # Route line
        route_coords = [origin]
        for wp in optimized:
            route_coords.append(wp["Position"])
        route_coords.append(destination)

        rows.append({
            "feature_type": "route",
            "distance_meters": total_distance,
            "duration_seconds": total_duration,
            "travel_mode": travel_mode,
            "stop_order": None,
            "original_index": None,
        })
        geometries.append(LineString(route_coords))

        # Waypoint points
        for i, wp in enumerate(optimized):
            pos = wp.get("Position", [0.0, 0.0])
            original_idx = wp.get("OriginalPosition", wp.get("Id", i))
            rows.append({
                "feature_type": "waypoint",
                "distance_meters": None,
                "duration_seconds": None,
                "travel_mode": travel_mode,
                "stop_order": i + 1,
                "original_index": original_idx,
            })
            geometries.append(Point(pos))

        gdf = gpd.GeoDataFrame(rows, geometry=geometries, crs="EPSG:4326")

        # 1 route + 2 waypoints = 3 rows
        assert len(gdf) == 3

        # Route row
        assert gdf.iloc[0]["feature_type"] == "route"
        assert gdf.iloc[0]["distance_meters"] == 8500.0
        assert gdf.iloc[0].geometry.geom_type == "LineString"
        coords = list(gdf.iloc[0].geometry.coords)
        assert len(coords) == 4  # origin + 2 stops + destination

        # First waypoint
        assert gdf.iloc[1]["feature_type"] == "waypoint"
        assert gdf.iloc[1]["stop_order"] == 1
        assert gdf.iloc[1]["original_index"] == 1
        assert gdf.iloc[1].geometry.geom_type == "Point"

        # Second waypoint
        assert gdf.iloc[2]["stop_order"] == 2
        assert gdf.iloc[2]["original_index"] == 0


# ============================================================================
# WorkspaceObject Response Format
# ============================================================================


class TestWorkspaceObjectResponse:
    """Tests for WorkspaceObject.to_mcp_response format used by Location tools."""

    def test_to_mcp_response_has_dataset_label(self):
        """Verify to_mcp_response includes DATASET content label."""
        output = WorkspaceObject(
            id="tool-call-1",
            workspace_id="ws-1",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://bucket/xylem/ws-1/roots-geospatial-location/tool-call-1.parquet",
            title="Geocode Results",
            description="Geocode: White House",
            size=1,
        )

        response = output.to_mcp_response("Found 1 result")
        assert len(response) == 2

        # Summary for assistant
        assert response[0].annotations.audience == ["assistant"]
        assert "Found 1 result" in response[0].text

        # Metadata with DATASET label for gateway
        assert response[1].annotations.label == ContentLabels.DATASET.value
        assert response[1].annotations.audience == ["user"]

        # Metadata is valid JSON
        parsed = json.loads(response[1].text)
        assert parsed["size"] == 1

    def test_empty_response_no_dataset_label(self):
        """Verify empty_response does NOT include DATASET label."""
        response = WorkspaceObject.empty_response("No results found.")
        assert len(response) == 1
        assert "No results found" in response[0].text
        assert (
            not hasattr(response[0].annotations, "label")
            or getattr(response[0].annotations, "label", None) is None
        )

    def test_error_response_no_dataset_label(self):
        """Verify error_response does NOT include DATASET label."""
        response = WorkspaceObject.error_response("Geocode failed - timeout")
        assert len(response) == 1
        assert "Error:" in response[0].text
        assert (
            not hasattr(response[0].annotations, "label")
            or getattr(response[0].annotations, "label", None) is None
        )


# ============================================================================
# S3 Path Convention for Location Tools
# ============================================================================


class TestLocationS3Paths:
    """Tests for S3 output path convention used by Location tools."""

    def test_output_location_format(self):
        """Verify S3 path follows the standard naming convention."""
        from fangorn.roots.core import DatasetStorage

        storage = DatasetStorage(
            bucket="test-bucket",
            prefix="xylem",
            source_name="roots-geospatial-location",
        )

        location = storage.get_output_location("ws-123", "tc-456")
        assert (
            location
            == "s3://test-bucket/xylem/ws-123/roots-geospatial-location/tc-456.parquet"
        )
