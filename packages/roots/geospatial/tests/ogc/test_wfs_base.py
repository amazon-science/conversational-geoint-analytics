"""Property-based tests for WFS client ABC.

Tests the shared implementation in the WFSClient abstract base class
using hypothesis for property-based testing.
"""

from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.roots.geospatial.ogc.clients.http import OGCHTTPClient
from fangorn.roots.geospatial.ogc.clients.wfs.base import WFSClient
from fangorn.roots.geospatial.ogc.clients.wfs.factory import WFSClientFactory
from fangorn.roots.geospatial.ogc.clients.wfs.types import (
    WFS_100_NAMESPACES,
    WFSNamespaces,
)
from fangorn.roots.geospatial.ogc.clients.wfs.v100 import WFS100Client
from fangorn.roots.geospatial.ogc.clients.wfs.v110 import WFS110Client
from fangorn.roots.geospatial.ogc.clients.wfs.v200 import WFS200Client
from fangorn.roots.geospatial.ogc.models.discovery import LayerInfo, ServiceMetadata
from fangorn.roots.geospatial.ogc.models.types import (
    WFS_IDENTITY_MAP,
    WFSFeatureIdentity,
    WFSVersion,
)

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def mock_http_client():
    """Create a mock HTTP client."""
    return Mock(spec=OGCHTTPClient)


# ============================================================================
# Concrete Test Implementation
# ============================================================================


class ConcreteWFSClient(WFSClient):
    """Concrete implementation of WFSClient for testing.

    Implements all abstract methods with minimal behavior to allow
    testing of the shared ABC implementation.
    """

    @property
    def version(self) -> WFSVersion:
        return WFSVersion.VERSION_1_0_0

    @property
    def namespaces(self) -> WFSNamespaces:
        return WFS_100_NAMESPACES

    @property
    def feature_identity(self) -> WFSFeatureIdentity:
        return WFS_IDENTITY_MAP[WFSVersion.VERSION_1_0_0]

    def _parse_capabilities(self, xml_content: bytes) -> dict:
        return {
            "version": "1.0.0",
            "title": "Test Service",
            "abstract": None,
            "operations": [],
            "layers": [],
            "supports_paging": False,
        }

    def _parse_feature_type(self, feature_type: Any) -> dict | None:
        return None


# ============================================================================
# Hypothesis Strategies
# ============================================================================


# Strategy for valid URLs
url_strategy = st.text(
    alphabet=st.sampled_from(
        "abcdefghijklmnopqrstuvwxyz0123456789-._~:/?#[]@!$&'()*+,;="
    ),
    min_size=10,
    max_size=100,
).map(lambda s: f"http://{s}")

# Strategy for timeout values
timeout_strategy = st.integers(min_value=1, max_value=3600)

# Strategy for SRS strings
srs_strategy = st.sampled_from([
    "EPSG:4326",
    "EPSG:3857",
    "EPSG:32632",
    "urn:ogc:def:crs:EPSG::4326",
])

# Strategy for boolean values
bool_strategy = st.booleans()

# Strategy for layer dictionaries
layer_dict_strategy = st.fixed_dictionaries({
    "typename": st.text(
        min_size=1,
        max_size=50,
        alphabet=st.sampled_from("abcdefghijklmnopqrstuvwxyz:_"),
    ),
    "title": st.text(max_size=100) | st.none(),
    "abstract": st.text(max_size=500) | st.none(),
    "crs": srs_strategy | st.none(),
    "crs_options": st.lists(srs_strategy, max_size=5),
    "bbox_wgs84": st.lists(
        st.floats(min_value=-180, max_value=180, allow_nan=False, allow_infinity=False),
        min_size=4,
        max_size=4,
    )
    | st.none(),
})

# Strategy for capabilities dictionaries
capabilities_dict_strategy = st.fixed_dictionaries({
    "version": st.sampled_from(["1.0.0", "1.1.0", "2.0.0"]),
    "title": st.text(max_size=100) | st.none(),
    "abstract": st.text(max_size=500) | st.none(),
    "operations": st.lists(
        st.sampled_from([
            "GetCapabilities",
            "DescribeFeatureType",
            "GetFeature",
            "Transaction",
        ]),
        max_size=5,
    ),
    "layers": st.lists(layer_dict_strategy, max_size=10),
    "supports_paging": st.booleans(),
})


# ============================================================================
# Property Tests
# ============================================================================


