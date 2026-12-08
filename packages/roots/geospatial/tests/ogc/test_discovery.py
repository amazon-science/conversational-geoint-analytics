"""Tests for OGC WFS service discovery.

Tests the WFSServiceDiscoveryEngine and related discovery functionality.
"""

from unittest.mock import AsyncMock, Mock, patch

import pytest

from fangorn.roots.geospatial.ogc.clients.http import OGCHTTPClient
from fangorn.roots.geospatial.ogc.clients.wfs.v200 import WFS200Client
from fangorn.roots.geospatial.ogc.models.discovery import (
    LayerInfo,
    ServiceMetadata,
    WFSLayerSchema,
)
from fangorn.roots.geospatial.ogc.models.exceptions import (
    WFSConnectionError,
    WFSDiscoveryError,
)
from fangorn.roots.geospatial.ogc.models.types import WFSVersion
from fangorn.roots.geospatial.ogc.services.wfs.discovery import (
    WFSServiceDiscoveryEngine,
)

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def mock_http_client():
    """Create a mock HTTP client."""
    client = Mock(spec=OGCHTTPClient)
    client.get = AsyncMock()
    client.post = AsyncMock()
    return client


@pytest.fixture
def mock_wfs_client():
    """Create a mock WFS client."""
    client = Mock(spec=WFS200Client)
    client.version = WFSVersion.VERSION_2_0_0
    client.url = "http://test.com/wfs"
    client.get_capabilities = AsyncMock(return_value={})
    client.get_layers = AsyncMock(return_value=[])
    client.get_layer_schema = AsyncMock()
    client.get_service_metadata = Mock(return_value=None)
    return client


@pytest.fixture
def sample_layers():
    """Create sample layer info objects."""
    return [
        LayerInfo(
            typename="test:layer1",
            title="Test Layer 1",
            abstract="First test layer",
            crs="EPSG:4326",
            bbox_wgs84=[-180, -90, 180, 90],
        ),
        LayerInfo(
            typename="test:layer2",
            title="Test Layer 2",
            abstract="Second test layer",
            crs="EPSG:4326",
            bbox_wgs84=[-122.5, 37.5, -122.0, 38.0],
        ),
    ]


@pytest.fixture
def sample_schema():
    """Create a sample layer schema."""
    return WFSLayerSchema(
        properties={
            "id": "integer",
            "name": "string",
            "population": "integer",
        },
        required=["id"],
        geometry="Point",
        geometry_column="geom",
    )


@pytest.fixture
def sample_service_metadata():
    """Create sample service metadata."""
    return ServiceMetadata(
        url="http://test.com/wfs",
        version=WFSVersion.VERSION_2_0_0,
        title="Test WFS Service",
        abstract="A test WFS service",
        layers=[],
        capabilities=["GetCapabilities", "GetFeature", "DescribeFeatureType"],
        supports_paging=True,
        supports_cql=True,
    )


# ============================================================================
# WFSServiceDiscoveryEngine Tests
# ============================================================================


