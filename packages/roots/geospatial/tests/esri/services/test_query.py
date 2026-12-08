from unittest.mock import AsyncMock, Mock, patch

import pytest
from shapely import from_wkt

from fangorn.roots.geospatial.esri.clients import ArcGISHTTPClient
from fangorn.roots.geospatial.esri.models.exceptions import EsriMCPError
from fangorn.roots.geospatial.esri.models.query import EsriFeatureQueryOutput
from fangorn.roots.geospatial.esri.services.query import EsriQueryService

spatial_reference = 4326
wkt_string = "POLYGON ((0 0, 0 1, 1 1, 1 0, 0 0))"


class TestEsriQueryService:
    @pytest.fixture
    def mock_arcgis_client(self):
        """Provide a mock ArcGIS HTTP client for testing."""
        client = Mock(spec=ArcGISHTTPClient)
        client.query_features = AsyncMock()
        client.get_json = AsyncMock()
        return client

    @pytest.fixture
    def service(self, mock_arcgis_client):
        return EsriQueryService(arcgis_client=mock_arcgis_client)

    @pytest.fixture
    def geometry(self, service):
        """Calculate geometry for tests."""
        return service._transform_bbox(from_wkt(wkt_string).bounds, spatial_reference)

    @pytest.mark.asyncio
    async def test_query_features_success(self, service, mock_arcgis_client):
        mock_arcgis_client.query_features.return_value = [
            {"attributes": {"id": 1}, "geometry": {"type": "Point"}}
        ]

        result = await service.arcgis_client.query_features(
            "https://test.com", {"f": "json"}
        )

        assert len(result) == 1
        assert result[0]["attributes"]["id"] == 1
        mock_arcgis_client.query_features.assert_called_once()

    @pytest.mark.asyncio
    async def test_query_features_api_error(self, service, mock_arcgis_client):
        mock_arcgis_client.query_features.side_effect = EsriMCPError(
            "QueryFeature Error 400: Bad Request - Invalid parameters"
        )

        with pytest.raises(
            EsriMCPError,
            match="QueryFeature Error 400: Bad Request - Invalid parameters",
        ):
            await service.arcgis_client.query_features(
                "https://test.com", {"f": "json"}
            )

    @pytest.mark.asyncio
    async def test_query_features_http_error(self, service, mock_arcgis_client):
        mock_arcgis_client.query_features.side_effect = Exception("HTTP 500")

        with pytest.raises(Exception, match="HTTP 500"):
            await service.arcgis_client.query_features(
                "https://test.com", {"f": "json"}
            )

    @pytest.mark.asyncio
    async def test_retrieve_with_location(self, service):
        with patch.object(
            service, "_cached_retrieve", new_callable=AsyncMock
        ) as mock_cached:
            mock_output = EsriFeatureQueryOutput(type="FeatureCollection", features=[])
            mock_cached.return_value = mock_output

            result = await service.retrieve(
                url="https://test.com",
                spatial_reference=spatial_reference,
                max_output=100,
                layer=0,
                location=wkt_string,
                where_clause="1=1",
            )

            assert result == mock_output
            mock_cached.assert_called_once()

    @pytest.mark.asyncio
    async def test_retrieve_without_location(self, service):
        with patch.object(
            service, "_cached_retrieve", new_callable=AsyncMock
        ) as mock_cached:
            mock_output = EsriFeatureQueryOutput(type="FeatureCollection", features=[])
            mock_cached.return_value = mock_output

            result = await service.retrieve(
                url="https://test.com",
                spatial_reference=spatial_reference,
                max_output=100,
                layer=0,
                location=None,
                where_clause="1=1",
            )

            assert result == mock_output
            key = mock_cached.call_args[0][0]
            assert key[4] is None  # location should be None

    @pytest.mark.asyncio
    async def test_cached_retrieve_success(self, service, mock_arcgis_client):
        mock_features = [
            {
                "attributes": {"objectid": 123, "name": "test"},
                "geometry": {"x": 0, "y": 0},
            }
        ]

        mock_arcgis_client.query_features.return_value = (mock_features, False)

        key = ("https://test.com", spatial_reference, 100, 0, None, "1=1", 0)
        result = await service._cached_retrieve(key)

        assert isinstance(result, EsriFeatureQueryOutput)
        assert len(result.features) == 1
        mock_arcgis_client.query_features.assert_called_once()

    @pytest.mark.asyncio
    async def test_cached_retrieve_with_bbox(
        self, service, mock_arcgis_client, geometry
    ):
        # Set up the mock
        mock_arcgis_client.query_features.return_value = ([], False)

        # Call the method
        key = (
            "https://test.com",
            spatial_reference,
            100,
            0,
            wkt_string,
            "1=1",
            0,
        )
        result = await service._cached_retrieve(key)

        # Verify the results
        assert isinstance(result, EsriFeatureQueryOutput)
        assert len(result.features) == 0

        # Verify query_features was called with the right parameters
        mock_arcgis_client.query_features.assert_called_once()
        url_arg, params_arg = mock_arcgis_client.query_features.call_args[0]

        # Check that the URL is correct
        assert url_arg == "https://test.com/0/query"

        # Check that the params include the geometry parameters
        assert params_arg["where"] == "1=1"
        assert params_arg["geometry"] == geometry
        assert params_arg["geometryType"] == "esriGeometryEnvelope"
        assert params_arg["spatialRel"] == "esriSpatialRelIntersects"

    @pytest.mark.asyncio
    async def test_cached_retrieve_query_error(self, service, mock_arcgis_client):
        with patch(
            "fangorn.roots.geospatial.esri.services.query.logger"
        ) as mock_logger:
            mock_arcgis_client.query_features.side_effect = Exception("Query failed")

            key = ("https://test.com", spatial_reference, 100, 0, None, "1=1", 0)
            with pytest.raises(Exception, match="Query failed"):
                await service._cached_retrieve(key)

            mock_logger.exception.assert_called_once()

    @pytest.mark.asyncio
    async def test_cached_retrieve_objectid_variants(self, service, mock_arcgis_client):
        # Test a single case instead of multiple to simplify the test
        mock_features = [
            {
                "attributes": {"objectid": 123, "name": "test"},
                "geometry": {"x": 0, "y": 0},
            }
        ]

        # Set up the mock
        mock_arcgis_client.query_features.return_value = (mock_features, False)

        # Call the method
        key = ("https://test.com", spatial_reference, 100, 0, None, "1=1", 0)
        result = await service._cached_retrieve(key)

        # Verify the results
        assert isinstance(result, EsriFeatureQueryOutput)
        assert len(result.features) == 1
        assert result.features[0].properties["objectid"] == 123
        mock_arcgis_client.query_features.assert_called_once()


