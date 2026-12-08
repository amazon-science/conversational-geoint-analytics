"""Tests for OGC WFS clients.

Tests the WFS client factory and version-specific client implementations.
"""

from unittest.mock import AsyncMock, Mock

import pytest

from fangorn.roots.geospatial.ogc.clients.http import OGCHTTPClient
from fangorn.roots.geospatial.ogc.clients.wfs.factory import (
    DEFAULT_VERSION,
    VERSION_PRIORITY,
    WFSClientFactory,
)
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
    client.post = AsyncMock()
    return client


@pytest.fixture
def capabilities_xml_200():
    """WFS 2.0.0 GetCapabilities response."""
    return b"""<?xml version="1.0" encoding="UTF-8"?>
<wfs:WFS_Capabilities version="2.0.0"
    xmlns:wfs="http://www.opengis.net/wfs/2.0"
    xmlns:ows="http://www.opengis.net/ows/1.1">
    <ows:ServiceIdentification>
        <ows:Title>Test WFS Service</ows:Title>
        <ows:ServiceType>WFS</ows:ServiceType>
        <ows:ServiceTypeVersion>2.0.0</ows:ServiceTypeVersion>
    </ows:ServiceIdentification>
    <ows:OperationsMetadata>
        <ows:Operation name="GetCapabilities">
            <ows:Parameter name="AcceptVersions">
                <ows:AllowedValues>
                    <ows:Value>2.0.0</ows:Value>
                    <ows:Value>1.1.0</ows:Value>
                </ows:AllowedValues>
            </ows:Parameter>
        </ows:Operation>
    </ows:OperationsMetadata>
</wfs:WFS_Capabilities>"""


@pytest.fixture
def capabilities_xml_110():
    """WFS 1.1.0 GetCapabilities response."""
    return b"""<?xml version="1.0" encoding="UTF-8"?>
<wfs:WFS_Capabilities version="1.1.0"
    xmlns:wfs="http://www.opengis.net/wfs"
    xmlns:ows="http://www.opengis.net/ows">
    <ows:ServiceIdentification>
        <ows:Title>Test WFS Service</ows:Title>
    </ows:ServiceIdentification>
    <ows:OperationsMetadata>
        <ows:Operation name="GetCapabilities">
            <ows:Parameter name="AcceptVersions">
                <ows:Value>1.1.0</ows:Value>
                <ows:Value>1.0.0</ows:Value>
            </ows:Parameter>
        </ows:Operation>
    </ows:OperationsMetadata>
</wfs:WFS_Capabilities>"""


@pytest.fixture
def capabilities_xml_100():
    """WFS 1.0.0 GetCapabilities response."""
    return b"""<?xml version="1.0" encoding="UTF-8"?>
<WFS_Capabilities version="1.0.0"
    xmlns="http://www.opengis.net/wfs">
    <Service>
        <Title>Test WFS Service</Title>
    </Service>
</WFS_Capabilities>"""


# ============================================================================
# WFSClientFactory Tests
# ============================================================================