class TestWFSServiceDiscoveryEngine:
    """Tests for WFSServiceDiscoveryEngine."""

    def test_init_defaults(self, mock_http_client):
        """Test engine initialization with defaults."""
        engine = WFSServiceDiscoveryEngine(mock_http_client)
        assert engine._max_concurrent_requests == 10
        assert engine._fetch_schemas is True
        assert engine._default_srs == "EPSG:4326"
        assert engine._supports_cql is True

    def test_init_custom_settings(self, mock_http_client):
        """Test engine initialization with custom settings."""
        engine = WFSServiceDiscoveryEngine(
            http_client=mock_http_client,
            max_concurrent_requests=5,
            fetch_schemas=False,
            default_srs="EPSG:3857",
            supports_cql=False,
        )
        assert engine._max_concurrent_requests == 5
        assert engine._fetch_schemas is False
        assert engine._default_srs == "EPSG:3857"
        assert engine._supports_cql is False

    @pytest.mark.asyncio
    async def test_discover_and_analyze_basic(
        self, mock_http_client, mock_wfs_client, sample_layers
    ):
        """Test basic discovery workflow."""
        mock_wfs_client.get_layers.return_value = sample_layers
        mock_wfs_client.get_service_metadata.return_value = ServiceMetadata(
            url="http://test.com/wfs",
            version=WFSVersion.VERSION_2_0_0,
            layers=sample_layers,
        )

        with patch(
            "fangorn.roots.geospatial.ogc.services.wfs.discovery.WFSClientFactory.create",
            new_callable=AsyncMock,
            return_value=mock_wfs_client,
        ):
            engine = WFSServiceDiscoveryEngine(
                mock_http_client,
                fetch_schemas=False,
            )
            metadata = await engine.discover_and_analyze("http://test.com/wfs")

            assert metadata.url == "http://test.com/wfs"
            assert metadata.version == WFSVersion.VERSION_2_0_0
            assert len(metadata.layers) == 2

    @pytest.mark.asyncio
    async def test_discover_and_analyze_with_schemas(
        self, mock_http_client, mock_wfs_client, sample_layers, sample_schema
    ):
        """Test discovery with schema fetching."""
        mock_wfs_client.get_layers.return_value = sample_layers
        mock_wfs_client.get_layer_schema.return_value = sample_schema
        mock_wfs_client.get_service_metadata.return_value = ServiceMetadata(
            url="http://test.com/wfs",
            version=WFSVersion.VERSION_2_0_0,
            layers=sample_layers,
        )

        with patch(
            "fangorn.roots.geospatial.ogc.services.wfs.discovery.WFSClientFactory.create",
            new_callable=AsyncMock,
            return_value=mock_wfs_client,
        ):
            engine = WFSServiceDiscoveryEngine(
                mock_http_client,
                fetch_schemas=True,
            )
            await engine.discover_and_analyze("http://test.com/wfs")

            # Schema should have been fetched for each layer
            assert mock_wfs_client.get_layer_schema.call_count == 2

    @pytest.mark.asyncio
    async def test_discover_and_analyze_with_version(
        self, mock_http_client, mock_wfs_client
    ):
        """Test discovery with explicit version."""
        mock_wfs_client.get_layers.return_value = []
        mock_wfs_client.get_service_metadata.return_value = ServiceMetadata(
            url="http://test.com/wfs",
            version=WFSVersion.VERSION_2_0_0,
            layers=[],
        )

        with patch(
            "fangorn.roots.geospatial.ogc.services.wfs.discovery.WFSClientFactory.create",
            new_callable=AsyncMock,
            return_value=mock_wfs_client,
        ) as mock_create:
            engine = WFSServiceDiscoveryEngine(
                mock_http_client,
                fetch_schemas=False,
            )
            await engine.discover_and_analyze(
                "http://test.com/wfs",
                version=WFSVersion.VERSION_2_0_0,
            )

            # Verify version was passed to factory
            mock_create.assert_called_once()
            call_kwargs = mock_create.call_args[1]
            assert call_kwargs["version"] == WFSVersion.VERSION_2_0_0

    @pytest.mark.asyncio
    async def test_negotiate_version(self, mock_http_client, mock_wfs_client):
        """Test version negotiation."""
        with patch(
            "fangorn.roots.geospatial.ogc.services.wfs.discovery.WFSClientFactory.create",
            new_callable=AsyncMock,
            return_value=mock_wfs_client,
        ):
            engine = WFSServiceDiscoveryEngine(mock_http_client)
            version = await engine.negotiate_version("http://test.com/wfs")
            assert version == WFSVersion.VERSION_2_0_0

    @pytest.mark.asyncio
    async def test_discover_layers(
        self, mock_http_client, mock_wfs_client, sample_layers
    ):
        """Test discovering layers only."""
        mock_wfs_client.get_layers.return_value = sample_layers

        with patch(
            "fangorn.roots.geospatial.ogc.services.wfs.discovery.WFSClientFactory.create",
            new_callable=AsyncMock,
            return_value=mock_wfs_client,
        ):
            engine = WFSServiceDiscoveryEngine(mock_http_client)
            layers = await engine.discover_layers("http://test.com/wfs")

            assert len(layers) == 2
            assert layers[0].typename == "test:layer1"
            assert layers[1].typename == "test:layer2"

    @pytest.mark.asyncio
    async def test_get_layer_schema(
        self, mock_http_client, mock_wfs_client, sample_schema
    ):
        """Test getting schema for a specific layer."""
        mock_wfs_client.get_layer_schema.return_value = sample_schema

        with patch(
            "fangorn.roots.geospatial.ogc.services.wfs.discovery.WFSClientFactory.create",
            new_callable=AsyncMock,
            return_value=mock_wfs_client,
        ):
            engine = WFSServiceDiscoveryEngine(mock_http_client)
            schema = await engine.get_layer_schema(
                "http://test.com/wfs",
                "test:layer1",
            )

            assert schema.geometry == "Point"
            assert schema.geometry_column == "geom"
            assert "id" in schema.properties


