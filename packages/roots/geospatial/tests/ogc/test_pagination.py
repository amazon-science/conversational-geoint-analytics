"""Tests for OGC WFS pagination.

Tests the pagination functionality in WFS clients and query service.
"""

from unittest.mock import AsyncMock, Mock

import pytest

from fangorn.roots.geospatial.ogc.clients.http import OGCHTTPClient
from fangorn.roots.geospatial.ogc.clients.wfs.v110 import WFS110Client
from fangorn.roots.geospatial.ogc.clients.wfs.v200 import WFS200Client
from fangorn.roots.geospatial.ogc.models.discovery import ServiceMetadata
from fangorn.roots.geospatial.ogc.models.query import WFSFeatureCollection
from fangorn.roots.geospatial.ogc.models.types import WFSLink, WFSVersion
from fangorn.roots.geospatial.ogc.services.wfs.query import WFSQueryService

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
def mock_wfs_client(mock_http_client):
    """Create a mock WFS 2.0.0 client with pre-populated capabilities."""
    client = WFS200Client(
        url="http://test.com/wfs",
        http_client=mock_http_client,
    )
    # Pre-populate capabilities cache so get_service_metadata() works
    client._capabilities_cache = {
        "version": "2.0.0",
        "title": "Test WFS",
        "abstract": None,
        "operations": ["GetCapabilities", "GetFeature"],
        "layers": [],
        "supports_paging": True,
    }
    return client


@pytest.fixture
def mock_wfs_client_110(mock_http_client):
    """Create a mock WFS 1.1.0 client with pre-populated capabilities."""
    client = WFS110Client(
        url="http://test.com/wfs",
        http_client=mock_http_client,
    )
    # Pre-populate capabilities cache so get_service_metadata() works
    client._capabilities_cache = {
        "version": "1.1.0",
        "title": "Test WFS",
        "abstract": None,
        "operations": ["GetCapabilities", "GetFeature"],
        "layers": [],
        "supports_paging": False,
        "supports_paging_with_start_index": True,
    }
    return client


def create_feature_collection(
    num_features: int,
    start_id: int = 0,
    number_matched: int | None = None,
    has_next: bool = False,
) -> WFSFeatureCollection:
    """Create a WFSFeatureCollection with specified number of features.

    Args:
        num_features: Number of features to create.
        start_id: Starting ID for features.
        number_matched: Total number of matched features.
        has_next: Whether to include a next page link.

    Returns:
        WFSFeatureCollection instance.
    """
    features = [
        {
            "type": "Feature",
            "id": f"feature.{start_id + i}",
            "geometry": {"type": "Point", "coordinates": [0.0, 0.0]},
            "properties": {"name": f"Feature {start_id + i}"},
        }
        for i in range(num_features)
    ]

    links = []
    if has_next:
        links.append({
            "href": f"http://test.com/wfs?startIndex={start_id + num_features}",
            "rel": "next",
            "title": "next page",
        })

    return WFSFeatureCollection(
        type="FeatureCollection",
        features=features,
        numberMatched=number_matched,
        numberReturned=num_features,
        links=links,
    )


# ============================================================================
# WFS Client Pagination Tests
# ============================================================================


class TestWFS100ClientPagination:
    """Tests for WFS 1.0.0 client paging capabilities."""

    @pytest.mark.asyncio
    async def test_service_metadata_paging_false(self, mock_http_client):
        """Test WFS 1.0.0 service metadata reports paging as not supported."""
        from fangorn.roots.geospatial.ogc.clients.wfs.v100 import WFS100Client

        client = WFS100Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )

        # Manually set capabilities cache to simulate fetched capabilities
        client._capabilities_cache = {
            "version": "1.0.0",
            "title": "Test",
            "abstract": None,
            "operations": [],
            "layers": [],
            "supports_paging": False,
        }

        metadata = client.get_service_metadata()
        assert metadata is not None
        assert metadata.supports_paging is False


# ============================================================================
# WFSFeatureCollection Pagination Metadata Tests
# ============================================================================


class TestWFSFeatureCollectionPagination:
    """Tests for WFSFeatureCollection pagination metadata."""

    def test_has_next_with_link(self):
        """Test has_next returns True when next link exists."""
        collection = create_feature_collection(10, has_next=True)
        assert collection.has_next is True

    def test_has_next_without_link(self):
        """Test has_next returns False when no next link."""
        collection = create_feature_collection(10, has_next=False)
        assert collection.has_next is False

    def test_next_page_url_with_link(self):
        """Test next_page_url returns URL when next link exists."""
        collection = create_feature_collection(10, start_id=0, has_next=True)
        assert collection.next_page_url is not None
        assert "startIndex=10" in collection.next_page_url

    def test_next_page_url_without_link(self):
        """Test next_page_url returns None when no next link."""
        collection = create_feature_collection(10, has_next=False)
        assert collection.next_page_url is None

    def test_number_matched_field(self):
        """Test numberMatched field is properly set."""
        collection = create_feature_collection(10, number_matched=100)
        assert collection.number_matched == 100

    def test_number_returned_field(self):
        """Test numberReturned field is properly set."""
        collection = create_feature_collection(10)
        assert collection.number_returned == 10


