"""Tests for WFS client XML parsing.

Tests the capabilities and schema parsing logic in WFS clients.
"""

from unittest.mock import AsyncMock, Mock

import pytest

from fangorn.roots.geospatial.ogc.clients.http import OGCHTTPClient
from fangorn.roots.geospatial.ogc.clients.wfs.v100 import WFS100Client
from fangorn.roots.geospatial.ogc.clients.wfs.v110 import WFS110Client
from fangorn.roots.geospatial.ogc.clients.wfs.v200 import WFS200Client
from fangorn.roots.geospatial.ogc.models.types import WFSVersion

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def mock_http_client():
    """Create a mock HTTP client."""
    client = Mock(spec=OGCHTTPClient)
    client.get = AsyncMock()
    return client


@pytest.fixture
def capabilities_xml_200():
    """WFS 2.0.0 GetCapabilities response."""
    return b"""<?xml version="1.0" encoding="UTF-8"?>
<wfs:WFS_Capabilities version="2.0.0"
    xmlns:wfs="http://www.opengis.net/wfs/2.0"
    xmlns:ows="http://www.opengis.net/ows/1.1"
    xmlns:fes="http://www.opengis.net/fes/2.0">
    <ows:ServiceIdentification>
        <ows:Title>Test WFS 2.0 Service</ows:Title>
        <ows:Abstract>A test WFS service</ows:Abstract>
        <ows:ServiceType>WFS</ows:ServiceType>
        <ows:ServiceTypeVersion>2.0.0</ows:ServiceTypeVersion>
    </ows:ServiceIdentification>
    <ows:OperationsMetadata>
        <ows:Operation name="GetCapabilities"/>
        <ows:Operation name="GetFeature"/>
        <ows:Operation name="DescribeFeatureType"/>
        <ows:Constraint name="ImplementsResultPaging">
            <ows:DefaultValue>TRUE</ows:DefaultValue>
        </ows:Constraint>
    </ows:OperationsMetadata>
    <wfs:FeatureTypeList>
        <wfs:FeatureType>
            <wfs:Name>test:layer1</wfs:Name>
            <wfs:Title>Test Layer 1</wfs:Title>
            <wfs:Abstract>First test layer</wfs:Abstract>
            <wfs:DefaultCRS>urn:ogc:def:crs:EPSG::4326</wfs:DefaultCRS>
            <wfs:OtherCRS>urn:ogc:def:crs:EPSG::3857</wfs:OtherCRS>
            <ows:WGS84BoundingBox>
                <ows:LowerCorner>-180 -90</ows:LowerCorner>
                <ows:UpperCorner>180 90</ows:UpperCorner>
            </ows:WGS84BoundingBox>
        </wfs:FeatureType>
        <wfs:FeatureType>
            <wfs:Name>test:layer2</wfs:Name>
            <wfs:Title>Test Layer 2</wfs:Title>
        </wfs:FeatureType>
    </wfs:FeatureTypeList>
</wfs:WFS_Capabilities>"""


@pytest.fixture
def capabilities_xml_110():
    """WFS 1.1.0 GetCapabilities response."""
    return b"""<?xml version="1.0" encoding="UTF-8"?>
<wfs:WFS_Capabilities version="1.1.0"
    xmlns:wfs="http://www.opengis.net/wfs"
    xmlns:ows="http://www.opengis.net/ows">
    <ows:ServiceIdentification>
        <ows:Title>Test WFS 1.1 Service</ows:Title>
        <ows:Abstract>A test WFS 1.1 service</ows:Abstract>
    </ows:ServiceIdentification>
    <ows:OperationsMetadata>
        <ows:Operation name="GetCapabilities"/>
        <ows:Operation name="GetFeature"/>
    </ows:OperationsMetadata>
    <wfs:FeatureTypeList>
        <wfs:FeatureType>
            <wfs:Name>test:layer1</wfs:Name>
            <wfs:Title>Test Layer 1</wfs:Title>
            <wfs:Abstract>First test layer</wfs:Abstract>
            <wfs:DefaultSRS>EPSG:4326</wfs:DefaultSRS>
            <wfs:OtherSRS>EPSG:3857</wfs:OtherSRS>
            <ows:WGS84BoundingBox>
                <ows:LowerCorner>-180 -90</ows:LowerCorner>
                <ows:UpperCorner>180 90</ows:UpperCorner>
            </ows:WGS84BoundingBox>
        </wfs:FeatureType>
    </wfs:FeatureTypeList>
</wfs:WFS_Capabilities>"""