class TestSchemaDerivedIdentity:
    """Feature identity is derived from the DescribeFeatureType schema at
    discovery — read from the spec (derivation from gml:AbstractFeatureType),
    never probed from feature data."""

    def _engine_with(self, mock_http_client, mock_wfs_client, sample_layers, schema):
        mock_wfs_client.get_layers = AsyncMock(return_value=sample_layers)
        mock_wfs_client.get_layer_schema = AsyncMock(return_value=schema)
        mock_wfs_client.get_service_metadata = Mock(
            return_value=ServiceMetadata(
                url="http://test.com/wfs",
                version=WFSVersion.VERSION_2_0_0,
                layers=sample_layers,
            )
        )
        return WFSServiceDiscoveryEngine(mock_http_client, fetch_schemas=True)

    @pytest.mark.asyncio
    async def test_published_identity_marks_layer_from_schema(
        self, mock_http_client, mock_wfs_client, sample_layers
    ):
        schema = WFSLayerSchema(
            properties={"name": "string"},
            identity_column="feature_id",
            identity_source="gml:id",
        )
        engine = self._engine_with(
            mock_http_client, mock_wfs_client, sample_layers, schema
        )
        with patch(
            "fangorn.roots.geospatial.ogc.services.wfs.discovery.WFSClientFactory.create",
            new_callable=AsyncMock,
            return_value=mock_wfs_client,
        ):
            metadata = await engine.discover_and_analyze("http://test.com/wfs")

        assert all(layer.identity_published for layer in metadata.layers)
        assert all(layer.identity_column == "feature_id" for layer in metadata.layers)
        assert all(layer.identity_source == "gml:id" for layer in metadata.layers)

    @pytest.mark.asyncio
    async def test_anonymous_schema_leaves_layer_unmarked(
        self, mock_http_client, mock_wfs_client, sample_layers
    ):
        schema = WFSLayerSchema(properties={"name": "string"})
        engine = self._engine_with(
            mock_http_client, mock_wfs_client, sample_layers, schema
        )
        with patch(
            "fangorn.roots.geospatial.ogc.services.wfs.discovery.WFSClientFactory.create",
            new_callable=AsyncMock,
            return_value=mock_wfs_client,
        ):
            metadata = await engine.discover_and_analyze("http://test.com/wfs")

        assert not any(layer.identity_published for layer in metadata.layers)
        assert all(layer.identity_column is None for layer in metadata.layers)


class TestDiscoverWithRetry:
    """Discovery is launch-critical: retry transient failures, DQ-gate the
    result (zero layers is a failure), and raise WFSDiscoveryError rather than
    return an unusable service description."""

    def _metadata(self, layers: list) -> ServiceMetadata:
        return ServiceMetadata(
            url="http://test.com/wfs",
            version=WFSVersion.VERSION_2_0_0,
            layers=layers,
        )

    @pytest.mark.asyncio
    async def test_succeeds_after_transient_failure(self, mock_http_client):
        """A transient failure is retried, then the successful result returned."""
        engine = WFSServiceDiscoveryEngine(mock_http_client)
        good = self._metadata([LayerInfo(typename="test:layer1")])
        engine.discover_and_analyze = AsyncMock(
            side_effect=[WFSConnectionError("timeout"), good]
        )

        result = await engine.discover_and_analyze_with_retry(
            "http://test.com/wfs", max_attempts=3, base_delay_seconds=0
        )

        assert result is good
        assert engine.discover_and_analyze.await_count == 2

    @pytest.mark.asyncio
    async def test_raises_after_max_attempts(self, mock_http_client):
        """Persistent failure raises WFSDiscoveryError after exhausting attempts."""
        engine = WFSServiceDiscoveryEngine(mock_http_client)
        engine.discover_and_analyze = AsyncMock(
            side_effect=WFSConnectionError("timed out after 90s")
        )

        with pytest.raises(WFSDiscoveryError):
            await engine.discover_and_analyze_with_retry(
                "http://test.com/wfs", max_attempts=3, base_delay_seconds=0
            )

        assert engine.discover_and_analyze.await_count == 3

    @pytest.mark.asyncio
    async def test_zero_layers_is_dq_failure(self, mock_http_client):
        """A reachable service advertising zero layers fails the DQ gate."""
        engine = WFSServiceDiscoveryEngine(mock_http_client)
        engine.discover_and_analyze = AsyncMock(return_value=self._metadata([]))

        with pytest.raises(WFSDiscoveryError):
            await engine.discover_and_analyze_with_retry(
                "http://test.com/wfs", max_attempts=2, base_delay_seconds=0
            )

        # The empty result is retried before giving up.
        assert engine.discover_and_analyze.await_count == 2

    @pytest.mark.asyncio
    async def test_zero_layers_then_success(self, mock_http_client):
        """An empty first response is retried and a later populated one accepted."""
        engine = WFSServiceDiscoveryEngine(mock_http_client)
        good = self._metadata([LayerInfo(typename="test:layer1")])
        engine.discover_and_analyze = AsyncMock(side_effect=[self._metadata([]), good])

        result = await engine.discover_and_analyze_with_retry(
            "http://test.com/wfs", max_attempts=3, base_delay_seconds=0
        )

        assert result is good
        assert engine.discover_and_analyze.await_count == 2


