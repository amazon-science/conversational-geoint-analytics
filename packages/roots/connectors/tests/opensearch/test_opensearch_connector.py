"""Unit tests for the generic OpenSearch connector.

Tests query construction, response parsing, schema mapping, and auth providers
using mocked HTTP responses — no external API calls required.
"""

import pytest

from fangorn.roots.connectors.opensearch.clients.opensearch_client import (
    OpenSearchClient,
)
from fangorn.roots.connectors.opensearch.models.record import (
    extract_nested_field,
    hits_to_geodataframe,
    parse_geometry,
)

# =============================================================================
# Schema Mapping Tests
# =============================================================================


class TestExtractNestedField:
    def test_top_level_field(self):
        doc = {"productType": "SICD-U", "id": "123"}
        assert extract_nested_field(doc, "productType") == "SICD-U"

    def test_nested_field(self):
        doc = {"data": {"footprint": {"type": "Polygon", "coordinates": []}}}
        result = extract_nested_field(doc, "data.footprint")
        assert result == {"type": "Polygon", "coordinates": []}

    def test_deeply_nested(self):
        doc = {"data": {"scp": {"LLH": {"position": {"lon": -106.5, "lat": 35.0}}}}}
        assert extract_nested_field(doc, "data.scp.LLH.position.lon") == -106.5

    def test_missing_field_returns_none(self):
        doc = {"data": {"other": "value"}}
        assert extract_nested_field(doc, "data.footprint") is None

    def test_empty_path(self):
        doc = {"key": "value"}
        assert extract_nested_field(doc, "") is None

    def test_non_dict_intermediate(self):
        doc = {"data": "not_a_dict"}
        assert extract_nested_field(doc, "data.footprint") is None


# =============================================================================
# Geometry Parsing Tests
# =============================================================================


class TestParseGeometry:
    def test_geojson_polygon(self):
        geo = {
            "type": "Polygon",
            "coordinates": [
                [
                    [-106.59, 35.05],
                    [-106.59, 35.06],
                    [-106.58, 35.06],
                    [-106.58, 35.05],
                    [-106.59, 35.05],
                ]
            ],
        }
        geom = parse_geometry(geo)
        assert geom is not None
        assert geom.geom_type == "Polygon"

    def test_geojson_point(self):
        geo = {"type": "Point", "coordinates": [-106.59, 35.05]}
        geom = parse_geometry(geo)
        assert geom is not None
        assert geom.geom_type == "Point"

    def test_bbox_array(self):
        geo = [-107.0, 34.0, -106.0, 36.0]
        geom = parse_geometry(geo)
        assert geom is not None
        assert geom.geom_type == "Polygon"
        # bbox should create a box polygon
        assert geom.bounds == (-107.0, 34.0, -106.0, 36.0)

    def test_point_array(self):
        geo = [-106.59, 35.05]
        geom = parse_geometry(geo)
        assert geom is not None
        assert geom.geom_type == "Point"

    def test_coordinate_string(self):
        # Space-separated "lat lon lat lon ..." format
        geo = ["35.05 -106.59 35.06 -106.59 35.06 -106.58 35.05 -106.58 35.05 -106.59"]
        geom = parse_geometry(geo)
        assert geom is not None
        assert geom.geom_type == "Polygon"

    def test_none_returns_none(self):
        assert parse_geometry(None) is None

    def test_invalid_returns_none(self):
        assert parse_geometry("not a geometry") is None
        assert parse_geometry({}) is None


# =============================================================================
# GeoDataFrame Construction Tests
# =============================================================================


class TestHitsToGeoDataFrame:
    def test_opensearch_hits_with_geometry(self):
        hits = [
            {
                "_id": "doc1",
                "_source": {
                    "productType": "SICD-U",
                    "creationDateTime": "2024-01-15T10:00:00Z",
                    "productId": "prod-001",
                    "data": {
                        "footprint": {
                            "type": "Polygon",
                            "coordinates": [
                                [
                                    [-106.59, 35.05],
                                    [-106.59, 35.06],
                                    [-106.58, 35.05],
                                    [-106.59, 35.05],
                                ]
                            ],
                        }
                    },
                },
            },
            {
                "_id": "doc2",
                "_source": {
                    "productType": "CPHD",
                    "creationDateTime": "2024-01-16T12:00:00Z",
                    "productId": "prod-002",
                    "data": {
                        "footprint": {
                            "type": "Point",
                            "coordinates": [-107.0, 34.5],
                        }
                    },
                },
            },
        ]

        gdf = hits_to_geodataframe(
            hits=hits,
            geo_field="data.footprint",
            time_field="creationDateTime",
            type_field="productType",
            id_field="productId",
        )

        assert len(gdf) == 2
        assert gdf.crs.to_epsg() == 4326
        assert "record_id" in gdf.columns
        assert "record_type" in gdf.columns
        assert "timestamp" in gdf.columns
        assert gdf.iloc[0]["record_type"] == "SICD-U"
        assert gdf.iloc[1]["record_type"] == "CPHD"
        assert gdf.iloc[0].geometry is not None
        assert gdf.iloc[1].geometry is not None

    def test_hits_without_geometry(self):
        hits = [
            {
                "_id": "doc1",
                "_source": {
                    "productType": "UNKNOWN",
                    "creationDateTime": "2024-01-15T10:00:00Z",
                    "productId": "prod-001",
                },
            },
        ]

        gdf = hits_to_geodataframe(
            hits=hits,
            geo_field="data.footprint",
            time_field="creationDateTime",
            type_field="productType",
            id_field="productId",
        )

        assert len(gdf) == 1
        assert gdf.iloc[0].geometry is None

    def test_empty_hits(self):
        gdf = hits_to_geodataframe(
            hits=[],
            geo_field="geometry",
            time_field="timestamp",
            type_field="type",
            id_field="id",
        )
        assert len(gdf) == 0


