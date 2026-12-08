"""Tests for shared geometry utilities.

Tests the coordinate transformation and geometry operations in fangorn.roots.core.geometry.
All tests verify that [longitude, latitude] order is maintained.
"""

import pandas as pd
import pytest
from shapely import wkt
from shapely.geometry import Point, Polygon

from fangorn.roots.core.geometry import (
    MERCATOR_MAX_LATITUDE,
    WEB_MERCATOR,
    WEB_MERCATOR_SRID,
    WGS84,
    WGS84_SRID,
    bounds_to_polygon,
    buffer_meters,
    clamp_to_mercator_latitude,
    geometry_bounds,
    is_web_mercator,
    resolve_feature_id,
    safe_geoseries_from_wkt,
    transform_crs,
    validate_coordinates,
)

# ============================================================================
# CRS Transformation Tests
# ============================================================================


class TestTransformCRS:
    """Tests for CRS transformation."""

    def test_transform_point_to_web_mercator(self):
        """Test transforming a point from WGS84 to Web Mercator."""
        # San Francisco: lon=-122.4, lat=37.8
        point = Point(-122.4, 37.8)
        projected = transform_crs(point, WEB_MERCATOR, WGS84)

        # Web Mercator coordinates should be large numbers
        assert abs(projected.x) > 10000000  # ~13.6 million
        assert abs(projected.y) > 4000000  # ~4.5 million

    def test_transform_point_back_to_wgs84(self):
        """Test round-trip transformation preserves coordinates."""
        original = Point(-122.4, 37.8)

        # Transform to Web Mercator and back
        projected = transform_crs(original, WEB_MERCATOR, WGS84)
        restored = transform_crs(projected, WGS84, WEB_MERCATOR)

        # Should be very close to original
        assert abs(restored.x - original.x) < 0.0001
        assert abs(restored.y - original.y) < 0.0001

    def test_transform_same_crs_returns_same(self):
        """Test transforming to same CRS returns geometry unchanged."""
        point = Point(-122.4, 37.8)
        result = transform_crs(point, WGS84, WGS84)

        assert result.x == point.x
        assert result.y == point.y

    def test_transform_polygon(self):
        """Test transforming a polygon."""
        polygon = Polygon([
            (-122.5, 37.7),
            (-122.5, 37.9),
            (-122.3, 37.9),
            (-122.3, 37.7),
            (-122.5, 37.7),
        ])
        projected = transform_crs(polygon, WEB_MERCATOR, WGS84)

        assert projected.geom_type == "Polygon"
        assert projected.is_valid

    def test_transform_maintains_lon_lat_order(self):
        """Test that transformation maintains [lon, lat] order."""
        # Point at lon=-122, lat=37
        point = Point(-122.0, 37.0)
        projected = transform_crs(point, WEB_MERCATOR, WGS84)
        restored = transform_crs(projected, WGS84, WEB_MERCATOR)

        # x should be longitude (negative for western hemisphere)
        assert restored.x < 0
        # y should be latitude (positive for northern hemisphere)
        assert restored.y > 0


# ============================================================================
# Buffer Tests
# ============================================================================


class TestBufferMeters:
    """Tests for meter-based buffering."""

    def test_buffer_point(self):
        """Test buffering a point creates a polygon."""
        point = Point(-122.4, 37.8)
        buffered = buffer_meters(point, 1000)  # 1km buffer

        assert buffered.geom_type == "Polygon"
        assert buffered.is_valid
        # Buffered area should be larger than a point
        assert buffered.area > 0

    def test_buffer_zero_returns_original(self):
        """Test zero buffer returns original geometry."""
        point = Point(-122.4, 37.8)
        result = buffer_meters(point, 0)

        assert result.x == point.x
        assert result.y == point.y

    def test_buffer_negative_returns_original(self):
        """Test negative buffer returns original geometry."""
        point = Point(-122.4, 37.8)
        result = buffer_meters(point, -100)

        assert result.x == point.x
        assert result.y == point.y

    def test_buffer_contains_original(self):
        """Test buffered geometry contains the original."""
        point = Point(-122.4, 37.8)
        buffered = buffer_meters(point, 1000)

        assert buffered.contains(point)


# ============================================================================
# Coordinate Validation Tests
# ============================================================================


class TestValidateCoordinates:
    """Tests for coordinate validation."""

    def test_valid_coordinates(self):
        """Test valid coordinates return True."""
        assert validate_coordinates(-122.4, 37.8) is True
        assert validate_coordinates(0, 0) is True
        assert validate_coordinates(-180, -90) is True
        assert validate_coordinates(180, 90) is True

    def test_invalid_longitude(self):
        """Test invalid longitude returns False."""
        assert validate_coordinates(-181, 37.8) is False
        assert validate_coordinates(181, 37.8) is False

    def test_invalid_latitude(self):
        """Test invalid latitude returns False."""
        assert validate_coordinates(-122.4, -91) is False
        assert validate_coordinates(-122.4, 91) is False

    def test_boundary_values(self):
        """Test boundary values are valid."""
        assert validate_coordinates(-180, 0) is True
        assert validate_coordinates(180, 0) is True
        assert validate_coordinates(0, -90) is True
        assert validate_coordinates(0, 90) is True