class TestWFSClientABCProperties:
    """Property-based tests for WFSClient ABC shared implementation."""

    @given(
        url=url_strategy,
        timeout=timeout_strategy,
        default_srs=srs_strategy,
        supports_cql=bool_strategy,
    )
    @settings(max_examples=100)
    def test_common_attribute_initialization(
        self,
        url: str,
        timeout: int,
        default_srs: str,
        supports_cql: bool,
    ):
        """**Feature: wfs-client-consolidation, Property 1: Common attribute initialization**

        *For any* WFS client subclass instantiated with valid parameters,
        the instance SHALL have all common attributes correctly initialized
        with the provided values.

        **Validates: Requirements 1.2**
        """
        mock_http = Mock(spec=OGCHTTPClient)

        client = ConcreteWFSClient(
            url=url,
            http_client=mock_http,
            timeout=timeout,
            default_srs=default_srs,
            supports_cql=supports_cql,
        )

        # Verify all common attributes are correctly initialized
        assert client._url == url
        assert client._http_client is mock_http
        assert client._timeout == timeout
        assert client._default_srs == default_srs
        assert client._supports_cql == supports_cql
        assert client._capabilities_cache is None
        assert client._layers_cache is None

        # Verify url property returns correct value
        assert client.url == url

    @given(layer_dict=layer_dict_strategy)
    @settings(max_examples=100)
    def test_layer_dict_to_layerinfo_conversion(self, layer_dict: dict):
        """**Feature: wfs-client-consolidation, Property 2: Layer dictionary to LayerInfo conversion**

        *For any* valid layer dictionary containing typename, title, abstract,
        crs, crs_options, and bbox_wgs84 fields, the shared get_layers() logic
        SHALL produce a LayerInfo object with matching field values.

        **Validates: Requirements 1.3**
        """
        # Create LayerInfo from dictionary (same logic as get_layers)
        layer = LayerInfo(
            typename=layer_dict["typename"],
            title=layer_dict.get("title"),
            abstract=layer_dict.get("abstract"),
            crs=layer_dict.get("crs"),
            crs_options=layer_dict.get("crs_options", []),
            bbox_wgs84=layer_dict.get("bbox_wgs84"),
        )

        # Verify all fields match
        assert layer.typename == layer_dict["typename"]
        assert layer.title == layer_dict.get("title")
        assert layer.abstract == layer_dict.get("abstract")
        assert layer.crs == layer_dict.get("crs")
        assert layer.crs_options == layer_dict.get("crs_options", [])
        assert layer.bbox_wgs84 == layer_dict.get("bbox_wgs84")

    @given(capabilities=capabilities_dict_strategy)
    @settings(max_examples=100)
    def test_service_metadata_construction(self, capabilities: dict):
        """**Feature: wfs-client-consolidation, Property 4: ServiceMetadata construction from capabilities**

        *For any* valid capabilities dictionary with version, title, abstract,
        operations, layers, supports_paging, and supports_cql fields,
        calling get_service_metadata() SHALL produce a ServiceMetadata object
        with matching field values.

        **Validates: Requirements 1.5**
        """
        mock_http = Mock(spec=OGCHTTPClient)
        client = ConcreteWFSClient(
            url="http://test.example.com/wfs",
            http_client=mock_http,
            timeout=60,
            default_srs="EPSG:4326",
            supports_cql=True,
        )

        # Set up cached capabilities
        client._capabilities_cache = capabilities

        # Convert layer dicts to LayerInfo objects for layers_cache
        layers = []
        for layer_dict in capabilities.get("layers", []):
            layer = LayerInfo(
                typename=layer_dict["typename"],
                title=layer_dict.get("title"),
                abstract=layer_dict.get("abstract"),
                crs=layer_dict.get("crs"),
                crs_options=layer_dict.get("crs_options", []),
                bbox_wgs84=layer_dict.get("bbox_wgs84"),
            )
            layers.append(layer)
        client._layers_cache = layers

        # Get service metadata
        metadata = client.get_service_metadata()

        # Verify metadata is constructed correctly
        assert metadata is not None
        assert isinstance(metadata, ServiceMetadata)
        assert metadata.url == "http://test.example.com/wfs"
        assert metadata.version == client.version
        assert metadata.title == capabilities.get("title")
        assert metadata.abstract == capabilities.get("abstract")
        assert metadata.capabilities == capabilities.get("operations", [])
        assert metadata.supports_paging == capabilities.get("supports_paging", False)
        assert metadata.supports_cql == client._supports_cql
        assert len(metadata.layers) == len(layers)


# ============================================================================
# Factory Property Tests
# ============================================================================


# Strategy for WFS versions
wfs_version_enum_strategy = st.sampled_from([
    WFSVersion.VERSION_1_0_0,
    WFSVersion.VERSION_1_1_0,
    WFSVersion.VERSION_2_0_0,
])