# ============================================================================
# WFSLink Model Tests
# ============================================================================


class TestWFSLinkModel:
    """Tests for WFSLink model validation."""

    def test_wfs_link_required_fields(self):
        """Test WFSLink requires href and rel fields."""
        link = WFSLink(href="http://example.com/next", rel="next")
        assert link.href == "http://example.com/next"
        assert link.rel == "next"
        assert link.type is None
        assert link.title is None

    def test_wfs_link_all_fields(self):
        """Test WFSLink with all fields populated."""
        link = WFSLink(
            href="http://example.com/next",
            rel="next",
            type="application/json",
            title="Next Page",
        )
        assert link.href == "http://example.com/next"
        assert link.rel == "next"
        assert link.type == "application/json"
        assert link.title == "Next Page"

    def test_wfs_link_missing_href_raises(self):
        """Test WFSLink raises error when href is missing."""
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            WFSLink(rel="next")

    def test_wfs_link_missing_rel_raises(self):
        """Test WFSLink raises error when rel is missing."""
        import pydantic

        with pytest.raises(pydantic.ValidationError):
            WFSLink(href="http://example.com/next")

    def test_wfs_link_from_dict(self):
        """Test WFSLink can be created from dictionary."""
        data = {
            "href": "http://example.com/next",
            "rel": "next",
            "type": "application/json",
        }
        link = WFSLink(**data)
        assert link.href == "http://example.com/next"
        assert link.rel == "next"

    def test_wfs_link_self_rel(self):
        """Test WFSLink with rel='self'."""
        link = WFSLink(href="http://example.com/current", rel="self")
        assert link.rel == "self"


# ============================================================================
# WFSFeatureCollection Link Extraction Tests
# ============================================================================


class TestWFSFeatureCollectionLinkExtraction:
    """Tests for WFSFeatureCollection link extraction logic."""

    def test_has_next_with_rel_next(self):
        """Test has_next returns True when link has rel='next'."""
        collection = WFSFeatureCollection(
            type="FeatureCollection",
            features=[],
            links=[WFSLink(href="http://example.com/next", rel="next")],
        )
        assert collection.has_next is True

    def test_has_next_with_rel_self_only(self):
        """Test has_next returns False when only rel='self' link exists."""
        collection = WFSFeatureCollection(
            type="FeatureCollection",
            features=[],
            links=[WFSLink(href="http://example.com/self", rel="self")],
        )
        assert collection.has_next is False

    def test_has_next_with_multiple_links(self):
        """Test has_next finds next link among multiple links."""
        collection = WFSFeatureCollection(
            type="FeatureCollection",
            features=[],
            links=[
                WFSLink(href="http://example.com/self", rel="self"),
                WFSLink(href="http://example.com/next", rel="next"),
                WFSLink(href="http://example.com/prev", rel="prev"),
            ],
        )
        assert collection.has_next is True

    def test_has_next_empty_links(self):
        """Test has_next returns False with empty links list."""
        collection = WFSFeatureCollection(
            type="FeatureCollection",
            features=[],
            links=[],
        )
        assert collection.has_next is False

    def test_next_page_url_extracts_href(self):
        """Test next_page_url extracts href from next link."""
        collection = WFSFeatureCollection(
            type="FeatureCollection",
            features=[],
            links=[WFSLink(href="http://example.com/page2", rel="next")],
        )
        assert collection.next_page_url == "http://example.com/page2"

    def test_next_page_url_with_multiple_links(self):
        """Test next_page_url finds correct link among multiple."""
        collection = WFSFeatureCollection(
            type="FeatureCollection",
            features=[],
            links=[
                WFSLink(href="http://example.com/self", rel="self"),
                WFSLink(href="http://example.com/page2", rel="next"),
            ],
        )
        assert collection.next_page_url == "http://example.com/page2"

    def test_next_page_url_returns_none_without_next(self):
        """Test next_page_url returns None when no next link."""
        collection = WFSFeatureCollection(
            type="FeatureCollection",
            features=[],
            links=[WFSLink(href="http://example.com/self", rel="self")],
        )
        assert collection.next_page_url is None

    def test_next_page_url_returns_first_next_link(self):
        """Test next_page_url returns first next link if multiple exist."""
        collection = WFSFeatureCollection(
            type="FeatureCollection",
            features=[],
            links=[
                WFSLink(href="http://example.com/page2", rel="next"),
                WFSLink(href="http://example.com/page3", rel="next"),
            ],
        )
        assert collection.next_page_url == "http://example.com/page2"