# ============================================================================
# Bounds Tests
# ============================================================================


class TestGeometryBounds:
    """Tests for geometry bounds extraction."""

    def test_point_bounds(self):
        """Test bounds of a point."""
        point = Point(-122.4, 37.8)
        bounds = geometry_bounds(point)

        assert bounds == (-122.4, 37.8, -122.4, 37.8)

    def test_polygon_bounds(self):
        """Test bounds of a polygon."""
        polygon = Polygon([
            (-122.5, 37.7),
            (-122.5, 37.9),
            (-122.3, 37.9),
            (-122.3, 37.7),
            (-122.5, 37.7),
        ])
        bounds = geometry_bounds(polygon)

        assert bounds == (-122.5, 37.7, -122.3, 37.9)


class TestBoundsToPolygon:
    """Tests for creating polygon from bounds."""

    def test_bounds_to_polygon(self):
        """Test creating polygon from bounds."""
        polygon = bounds_to_polygon(-122.5, 37.7, -122.3, 37.9)

        assert polygon.geom_type == "Polygon"
        assert polygon.is_valid
        assert polygon.bounds == (-122.5, 37.7, -122.3, 37.9)

    def test_bounds_to_polygon_area(self):
        """Test polygon has correct area."""
        polygon = bounds_to_polygon(0, 0, 1, 1)

        # Area should be 1 square degree
        assert abs(polygon.area - 1.0) < 0.0001


# ============================================================================
# bbox_to_wkt Tests
# ============================================================================


class TestBboxToWkt:
    """Tests for bbox_to_wkt helper."""

    def test_bbox_to_wkt_basic(self):
        from fangorn.roots.core.geometry import bbox_to_wkt

        wkt = bbox_to_wkt([-122.5, 37.5, -121.5, 38.5])
        assert wkt.startswith("POLYGON")
        assert "-122.5" in wkt
        assert "37.5" in wkt

    def test_bbox_to_wkt_is_valid_polygon(self):
        from shapely import wkt as shapely_wkt

        from fangorn.roots.core.geometry import bbox_to_wkt

        wkt = bbox_to_wkt([0, 0, 1, 1])
        geom = shapely_wkt.loads(wkt)
        assert geom.is_valid
        assert geom.geom_type == "Polygon"


# ============================================================================
# point_radius_to_wkt Tests
# ============================================================================


class TestPointRadiusToWkt:
    """Tests for point_radius_to_wkt helper."""

    def test_point_radius_to_wkt_basic(self):
        from fangorn.roots.core.geometry import point_radius_to_wkt

        wkt = point_radius_to_wkt(-122.4, 37.8, 1000)
        assert wkt.startswith("POLYGON")

    def test_point_radius_to_wkt_is_valid(self):
        from shapely import wkt as shapely_wkt

        from fangorn.roots.core.geometry import point_radius_to_wkt

        wkt = point_radius_to_wkt(-77.0, 38.9, 5000)
        geom = shapely_wkt.loads(wkt)
        assert geom.is_valid
        assert geom.geom_type == "Polygon"

    def test_point_radius_to_wkt_contains_center(self):
        from shapely import wkt as shapely_wkt

        from fangorn.roots.core.geometry import point_radius_to_wkt

        wkt = point_radius_to_wkt(-77.0, 38.9, 1000)
        geom = shapely_wkt.loads(wkt)
        assert geom.contains(Point(-77.0, 38.9))


class TestSafeGeoSeriesFromWkt:
    """WKT parsing that tolerates empty/invalid cells.

    Regression: one empty-string geometry cell made gpd.GeoSeries.from_wkt
    raise GEOSException 'ParseException: Unknown type: \\'\\'', which aborted
    the dataset read and failed every downstream spatial tool (Distance,
    Buffer, …) over the whole dataset.
    """

    def test_empty_string_cell_does_not_raise(self):
        series = pd.Series(["POINT (1 2)", "", "POINT (3 4)"])
        result = safe_geoseries_from_wkt(series)
        assert len(result) == 3
        # Valid rows parse; the empty cell becomes a null geometry, not a crash.
        assert result.iloc[0].equals(Point(1, 2))
        assert result.iloc[1] is None or result.isna().iloc[1]
        assert result.iloc[2].equals(Point(3, 4))

    def test_whitespace_and_none_cells_become_null(self):
        series = pd.Series(["   ", None, "POINT (5 6)"])
        result = safe_geoseries_from_wkt(series)
        assert result.isna().iloc[0]
        assert result.isna().iloc[1]
        assert result.iloc[2].equals(Point(5, 6))

    def test_invalid_wkt_becomes_null_not_raise(self):
        series = pd.Series(["POINT (1 2)", "NOT WKT AT ALL"])
        result = safe_geoseries_from_wkt(series)
        assert result.iloc[0].equals(Point(1, 2))
        assert result.isna().iloc[1]

    def test_all_valid_preserved_with_crs(self):
        series = pd.Series(["POINT (1 2)", "POINT (3 4)"])
        result = safe_geoseries_from_wkt(series, crs=WGS84)
        assert result.crs == WGS84
        assert not result.isna().any()


