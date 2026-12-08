"""Tests for ESRI geometry utilities.

Tests coordinate transformation and geometry conversion functions
used by ESRI ArcGIS services. These now use the shared geometry
utilities from fangorn.roots.core.geometry.
"""

from unittest.mock import Mock, patch

import pytest
from geojson_pydantic import (
    LineString,
    MultiLineString,
    Point,
    Polygon,
)

from fangorn.roots.geospatial.esri.clients import ArcGISHTTPClient
from fangorn.roots.geospatial.esri.services.query import EsriQueryService

# Create a service instance for testing
mock_client = Mock(spec=ArcGISHTTPClient)
service = EsriQueryService(arcgis_client=mock_client)
convert_coordinates = service._convert_coordinates
convert_polygon = service._convert_polygon
generate_geometry = service._generate_geometry
transform_bbox = service._transform_bbox


class TestConvertPolygon:
    """Tests for polygon conversion from ESRI to GeoJSON format."""

    def test_convert_polygon_3857(self):
        """Test converting a polygon from Web Mercator (3857) to WGS84."""
        # Web Mercator coordinates for a small polygon near San Francisco
        esri_geometry = {
            "rings": [
                [
                    [-13627665.27, 4547675.35],
                    [-13627665.27, 4548675.35],
                    [-13626665.27, 4548675.35],
                    [-13626665.27, 4547675.35],
                    [-13627665.27, 4547675.35],
                ]
            ]
        }

        result = convert_polygon(esri_geometry, 3857)

        assert isinstance(result, Polygon)
        # Verify coordinates are in valid WGS84 range
        for ring in result.coordinates:
            for coord in ring:
                lon, lat = coord[0], coord[1]
                assert -180 <= lon <= 180, f"Invalid longitude: {lon}"
                assert -90 <= lat <= 90, f"Invalid latitude: {lat}"

    def test_convert_polygon_3310(self):
        """Test converting a polygon from California Albers (3310) to WGS84."""
        # California Albers coordinates for a small polygon
        esri_geometry = {
            "rings": [
                [
                    [-200000, -100000],
                    [-200000, -99000],
                    [-199000, -99000],
                    [-199000, -100000],
                    [-200000, -100000],
                ]
            ]
        }

        result = convert_polygon(esri_geometry, 3310)

        assert isinstance(result, Polygon)
        # Verify coordinates are in valid WGS84 range
        for ring in result.coordinates:
            for coord in ring:
                lon, lat = coord[0], coord[1]
                assert -180 <= lon <= 180, f"Invalid longitude: {lon}"
                assert -90 <= lat <= 90, f"Invalid latitude: {lat}"

    def test_convert_polygon_unsupported_srs(self):
        """Test that unsupported spatial reference raises ValueError."""
        esri_geometry = {"rings": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}

        with pytest.raises(ValueError, match="Unsupported spatial reference: 9999"):
            convert_polygon(esri_geometry, 9999)


class TestConvertCoordinates:
    """Tests for coordinate conversion from Web Mercator to WGS84."""

    def test_convert_coordinates_success(self):
        """Test successful coordinate conversion from Web Mercator to WGS84."""
        # Web Mercator coordinates for San Francisco area
        coords = [(-13627665.27, 4547675.35), (-13626665.27, 4548675.35)]

        result = convert_coordinates(coords)

        assert len(result) == 2
        # Verify coordinates are in valid WGS84 range
        for lon, lat in result:
            assert -180 <= lon <= 180, f"Invalid longitude: {lon}"
            assert -90 <= lat <= 90, f"Invalid latitude: {lat}"
        # Verify approximate location (San Francisco area)
        assert -123 < result[0][0] < -122  # Longitude
        assert 37 < result[0][1] < 38  # Latitude

    def test_convert_coordinates_invalid_range(self):
        """Test that invalid coordinates after transformation raise ValueError."""
        # Coordinates that would result in invalid WGS84 values
        # Using extreme Web Mercator values that exceed valid lat/lon
        coords = [(float("inf"), float("inf"))]

        with pytest.raises(ValueError, match="Invalid coordinates"):
            convert_coordinates(coords)


class TestTransformBbox:
    """Tests for bounding box transformation."""

    def test_transform_bbox_3857(self):
        """Test transforming bbox from WGS84 to Web Mercator (3857)."""
        # WGS84 bbox [minLon, minLat, maxLon, maxLat]
        bbox = [-122.5, 37.5, -122.0, 38.0]

        result = transform_bbox(bbox, 3857)

        # Result should be a comma-separated string of Web Mercator coordinates
        parts = result.split(",")
        assert len(parts) == 4
        # Web Mercator values should be much larger than WGS84
        minX, minY, maxX, maxY = [float(p) for p in parts]
        assert minX < -13000000  # Web Mercator X for -122.5 lon
        assert maxX > minX
        assert maxY > minY

    def test_transform_bbox_3310(self):
        """Test transforming bbox from WGS84 to California Albers (3310)."""
        # WGS84 bbox for California area
        bbox = [-122.5, 37.5, -122.0, 38.0]

        result = transform_bbox(bbox, 3310)

        # Result should be a comma-separated string
        parts = result.split(",")
        assert len(parts) == 4
        minX, minY, maxX, maxY = [float(p) for p in parts]
        assert maxX > minX
        assert maxY > minY

    def test_transform_bbox_default(self):
        """Test that non-projected CRS returns bbox as-is."""
        bbox = [0, 1, 2, 3]

        result = transform_bbox(bbox, 4326)

        assert result == "0,1,2,3"