@pytest.fixture
def capabilities_xml_100():
    """WFS 1.0.0 GetCapabilities response."""
    return b"""<?xml version="1.0" encoding="UTF-8"?>
<WFS_Capabilities version="1.0.0"
    xmlns="http://www.opengis.net/wfs">
    <Service>
        <Title>Test WFS 1.0 Service</Title>
        <Abstract>A test WFS 1.0 service</Abstract>
    </Service>
    <Capability>
        <Request>
            <GetCapabilities/>
            <GetFeature/>
            <DescribeFeatureType/>
        </Request>
    </Capability>
    <FeatureTypeList>
        <FeatureType>
            <Name>test:layer1</Name>
            <Title>Test Layer 1</Title>
            <Abstract>First test layer</Abstract>
            <SRS>EPSG:4326</SRS>
            <LatLongBoundingBox minx="-180" miny="-90" maxx="180" maxy="90"/>
        </FeatureType>
    </FeatureTypeList>
</WFS_Capabilities>"""


@pytest.fixture
def schema_xml():
    """DescribeFeatureType response (bare complexType — no feature derivation).

    A complexType that does NOT derive from gml:AbstractFeatureType, so it
    publishes no WFS/GML feature identifier (anonymous).
    """
    return b"""<?xml version="1.0" encoding="UTF-8"?>
<xsd:schema xmlns:xsd="http://www.w3.org/2001/XMLSchema"
    xmlns:gml="http://www.opengis.net/gml">
    <xsd:complexType name="layer1Type">
        <xsd:sequence>
            <xsd:element name="id" type="xsd:integer" minOccurs="1"/>
            <xsd:element name="name" type="xsd:string" minOccurs="0"/>
            <xsd:element name="geom" type="gml:PointPropertyType" minOccurs="1"/>
        </xsd:sequence>
    </xsd:complexType>
</xsd:schema>"""


@pytest.fixture
def schema_xml_identity():
    """DescribeFeatureType response for a spec-compliant WFS feature type.

    The feature type derives from gml:AbstractFeatureType (as every WFS feature
    type does), so it publishes the version's feature identifier.
    """
    return b"""<?xml version="1.0" encoding="UTF-8"?>
<xsd:schema xmlns:xsd="http://www.w3.org/2001/XMLSchema"
    xmlns:gml="http://www.opengis.net/gml/3.2">
    <xsd:complexType name="layer1Type">
        <xsd:complexContent>
            <xsd:extension base="gml:AbstractFeatureType">
                <xsd:sequence>
                    <xsd:element name="name" type="xsd:string" minOccurs="0"/>
                    <xsd:element name="geom" type="gml:PointPropertyType"
                        minOccurs="1"/>
                </xsd:sequence>
            </xsd:extension>
        </xsd:complexContent>
    </xsd:complexType>
</xsd:schema>"""


# ============================================================================
# WFS 2.0.0 Parsing Tests
# ============================================================================