# =============================================================================
# Query Builder Tests
# =============================================================================


class TestQueryBuilder:
    @pytest.fixture
    def client(self):
        """Create a client with mock config for query building tests."""
        from unittest.mock import MagicMock

        config = MagicMock()
        config.endpoint_url = "https://example.com/api"
        config.search_path = "/_search"
        config.request_timeout = 30
        config.max_retries = 3
        config.max_results = 1000
        config.response_format = "opensearch"
        config.type_field = "productType"
        config.time_field = "creationDateTime"
        config.geo_field = "data.footprint"
        config.id_field = "productId"

        auth = MagicMock()
        return OpenSearchClient(config=config, auth_provider=auth)

    def test_match_all_when_no_filters(self, client):
        query = client.build_query()
        assert query == {"match_all": {}}

    def test_keyword_produces_query_string(self, client):
        query = client.build_query(keyword="RADAR AND sensorType:SAR")
        assert query == {"query_string": {"query": "RADAR AND sensorType:SAR"}}

    def test_type_filter(self, client):
        query = client.build_query(type_filter="SICD-U")
        assert query == {"bool": {"filter": [{"term": {"productType": "SICD-U"}}]}}

    def test_date_range(self, client):
        query = client.build_query(date_from="2024-01-01", date_to="2024-12-31")
        expected = {
            "bool": {
                "filter": [
                    {
                        "range": {
                            "creationDateTime": {
                                "gte": "2024-01-01",
                                "lte": "2024-12-31",
                            }
                        }
                    }
                ]
            }
        }
        assert query == expected

    def test_bbox_filter(self, client):
        query = client.build_query(bbox=[-107.0, 34.0, -106.0, 36.0])
        assert "bool" in query
        filters = query["bool"]["filter"]
        assert len(filters) == 1
        assert "geo_bounding_box" in filters[0]

    def test_combined_filters(self, client):
        query = client.build_query(
            type_filter="SICD-U",
            date_from="2024-01-01",
            bbox=[-107.0, 34.0, -106.0, 36.0],
        )
        filters = query["bool"]["filter"]
        assert len(filters) == 3  # term + range + geo_bounding_box

    def test_keyword_overrides_filters(self, client):
        # When keyword is provided, it takes precedence (Lucene mode)
        query = client.build_query(keyword="test", type_filter="SICD-U")
        assert "query_string" in query
        assert "bool" not in query


# =============================================================================
# Auth Provider Tests
# =============================================================================


class TestAuthProviders:
    @pytest.mark.asyncio
    async def test_no_auth(self):
        from fangorn.roots.connectors.opensearch.clients.auth.none_auth import NoAuth

        auth = NoAuth()
        headers = await auth.get_auth_headers()
        assert headers == {}

    @pytest.mark.asyncio
    async def test_api_key_auth(self):
        from fangorn.roots.connectors.opensearch.clients.auth.api_key import ApiKeyAuth

        auth = ApiKeyAuth(api_key="my-secret-key", header_name="X-Api-Key")
        headers = await auth.get_auth_headers()
        assert headers == {"X-Api-Key": "my-secret-key"}

    @pytest.mark.asyncio
    async def test_api_key_custom_header(self):
        from fangorn.roots.connectors.opensearch.clients.auth.api_key import ApiKeyAuth

        auth = ApiKeyAuth(api_key="token123", header_name="Authorization")
        headers = await auth.get_auth_headers()
        assert headers == {"Authorization": "token123"}

    @pytest.mark.asyncio
    async def test_basic_auth(self):
        import base64

        from fangorn.roots.connectors.opensearch.clients.auth.basic import BasicAuth

        auth = BasicAuth(username="user", password="pass")
        headers = await auth.get_auth_headers()
        expected = base64.b64encode(b"user:pass").decode()
        assert headers == {"authorization": f"Basic {expected}"}