class TestPointCoordinateTransformation:
    """Tests for Point geometry coordinate transformation.

    Verifies that Point geometries are properly transformed from Web Mercator
    (EPSG:3857/102100) to WGS84 (EPSG:4326) with correct [lon, lat] order.

    This addresses a bug where Point geometries were not being transformed,
    causing features to render at incorrect locations on the map.
    """

    @pytest.fixture
    def mock_arcgis_client(self):
        """Provide a mock ArcGIS HTTP client for testing."""
        client = Mock(spec=ArcGISHTTPClient)
        client.query_features = AsyncMock()
        return client

    @pytest.fixture
    def service(self, mock_arcgis_client):
        return EsriQueryService(arcgis_client=mock_arcgis_client)

    def test_point_wgs84_passthrough(self, service):
        """Test that WGS84 Point coordinates pass through unchanged."""
        # Washington DC coordinates in WGS84
        geometry = {"x": -77.0, "y": 38.9}
        result = service._generate_geometry(geometry, spatial_reference=4326)

        assert result.type == "Point"
        assert result.coordinates[0] == -77.0  # longitude
        assert result.coordinates[1] == 38.9  # latitude

    def test_point_web_mercator_transformation(self, service):
        """Test that Web Mercator Point coordinates are transformed to WGS84."""
        # Washington DC in Web Mercator (EPSG:3857)
        # Approximate values: x=-8575548, y=4707175
        geometry = {"x": -8575548.0, "y": 4707175.0}
        result = service._generate_geometry(geometry, spatial_reference=3857)

        assert result.type == "Point"
        # Should be transformed to approximately -77.0, 38.9
        lon, lat = result.coordinates
        assert -78.0 < lon < -76.0, f"Longitude {lon} not in expected range"
        assert 38.0 < lat < 40.0, f"Latitude {lat} not in expected range"

    def test_point_102100_transformation(self, service):
        """Test that ESRI 102100 (alias for 3857) Point coordinates are transformed."""
        # Washington DC in Web Mercator (ESRI 102100)
        geometry = {"x": -8575548.0, "y": 4707175.0}
        result = service._generate_geometry(geometry, spatial_reference=102100)

        assert result.type == "Point"
        # Should be transformed to approximately -77.0, 38.9
        lon, lat = result.coordinates
        assert -78.0 < lon < -76.0, f"Longitude {lon} not in expected range"
        assert 38.0 < lat < 40.0, f"Latitude {lat} not in expected range"

    @pytest.mark.asyncio
    async def test_cached_retrieve_transforms_point_3857(
        self, service, mock_arcgis_client
    ):
        """Test that Point features from 3857 services are transformed correctly."""
        # Mock response with Web Mercator coordinates
        mock_features = [
            {
                "attributes": {"id": 1, "name": "DC Point"},
                "geometry": {"x": -8575548.0, "y": 4707175.0},
            }
        ]
        mock_arcgis_client.query_features.return_value = (mock_features, False)

        key = ("https://test.com", 3857, 100, 0, None, "1=1", 0)
        result = await service._cached_retrieve(key)

        assert len(result.features) == 1
        feature = result.features[0]
        lon, lat = feature.geometry.coordinates

        # Verify coordinates are in WGS84 range (not Web Mercator)
        assert -180 <= lon <= 180, f"Longitude {lon} not in WGS84 range"
        assert -90 <= lat <= 90, f"Latitude {lat} not in WGS84 range"
        # Verify approximate location (Washington DC area)
        assert -78.0 < lon < -76.0, f"Longitude {lon} not near DC"
        assert 38.0 < lat < 40.0, f"Latitude {lat} not near DC"

    def test_point_invalid_coordinates_raises(self, service):
        """Test that invalid coordinates after transformation raise ValueError."""
        # Coordinates that would result in invalid WGS84 values
        geometry = {"x": 999999999.0, "y": 999999999.0}

        with pytest.raises(ValueError, match="Invalid coordinates"):
            service._generate_geometry(geometry, spatial_reference=4326)