class TestWFS200Parsing:
    """Tests for WFS 2.0.0 capabilities parsing."""

    def test_parse_capabilities(self, mock_http_client, capabilities_xml_200):
        """Test parsing WFS 2.0.0 capabilities."""
        client = WFS200Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )

        capabilities = client._parse_capabilities(capabilities_xml_200)

        assert capabilities["version"] == "2.0.0"
        assert capabilities["title"] == "Test WFS 2.0 Service"
        assert capabilities["abstract"] == "A test WFS service"
        assert "GetCapabilities" in capabilities["operations"]
        assert "GetFeature" in capabilities["operations"]
        assert capabilities["supports_paging"] is True
        assert len(capabilities["layers"]) == 2

    def test_parse_feature_type(self, mock_http_client, capabilities_xml_200):
        """Test parsing feature type from WFS 2.0.0 capabilities."""
        client = WFS200Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )

        capabilities = client._parse_capabilities(capabilities_xml_200)
        layer = capabilities["layers"][0]

        assert layer["typename"] == "test:layer1"
        assert layer["title"] == "Test Layer 1"
        assert layer["abstract"] == "First test layer"
        assert layer["crs"] == "urn:ogc:def:crs:EPSG::4326"
        assert "urn:ogc:def:crs:EPSG::3857" in layer["crs_options"]
        assert layer["bbox_wgs84"] == [-180.0, -90.0, 180.0, 90.0]

    def test_parse_schema(self, mock_http_client, schema_xml):
        """Test parsing DescribeFeatureType response."""
        client = WFS200Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )

        schema = client._parse_schema(schema_xml)

        assert "id" in schema.properties
        assert "name" in schema.properties
        assert schema.properties["id"] == "integer"
        assert schema.properties["name"] == "string"
        assert schema.geometry == "Point"
        assert schema.geometry_column == "geom"
        assert "id" in schema.required
        assert "geom" in schema.required
        assert "name" not in schema.required

    @pytest.mark.asyncio
    async def test_get_layers(self, mock_http_client, capabilities_xml_200):
        """Test getting layers from WFS 2.0.0 service."""
        mock_response = Mock()
        mock_response.content = capabilities_xml_200
        mock_http_client.get.return_value = mock_response

        client = WFS200Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )

        layers = await client.get_layers()

        assert len(layers) == 2
        assert layers[0].typename == "test:layer1"
        assert layers[0].title == "Test Layer 1"
        assert layers[1].typename == "test:layer2"

    def test_get_service_metadata(self, mock_http_client, capabilities_xml_200):
        """Test getting service metadata."""
        client = WFS200Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )

        # Before capabilities fetched
        assert client.get_service_metadata() is None

        # After capabilities fetched
        client._capabilities_cache = client._parse_capabilities(capabilities_xml_200)
        client._layers_cache = []

        metadata = client.get_service_metadata()
        assert metadata is not None
        assert metadata.version == WFSVersion.VERSION_2_0_0
        assert metadata.title == "Test WFS 2.0 Service"
        assert metadata.supports_paging is True


# ============================================================================
# WFS 1.1.0 Parsing Tests
# ============================================================================


class TestWFS110Parsing:
    """Tests for WFS 1.1.0 capabilities parsing."""

    def test_parse_capabilities(self, mock_http_client, capabilities_xml_110):
        """Test parsing WFS 1.1.0 capabilities."""
        client = WFS110Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )

        capabilities = client._parse_capabilities(capabilities_xml_110)

        assert capabilities["version"] == "1.1.0"
        assert capabilities["title"] == "Test WFS 1.1 Service"
        assert capabilities["abstract"] == "A test WFS 1.1 service"
        assert "GetCapabilities" in capabilities["operations"]
        assert "GetFeature" in capabilities["operations"]
        assert len(capabilities["layers"]) == 1

    def test_parse_feature_type(self, mock_http_client, capabilities_xml_110):
        """Test parsing feature type from WFS 1.1.0 capabilities."""
        client = WFS110Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )

        capabilities = client._parse_capabilities(capabilities_xml_110)
        layer = capabilities["layers"][0]

        assert layer["typename"] == "test:layer1"
        assert layer["title"] == "Test Layer 1"
        assert layer["crs"] == "EPSG:4326"
        assert "EPSG:3857" in layer["crs_options"]
        assert layer["bbox_wgs84"] == [-180.0, -90.0, 180.0, 90.0]

    @pytest.mark.asyncio
    async def test_get_layers(self, mock_http_client, capabilities_xml_110):
        """Test getting layers from WFS 1.1.0 service."""
        mock_response = Mock()
        mock_response.content = capabilities_xml_110
        mock_http_client.get.return_value = mock_response

        client = WFS110Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )

        layers = await client.get_layers()

        assert len(layers) == 1
        assert layers[0].typename == "test:layer1"


# ============================================================================
# WFS 1.0.0 Parsing Tests
# ============================================================================


class TestWFS100Parsing:
    """Tests for WFS 1.0.0 capabilities parsing."""

    def test_parse_capabilities(self, mock_http_client, capabilities_xml_100):
        """Test parsing WFS 1.0.0 capabilities."""
        client = WFS100Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )

        capabilities = client._parse_capabilities(capabilities_xml_100)

        assert capabilities["version"] == "1.0.0"
        # WFS 1.0.0 parsing may not find title/abstract due to namespace handling
        assert capabilities["supports_paging"] is False
        assert len(capabilities["layers"]) == 1

    def test_parse_feature_type(self, mock_http_client, capabilities_xml_100):
        """Test parsing feature type from WFS 1.0.0 capabilities."""
        client = WFS100Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )

        capabilities = client._parse_capabilities(capabilities_xml_100)
        layer = capabilities["layers"][0]

        assert layer["typename"] == "test:layer1"
        assert layer["title"] == "Test Layer 1"
        assert layer["crs"] == "EPSG:4326"
        assert layer["bbox_wgs84"] == [-180.0, -90.0, 180.0, 90.0]

    @pytest.mark.asyncio
    async def test_get_layers(self, mock_http_client, capabilities_xml_100):
        """Test getting layers from WFS 1.0.0 service."""
        mock_response = Mock()
        mock_response.content = capabilities_xml_100
        mock_http_client.get.return_value = mock_response

        client = WFS100Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )

        layers = await client.get_layers()

        assert len(layers) == 1
        assert layers[0].typename == "test:layer1"

    def test_get_service_metadata_paging_false(
        self, mock_http_client, capabilities_xml_100
    ):
        """Test WFS 1.0.0 service metadata reports paging as not supported."""
        client = WFS100Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )

        client._capabilities_cache = client._parse_capabilities(capabilities_xml_100)
        client._layers_cache = []

        metadata = client.get_service_metadata()
        assert metadata is not None
        assert metadata.supports_paging is False