# ============================================================================
# Pagination Strategy Tests
# ============================================================================


class TestGetPaginationStrategy:
    """Tests for _get_pagination_strategy method."""

    @pytest.fixture
    def wfs200_service(self, mock_wfs_client):
        """Create a WFS 2.0.0 query service."""
        return WFSQueryService(mock_wfs_client)

    @pytest.fixture
    def wfs110_service(self, mock_wfs_client_110):
        """Create a WFS 1.1.0 query service."""
        return WFSQueryService(mock_wfs_client_110)

    @pytest.fixture
    def wfs100_service(self, mock_http_client):
        """Create a WFS 1.0.0 query service."""
        from fangorn.roots.geospatial.ogc.clients.wfs.v100 import WFS100Client

        client = WFS100Client(
            url="http://test.com/wfs",
            http_client=mock_http_client,
        )
        return WFSQueryService(client)

    def test_wfs200_link_preferred_when_paging_supported(self, wfs200_service):
        """Test WFS 2.0.0 returns link_preferred when paging supported."""
        metadata = ServiceMetadata(
            url="http://test.com/wfs",
            version=WFSVersion.VERSION_2_0_0,
            supports_paging=True,
        )

        strategy = wfs200_service._get_pagination_strategy(metadata)

        assert strategy == "link_preferred"

    def test_wfs200_none_when_paging_not_supported(self, wfs200_service):
        """Test WFS 2.0.0 returns none when paging not supported."""
        metadata = ServiceMetadata(
            url="http://test.com/wfs",
            version=WFSVersion.VERSION_2_0_0,
            supports_paging=False,
        )

        strategy = wfs200_service._get_pagination_strategy(metadata)

        assert strategy == "none"

    def test_wfs110_start_index_when_supported(self, wfs110_service):
        """Test WFS 1.1.0 returns start_index when supported."""
        metadata = ServiceMetadata(
            url="http://test.com/wfs",
            version=WFSVersion.VERSION_1_1_0,
            supports_paging=True,
            supports_paging_with_start_index=True,
        )

        strategy = wfs110_service._get_pagination_strategy(metadata)

        assert strategy == "start_index"

    def test_wfs110_none_when_start_index_not_supported(self, wfs110_service):
        """Test WFS 1.1.0 returns none when startIndex not supported."""
        metadata = ServiceMetadata(
            url="http://test.com/wfs",
            version=WFSVersion.VERSION_1_1_0,
            supports_paging=True,
            supports_paging_with_start_index=False,
        )

        strategy = wfs110_service._get_pagination_strategy(metadata)

        assert strategy == "none"

    def test_wfs100_always_none(self, wfs100_service):
        """Test WFS 1.0.0 always returns none."""
        metadata = ServiceMetadata(
            url="http://test.com/wfs",
            version=WFSVersion.VERSION_1_0_0,
            supports_paging=False,
        )

        strategy = wfs100_service._get_pagination_strategy(metadata)

        assert strategy == "none"

    def test_none_metadata_returns_none(self, wfs200_service):
        """Test None metadata returns none strategy."""
        strategy = wfs200_service._get_pagination_strategy(None)

        assert strategy == "none"


# ============================================================================
# Link-Based Page Fetch Tests
# ============================================================================


class TestFetchNextPageJson:
    """Link-based paging must never turn a bad link into a crash.

    ``retrieve_pages`` prefers a server-supplied ``next`` link. A link that is
    absent or dead has to end the page loop, not abort the whole query — the
    pages already collected are a valid result.
    """

    @pytest.fixture
    def wfs200_service(self, mock_wfs_client):
        return WFSQueryService(mock_wfs_client)

    @pytest.mark.asyncio
    async def test_a_link_is_fetched_verbatim(self, wfs200_service):
        page = {"type": "FeatureCollection", "features": [{"id": "1"}]}
        wfs200_service._client.fetch_url_json = AsyncMock(return_value=page)

        assert await wfs200_service._fetch_next_page_json("http://t/wfs?i=10") == page
        wfs200_service._client.fetch_url_json.assert_awaited_once_with(
            "http://t/wfs?i=10", max_bytes=None
        )

    @pytest.mark.asyncio
    async def test_no_link_ends_the_loop(self, wfs200_service):
        wfs200_service._client.fetch_url_json = AsyncMock()

        assert await wfs200_service._fetch_next_page_json(None) is None
        wfs200_service._client.fetch_url_json.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_dead_link_ends_the_loop_instead_of_raising(self, wfs200_service):
        wfs200_service._client.fetch_url_json = AsyncMock(
            side_effect=RuntimeError("502 Bad Gateway")
        )

        assert await wfs200_service._fetch_next_page_json("http://t/wfs?i=10") is None