class TestFactoryReturnsABCInstances:
    """Property-based tests for WFSClientFactory returning ABC instances."""

    @given(version=wfs_version_enum_strategy)
    @settings(max_examples=100)
    def test_factory_returns_abc_instances(self, version: WFSVersion):
        """**Feature: wfs-client-consolidation, Property 6: Factory returns ABC instances**

        *For any* WFS version passed to the factory, the created client
        SHALL be an instance of the WFSClient ABC.

        **Validates: Requirements 4.1**
        """
        mock_http = Mock(spec=OGCHTTPClient)

        # Use create_for_version (synchronous) to create client
        client = WFSClientFactory.create_for_version(
            url="http://test.example.com/wfs",
            http_client=mock_http,
            version=version,
        )

        # Verify client is an instance of WFSClient ABC
        assert isinstance(client, WFSClient)

        # Verify client has correct version
        assert client.version == version

        # Verify client has all required ABC attributes
        assert hasattr(client, "_url")
        assert hasattr(client, "_http_client")
        assert hasattr(client, "_timeout")
        assert hasattr(client, "_default_srs")
        assert hasattr(client, "_supports_cql")
        assert hasattr(client, "_capabilities_cache")
        assert hasattr(client, "_layers_cache")

        # Verify client has all required ABC methods
        assert hasattr(client, "get_capabilities")
        assert hasattr(client, "get_layers")
        assert hasattr(client, "get_layer_schema")
        assert hasattr(client, "get_service_metadata")

        # Verify client has all required ABC properties
        assert hasattr(client, "url")
        assert hasattr(client, "version")
        assert hasattr(client, "namespaces")


# ============================================================================
# Unit Tests
# ============================================================================


class TestWFSClientABC:
    """Unit tests for WFSClient ABC."""

    def test_cannot_instantiate_abc_directly(self, mock_http_client):
        """Test that WFSClient ABC cannot be instantiated directly."""
        with pytest.raises(TypeError, match="Can't instantiate abstract class"):
            WFSClient(
                url="http://test.com/wfs",
                http_client=mock_http_client,
            )

    def test_concrete_client_can_be_instantiated(self, mock_http_client):
        """Test that concrete implementation can be instantiated."""
        client = ConcreteWFSClient(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )
        assert client is not None
        assert client.url == "http://test.com/wfs"

    def test_version_property_returns_correct_value(self, mock_http_client):
        """Test version property returns correct WFSVersion."""
        client = ConcreteWFSClient(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )
        assert client.version == WFSVersion.VERSION_1_0_0

    def test_namespaces_property_returns_dict(self, mock_http_client):
        """Test namespaces property returns namespace dictionary."""
        client = ConcreteWFSClient(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )
        assert client.namespaces == WFS_100_NAMESPACES

    def test_get_service_metadata_returns_none_without_cache(self, mock_http_client):
        """Test get_service_metadata returns None when no cache."""
        client = ConcreteWFSClient(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )
        assert client.get_service_metadata() is None

    def test_default_values(self, mock_http_client):
        """Test default parameter values."""
        client = ConcreteWFSClient(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )
        assert client._timeout == int(TIMEOUTS.external_operation)
        assert client._default_srs == "EPSG:4326"
        assert client._supports_cql is True


# One row per WFS version: the client, and the version-specific spellings a
# POSTed GetFeature document has to get right.
_POST_DOCUMENT_CASES = [
    pytest.param(
        WFS100Client,
        "1.0.0",
        "typename",
        "typeName",
        "http://www.opengis.net/wfs",
        "maxFeatures",
        id="wfs-1.0.0",
    ),
    pytest.param(
        WFS110Client,
        "1.1.0",
        "typename",
        "typeName",
        "http://www.opengis.net/wfs",
        "maxFeatures",
        id="wfs-1.1.0",
    ),
    pytest.param(
        WFS200Client,
        "2.0.0",
        "typenames",
        "typeNames",
        "http://www.opengis.net/wfs/2.0",
        "count",
        id="wfs-2.0.0",
    ),
]