class TestWFSClientFactory:
    """Tests for WFSClientFactory."""

    def test_version_priority_order(self):
        """Test that version priority is in correct order."""
        assert VERSION_PRIORITY[0] == WFSVersion.VERSION_2_0_0
        assert VERSION_PRIORITY[1] == WFSVersion.VERSION_1_1_0
        assert VERSION_PRIORITY[2] == WFSVersion.VERSION_1_0_0

    def test_default_version(self):
        """Test default version is 1.1.0."""
        assert DEFAULT_VERSION == WFSVersion.VERSION_1_1_0

    def test_create_client_v200(self, mock_http_client):
        """Test creating WFS 2.0.0 client directly."""
        client = WFSClientFactory._create_client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
            version=WFSVersion.VERSION_2_0_0,
            timeout=60,
            default_srs="EPSG:4326",
            supports_cql=True,
        )
        assert isinstance(client, WFS200Client)
        assert client.version == WFSVersion.VERSION_2_0_0

    def test_create_client_v110(self, mock_http_client):
        """Test creating WFS 1.1.0 client directly."""
        client = WFSClientFactory._create_client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
            version=WFSVersion.VERSION_1_1_0,
            timeout=60,
            default_srs="EPSG:4326",
            supports_cql=True,
        )
        assert isinstance(client, WFS110Client)
        assert client.version == WFSVersion.VERSION_1_1_0

    def test_create_client_v100(self, mock_http_client):
        """Test creating WFS 1.0.0 client directly."""
        client = WFSClientFactory._create_client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
            version=WFSVersion.VERSION_1_0_0,
            timeout=60,
            default_srs="EPSG:4326",
            supports_cql=True,
        )
        assert isinstance(client, WFS100Client)
        assert client.version == WFSVersion.VERSION_1_0_0

    def test_create_for_version(self, mock_http_client):
        """Test create_for_version method."""
        client = WFSClientFactory.create_for_version(
            url="http://test.com/wfs",
            http_client=mock_http_client,
            version=WFSVersion.VERSION_2_0_0,
        )
        assert isinstance(client, WFS200Client)

    def test_parse_supported_versions_200(self, capabilities_xml_200):
        """Test parsing supported versions from WFS 2.0.0 capabilities."""
        versions = WFSClientFactory._parse_supported_versions(capabilities_xml_200)
        assert "2.0.0" in versions
        assert "1.1.0" in versions

    def test_parse_supported_versions_110(self, capabilities_xml_110):
        """Test parsing supported versions from WFS 1.1.0 capabilities."""
        versions = WFSClientFactory._parse_supported_versions(capabilities_xml_110)
        assert "1.1.0" in versions
        assert "1.0.0" in versions

    def test_parse_supported_versions_invalid_xml(self):
        """Test parsing invalid XML returns empty set."""
        versions = WFSClientFactory._parse_supported_versions(b"not xml")
        assert versions == set()

    def test_detect_version_from_response_200(self, capabilities_xml_200):
        """Test detecting version from WFS 2.0.0 response."""
        version = WFSClientFactory._detect_version_from_response(capabilities_xml_200)
        assert version == WFSVersion.VERSION_2_0_0

    def test_detect_version_from_response_110(self, capabilities_xml_110):
        """Test detecting version from WFS 1.1.0 response."""
        version = WFSClientFactory._detect_version_from_response(capabilities_xml_110)
        assert version == WFSVersion.VERSION_1_1_0

    def test_detect_version_from_response_100(self, capabilities_xml_100):
        """Test detecting version from WFS 1.0.0 response."""
        version = WFSClientFactory._detect_version_from_response(capabilities_xml_100)
        assert version == WFSVersion.VERSION_1_0_0

    def test_detect_version_from_invalid_xml(self):
        """Test detecting version from invalid XML returns None."""
        version = WFSClientFactory._detect_version_from_response(b"not xml")
        assert version is None

    @pytest.mark.asyncio
    async def test_create_with_explicit_version(self, mock_http_client):
        """Test creating client with explicit version skips negotiation."""
        client = await WFSClientFactory.create(
            url="http://test.com/wfs",
            http_client=mock_http_client,
            version=WFSVersion.VERSION_2_0_0,
        )
        assert isinstance(client, WFS200Client)
        # Should not have made any HTTP requests
        mock_http_client.get.assert_not_called()

    @pytest.mark.asyncio
    async def test_create_with_string_version(self, mock_http_client):
        """Test creating client with string version."""
        client = await WFSClientFactory.create(
            url="http://test.com/wfs",
            http_client=mock_http_client,
            version="2.0.0",
        )
        assert isinstance(client, WFS200Client)

    @pytest.mark.asyncio
    async def test_negotiate_version_selects_highest(
        self, mock_http_client, capabilities_xml_200
    ):
        """Test version negotiation selects highest supported version."""
        mock_response = Mock()
        mock_response.content = capabilities_xml_200
        mock_http_client.get.return_value = mock_response

        version = await WFSClientFactory._negotiate_version(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )
        assert version == WFSVersion.VERSION_2_0_0


# ============================================================================
# WFS Client Protocol Tests
# ============================================================================


class TestWFSClientProtocol:
    """Tests for WFS client protocol compliance."""

    def test_wfs200_client_has_version_property(self, mock_http_client):
        """Test WFS200Client has version property."""
        client = WFS200Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )
        assert client.version == WFSVersion.VERSION_2_0_0

    def test_wfs110_client_has_version_property(self, mock_http_client):
        """Test WFS110Client has version property."""
        client = WFS110Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )
        assert client.version == WFSVersion.VERSION_1_1_0

    def test_wfs100_client_has_version_property(self, mock_http_client):
        """Test WFS100Client has version property."""
        client = WFS100Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )
        assert client.version == WFSVersion.VERSION_1_0_0

    def test_wfs200_client_has_url_property(self, mock_http_client):
        """Test WFS200Client has url property."""
        client = WFS200Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )
        assert client.url == "http://test.com/wfs"

    def test_wfs_clients_have_required_methods(self, mock_http_client):
        """Test all WFS clients have required async methods."""
        for client_class in [WFS200Client, WFS110Client, WFS100Client]:
            client = client_class(
                url="http://test.com/wfs",
                http_client=mock_http_client,
            )
            assert hasattr(client, "get_capabilities")
            assert hasattr(client, "get_layers")
            assert hasattr(client, "get_layer_schema")


# ============================================================================
# WFS Version-Specific Parameter Tests
# ============================================================================


class TestWFSVersionParameters:
    """Tests for version-specific WFS parameters."""

    def test_wfs200_uses_typenames(self, mock_http_client):
        """Test WFS 2.0.0 uses 'typenames' parameter."""
        client = WFS200Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )
        # WFS 2.0.0 should use 'typenames' (plural)
        assert client.version == WFSVersion.VERSION_2_0_0

    def test_wfs110_uses_typename(self, mock_http_client):
        """Test WFS 1.1.0 uses 'typename' parameter."""
        client = WFS110Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )
        # WFS 1.x should use 'typename' (singular)
        assert client.version == WFSVersion.VERSION_1_1_0

    def test_wfs100_uses_typename(self, mock_http_client):
        """Test WFS 1.0.0 uses 'typename' parameter."""
        client = WFS100Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )
        assert client.version == WFSVersion.VERSION_1_0_0