class TestGenerateGeometry:
    """Tests for ESRI geometry to GeoJSON conversion."""

    def test_generate_geometry_point(self):
        """Test converting ESRI point to GeoJSON Point."""
        geometry = {"x": 10.0, "y": 20.0}

        result = generate_geometry(geometry, 4326)

        assert isinstance(result, Point)
        coords = [result.coordinates[0], result.coordinates[1]]
        assert coords == [10.0, 20.0]

    def test_generate_geometry_linestring_3857(self):
        """ESRI paths in Web Mercator transform to WGS84 coordinates."""
        # ~111km east of origin in Web Mercator meters
        geometry = {"paths": [[[0, 0], [111319.49, 0]]]}

        result = generate_geometry(geometry, 3857)

        assert isinstance(result, LineString)
        coords = [list(c) for c in result.coordinates]
        assert coords[0] == [0, 0]
        assert abs(coords[1][0] - 1.0) < 0.01  # ≈1° longitude
        assert abs(coords[1][1]) < 0.01

    def test_generate_geometry_linestring_other_srs(self):
        """Test converting ESRI paths to GeoJSON LineString without transformation."""
        geometry = {"paths": [[[0, 0], [1, 1]]]}

        result = generate_geometry(geometry, 4326)

        assert isinstance(result, LineString)
        coords_as_lists = [[coord[0], coord[1]] for coord in result.coordinates]
        assert coords_as_lists == [[0, 0], [1, 1]]

    def test_generate_geometry_multilinestring_3857(self):
        """ESRI multi-paths in Web Mercator become a transformed MultiLineString."""
        geometry = {
            "paths": [
                [[0, 0], [111319.49, 0]],
                [[222638.98, 0], [333958.47, 0]],
            ]
        }

        result = generate_geometry(geometry, 3857)

        assert isinstance(result, MultiLineString)
        assert len(result.coordinates) == 2
        # Second path starts ≈2° east
        assert abs(result.coordinates[1][0][0] - 2.0) < 0.01

    def test_generate_geometry_polygon_4326(self):
        """Test converting ESRI rings to GeoJSON Polygon without transformation."""
        geometry = {"rings": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}

        result = generate_geometry(geometry, 4326)

        assert isinstance(result, Polygon)
        coords_as_lists = [
            [[coord[0], coord[1]] for coord in ring] for ring in result.coordinates
        ]
        assert coords_as_lists == [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]

    @patch.object(EsriQueryService, "_convert_polygon")
    def test_generate_geometry_polygon_other_srs(self, mock_convert):
        """Test converting ESRI rings to GeoJSON Polygon with transformation."""
        mock_polygon = Polygon(
            type="Polygon", coordinates=[[[0, 0], [1, 1], [0, 1], [0, 0]]]
        )
        mock_convert.return_value = mock_polygon

        geometry = {"rings": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}
        result = generate_geometry(geometry, 3857)

        assert result == mock_polygon
        mock_convert.assert_called_once_with(geometry, 3857)

    def test_generate_geometry_unknown_type(self):
        """Test that unknown geometry type raises ValueError."""
        geometry = {"unknown": "type"}

        with pytest.raises(ValueError, match="Unknown geometry type"):
            generate_geometry(geometry, 4326)


class TestNAD83SpatialReference:
    """EPSG:4269 (NAD83) is what US federal ArcGIS services (SPC, NWS)
    return. It was previously rejected with "Unsupported spatial reference:
    4269", killing every query against those services regardless of what
    the caller sent. NAD83 coordinates are within centimeters of WGS84, so
    the transform is effectively identity — the point is it must not raise."""

    def test_polygon_rings_in_4269(self):
        geometry = {
            "rings": [
                [
                    [-81.0, 25.0],
                    [-66.0, 25.0],
                    [-66.0, 47.0],
                    [-81.0, 47.0],
                    [-81.0, 25.0],
                ]
            ]
        }
        result = generate_geometry(geometry, 4269)
        assert isinstance(result, Polygon)
        lon, lat = result.coordinates[0][0][0], result.coordinates[0][0][1]
        assert abs(lon - (-81.0)) < 0.001
        assert abs(lat - 25.0) < 0.001

    def test_point_in_4269(self):
        result = generate_geometry({"x": -71.06, "y": 42.36}, 4269)
        assert isinstance(result, Point)
        assert abs(result.coordinates[0] - (-71.06)) < 0.001
        assert abs(result.coordinates[1] - 42.36) < 0.001

    def test_paths_in_4269(self):
        result = generate_geometry({"paths": [[[-71.0, 42.0], [-70.0, 41.0]]]}, 4269)
        assert isinstance(result, LineString)
        assert abs(result.coordinates[0][0] - (-71.0)) < 0.001

    def test_state_plane_feet_still_transforms(self):
        """A projected CRS pyproj knows (e.g. EPSG:2263, NY state plane)
        resolves and transforms rather than raising."""
        # ~Manhattan in NY state plane (US survey feet)
        result = generate_geometry({"x": 987000.0, "y": 212000.0}, 2263)
        assert isinstance(result, Point)
        assert -75 < result.coordinates[0] < -73
        assert 40 < result.coordinates[1] < 42

    def test_unknown_wkid_still_raises(self):
        geometry = {"rings": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]]}
        with pytest.raises(ValueError, match="Unsupported spatial reference"):
            generate_geometry(geometry, 999999)