# ============================================================================
# LayerInfo Model Tests
# ============================================================================


class TestLayerInfo:
    """Tests for LayerInfo model."""

    def test_create_minimal(self):
        """Test creating LayerInfo with minimal fields."""
        layer = LayerInfo(typename="test:layer")
        assert layer.typename == "test:layer"
        assert layer.title is None
        assert layer.abstract is None
        assert layer.crs is None
        assert layer.crs_options == []
        assert layer.bbox_wgs84 is None
        assert layer.geometry_type is None
        assert layer.layer_schema is None

    def test_create_full(self):
        """Test creating LayerInfo with all fields."""
        layer = LayerInfo(
            typename="test:layer",
            title="Test Layer",
            abstract="A test layer",
            crs="EPSG:4326",
            crs_options=["EPSG:4326", "EPSG:3857"],
            bbox_wgs84=[-180, -90, 180, 90],
            geometry_type="Point",
        )
        assert layer.typename == "test:layer"
        assert layer.title == "Test Layer"
        assert layer.abstract == "A test layer"
        assert layer.crs == "EPSG:4326"
        assert len(layer.crs_options) == 2
        assert layer.bbox_wgs84 == [-180, -90, 180, 90]
        assert layer.geometry_type == "Point"

    def test_repr(self):
        """Test LayerInfo string representation."""
        layer = LayerInfo(
            typename="test:layer",
            title="Test Layer",
        )
        repr_str = repr(layer)
        assert "test:layer" in repr_str
        assert "Test Layer" in repr_str


# ============================================================================
# WFSLayerSchema Model Tests
# ============================================================================


class TestWFSLayerSchema:
    """Tests for WFSLayerSchema model."""

    def test_create_minimal(self):
        """Test creating schema with minimal fields."""
        schema = WFSLayerSchema()
        assert schema.properties == {}
        assert schema.required == []
        assert schema.geometry is None
        assert schema.geometry_column is None

    def test_create_full(self):
        """Test creating schema with all fields."""
        schema = WFSLayerSchema(
            properties={"id": "integer", "name": "string"},
            required=["id"],
            geometry="Point",
            geometry_column="geom",
        )
        assert schema.properties == {"id": "integer", "name": "string"}
        assert schema.required == ["id"]
        assert schema.geometry == "Point"
        assert schema.geometry_column == "geom"

    def test_repr(self):
        """Test schema string representation."""
        schema = WFSLayerSchema(
            properties={"id": "integer"},
            required=["id"],
            geometry="Point",
            geometry_column="geom",
        )
        repr_str = repr(schema)
        assert "id" in repr_str
        assert "Point" in repr_str
        assert "geom" in repr_str


# ============================================================================
# ServiceMetadata Model Tests
# ============================================================================


class TestServiceMetadata:
    """Tests for ServiceMetadata model."""

    def test_create_minimal(self):
        """Test creating metadata with minimal fields."""
        metadata = ServiceMetadata(
            url="http://test.com/wfs",
            version=WFSVersion.VERSION_2_0_0,
        )
        assert metadata.url == "http://test.com/wfs"
        assert metadata.version == WFSVersion.VERSION_2_0_0
        assert metadata.title is None
        assert metadata.layers == []
        assert metadata.supports_paging is False
        assert metadata.supports_cql is False

    def test_create_full(self):
        """Test creating metadata with all fields."""
        layers = [LayerInfo(typename="test:layer")]
        metadata = ServiceMetadata(
            url="http://test.com/wfs",
            version=WFSVersion.VERSION_2_0_0,
            title="Test Service",
            abstract="A test service",
            layers=layers,
            capabilities=["GetCapabilities", "GetFeature"],
            supports_paging=True,
            supports_cql=True,
        )
        assert metadata.title == "Test Service"
        assert metadata.abstract == "A test service"
        assert len(metadata.layers) == 1
        assert len(metadata.capabilities) == 2
        assert metadata.supports_paging is True
        assert metadata.supports_cql is True