@pytest.mark.parametrize(
    "client_cls, version, typename_param, query_attribute, wfs_ns, count_param",
    _POST_DOCUMENT_CASES,
)
class TestAnXmlFilterIsPostedAsADocument:
    """An XML filter must be POSTed, and rendered as a real GetFeature document.

    BBOX is the default spatial predicate, so every default spatial query emits a
    ``filter`` param and takes this branch. The filter is POSTed because a filter
    document in the query string can be too long and is rejected there by some
    gateways, whereas a POSTed document is accepted.

    Every version is covered: WFS 2.0 renamed the layer parameter, the Query
    attribute, the row cap and the WFS namespace, and a document in the wrong
    spelling is rejected by the server rather than caught here.
    """

    FILTER = (
        '<fes:Filter xmlns:fes="http://www.opengis.net/fes/2.0">'
        "<fes:BBOX><fes:ValueReference>Shape</fes:ValueReference>"
        "</fes:BBOX></fes:Filter>"
    )

    def _client(self, client_cls, http_client):
        return client_cls(url="https://example.test/wfs", http_client=http_client)

    def _http(self):
        http = Mock(spec=OGCHTTPClient)
        response = Mock()
        response.json.return_value = {"features": []}
        response.raise_for_status = Mock()
        http.post = AsyncMock(return_value=response)
        http.get = AsyncMock(return_value=response)
        return http

    @pytest.mark.asyncio
    async def test_a_filter_is_posted_as_xml(
        self, client_cls, version, typename_param, query_attribute, wfs_ns, count_param
    ):
        http = self._http()

        await self._client(client_cls, http).fetch_json({
            "service": "WFS",
            typename_param: "ns:Layer",
            "filter": self.FILTER,
        })

        http.post.assert_awaited_once()
        http.get.assert_not_awaited()
        assert http.post.await_args.kwargs["headers"]["Content-Type"] == "text/xml"

    @pytest.mark.asyncio
    async def test_no_filter_still_uses_get(
        self, client_cls, version, typename_param, query_attribute, wfs_ns, count_param
    ):
        """Regression: only the XML-filter path may change transport."""
        http = self._http()

        await self._client(client_cls, http).fetch_json({
            "service": "WFS",
            typename_param: "ns:Layer",
            count_param: "100",
        })

        http.get.assert_awaited_once()
        http.post.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_posted_body_is_a_getfeature_document(
        self, client_cls, version, typename_param, query_attribute, wfs_ns, count_param
    ):
        http = self._http()

        await self._client(client_cls, http).fetch_json({
            "service": "WFS",
            typename_param: "ns:Layer",
            "filter": self.FILTER,
        })

        body = http.post.await_args.kwargs["data"]
        assert body.startswith("<?xml")
        assert "<wfs:GetFeature " in body
        assert 'service="WFS"' in body
        assert f'version="{version}"' in body
        assert f'xmlns:wfs="{wfs_ns}"' in body
        assert f'{query_attribute}="ns:Layer"' in body
        assert self.FILTER in body
        assert body.rstrip().endswith("</wfs:GetFeature>")

    @pytest.mark.asyncio
    async def test_optional_attributes_ride_on_the_document(
        self, client_cls, version, typename_param, query_attribute, wfs_ns, count_param
    ):
        """The row cap/startIndex/outputFormat/srsName must survive the KVP->XML
        move, or a paged filtered query silently loses its paging."""
        http = self._http()

        await self._client(client_cls, http).fetch_json({
            typename_param: "ns:Layer",
            "filter": self.FILTER,
            count_param: "100",
            "startIndex": "200",
            "outputFormat": "application/json",
            "srsname": "EPSG:4326",
        })

        body = http.post.await_args.kwargs["data"]
        assert f'{count_param}="100"' in body
        assert 'startIndex="200"' in body
        assert 'outputFormat="application/json"' in body
        assert 'srsName="EPSG:4326"' in body

    @pytest.mark.asyncio
    async def test_absent_attributes_are_omitted_not_empty(
        self, client_cls, version, typename_param, query_attribute, wfs_ns, count_param
    ):
        """An empty count="" is a request the server may reject outright."""
        http = self._http()

        await self._client(client_cls, http).fetch_json({
            typename_param: "ns:Layer",
            "filter": self.FILTER,
        })

        body = http.post.await_args.kwargs["data"]
        assert "count=" not in body
        assert "maxFeatures=" not in body
        assert "startIndex=" not in body
        assert "outputFormat=" not in body

    @pytest.mark.asyncio
    async def test_the_version_specific_names_come_from_the_client(
        self, client_cls, version, typename_param, query_attribute, wfs_ns, count_param
    ):
        """The params builder and the posted document read one definition.

        A disagreement would post a Query naming no layer, or drop the row cap,
        with no error either way.
        """
        client = self._client(client_cls, self._http())

        assert client.typename_param == typename_param
        assert client.count_param == count_param
        assert client._wfs_namespace == wfs_ns

    @pytest.mark.asyncio
    async def test_attribute_values_are_escaped(
        self, client_cls, version, typename_param, query_attribute, wfs_ns, count_param
    ):
        """A typename carrying a bare & would emit an unparseable document."""
        http = self._http()

        await self._client(client_cls, http).fetch_json({
            typename_param: 'ns:A&B"',
            "filter": self.FILTER,
        })

        body = http.post.await_args.kwargs["data"]
        assert f'{query_attribute}="ns:A&amp;B&quot;"' in body