class TestResolveFeatureId:
    """Mirrors the UI resolveFeatureId resolution order."""

    def test_prefers_top_level_id(self):
        feat = {"id": "top", "properties": {"id": "prop"}}
        assert resolve_feature_id(feat) == "top"

    def test_falls_back_to_properties_id(self):
        assert resolve_feature_id({"properties": {"id": 42}}) == "42"

    def test_returns_none_when_unidentified(self):
        assert resolve_feature_id({"properties": {"name": "x"}}) is None
        assert resolve_feature_id({}) is None
        assert resolve_feature_id(None) is None

    def test_ignores_empty_ids(self):
        # Empty top-level id should not shadow a real properties.id.
        assert resolve_feature_id({"id": "", "properties": {"id": "real"}}) == "real"


class TestCRSConstants:
    """Each CRS code is stated once, and its name derived from it."""

    def test_the_names_are_derived_from_the_codes(self):
        assert WGS84 == f"EPSG:{WGS84_SRID}"
        assert WEB_MERCATOR == f"EPSG:{WEB_MERCATOR_SRID}"

    def test_the_codes_are_ints_callers_can_interpolate(self):
        assert WGS84_SRID == 4326
        assert WEB_MERCATOR_SRID == 3857


class TestIsWebMercator:
    """Several codes mean Web Mercator, in several spellings.

    Anything that has to know whether a projection breaks at the poles asks
    this, so the OGC filter clamp and the ESRI wkid resolver read one answer
    rather than keeping two lists that disagree.
    """

    @pytest.mark.parametrize(
        "crs",
        [
            3857,
            900913,
            102100,
            "EPSG:3857",
            "epsg:900913",
            "urn:ogc:def:crs:EPSG::3857",
            "urn:x-ogc:def:crs:EPSG:102113",
        ],
    )
    def test_the_mercator_spellings_are_recognised(self, crs):
        assert is_web_mercator(crs) is True

    @pytest.mark.parametrize(
        "crs", [4326, 4269, 32632, "EPSG:4326", "urn:ogc:def:crs:EPSG::4326", "CRS84"]
    )
    def test_everything_else_is_not(self, crs):
        assert is_web_mercator(crs) is False


class TestClampToMercatorLatitude:
    """A geometry reaching the poles is unprojectable in Web Mercator.

    The SDK's default location is the whole world, +-90 lat, so a service whose
    native CRS is 3857 rejects it outright. Latitudes are clamped to the
    Mercator limit so the common whole-world request still succeeds.
    """

    WORLD = "POLYGON((-180 -90, 180 -90, 180 90, -180 90, -180 -90))"

    def test_only_the_latitudes_move_and_only_to_the_limit(self):
        """Bounds, not substrings: "180" is a substring of "-180", so a
        substring check never tested the eastern edge at all."""
        clamped = wkt.loads(clamp_to_mercator_latitude(self.WORLD))

        assert clamped.bounds == pytest.approx(
            (-180.0, -MERCATOR_MAX_LATITUDE, 180.0, MERCATOR_MAX_LATITUDE), abs=1e-6
        )

    def test_a_geometry_already_inside_the_limit_is_returned_verbatim(self):
        conus = "POLYGON((-125 24, -66 24, -66 50, -125 50, -125 24))"

        assert clamp_to_mercator_latitude(conus) == conus

    def test_a_point_is_untouched(self):
        assert clamp_to_mercator_latitude("POINT(-122 37)") == "POINT(-122 37)"

    @pytest.mark.parametrize("garbage", ["NOT WKT", "", "POLYGON((", "1 2 3"])
    def test_unparseable_geometry_passes_through(self, garbage):
        """The service's own error beats one invented here."""
        assert clamp_to_mercator_latitude(garbage) == garbage

    def test_only_the_offending_pole_moves(self):
        """A geometry over one pole keeps its valid edge."""
        over_north = "POLYGON((-10 80, 10 80, 10 90, -10 90, -10 80))"

        clamped = wkt.loads(clamp_to_mercator_latitude(over_north))

        assert clamped.bounds == pytest.approx(
            (-10.0, 80.0, 10.0, MERCATOR_MAX_LATITUDE), abs=1e-6
        )