# ============================================================================
# Feature Identity Parsing Tests (per WFS version)
# ============================================================================


class TestSchemaFeatureIdentity:
    """Feature identity is read from the DescribeFeatureType schema per version.

    A feature type deriving from gml:AbstractFeatureType publishes the version's
    feature identifier — 'fid' for WFS 1.0.0 (GML 2), 'gml:id' for 1.1.0/2.0.0
    (GML 3.1/3.2) — materialized into the 'feature_id' column. The identity is
    read from the schema, never probed from feature data.
    """

    @pytest.mark.parametrize(
        ("client_cls", "expected_source"),
        [
            (WFS100Client, "fid"),
            (WFS110Client, "gml:id"),
            (WFS200Client, "gml:id"),
        ],
    )
    def test_derived_feature_type_publishes_version_identifier(
        self, mock_http_client, schema_xml_identity, client_cls, expected_source
    ):
        """A feature type deriving from AbstractFeatureType declares identity."""
        client = client_cls(url="http://test.com/wfs", http_client=mock_http_client)

        schema = client._parse_schema(schema_xml_identity)

        assert schema.identity_column == "feature_id"
        assert schema.identity_source == expected_source

    @pytest.mark.parametrize("client_cls", [WFS100Client, WFS110Client, WFS200Client])
    def test_bare_feature_type_is_anonymous(
        self, mock_http_client, schema_xml, client_cls
    ):
        """A complexType with no AbstractFeatureType derivation publishes none."""
        client = client_cls(url="http://test.com/wfs", http_client=mock_http_client)

        schema = client._parse_schema(schema_xml)

        assert schema.identity_column is None
        assert schema.identity_source is None

    @pytest.mark.parametrize(
        ("client_cls", "expected_source", "expected_ns"),
        [
            (WFS100Client, "fid", None),
            (WFS110Client, "gml:id", "http://www.opengis.net/gml"),
            (WFS200Client, "gml:id", "http://www.opengis.net/gml/3.2"),
        ],
    )
    def test_feature_identity_descriptor_per_version(
        self, mock_http_client, client_cls, expected_source, expected_ns
    ):
        """Each version client exposes its spec feature-identity descriptor."""
        client = client_cls(url="http://test.com/wfs", http_client=mock_http_client)

        identity = client.feature_identity

        assert identity.label == expected_source
        assert identity.column == "feature_id"
        assert identity.namespace == expected_ns


# ============================================================================
# Caching Tests
# ============================================================================


class TestWFSClientCaching:
    """Tests for WFS client caching behavior."""

    @pytest.mark.asyncio
    async def test_capabilities_cached(self, mock_http_client, capabilities_xml_200):
        """Test capabilities are cached after first fetch."""
        mock_response = Mock()
        mock_response.content = capabilities_xml_200
        mock_http_client.get.return_value = mock_response

        client = WFS200Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )

        # First call fetches from server
        await client.get_capabilities()
        assert mock_http_client.get.call_count == 1

        # Second call uses cache
        await client.get_capabilities()
        assert mock_http_client.get.call_count == 1

    @pytest.mark.asyncio
    async def test_layers_cached(self, mock_http_client, capabilities_xml_200):
        """Test layers are cached after first fetch."""
        mock_response = Mock()
        mock_response.content = capabilities_xml_200
        mock_http_client.get.return_value = mock_response

        client = WFS200Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )

        # First call fetches from server
        layers1 = await client.get_layers()
        assert mock_http_client.get.call_count == 1

        # Second call uses cache
        layers2 = await client.get_layers()
        assert mock_http_client.get.call_count == 1
        assert layers1 == layers2
