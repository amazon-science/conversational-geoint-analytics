"""Tests for memory-bounded WFS paging: adaptive page size and the byte cap.

A whole-world query on a polygon-heavy layer (NOAA hazards) used to page 100
features at a time regardless of size and OOM-kill the 512Mi pod. The pager now
sizes pages by vertex density and refuses any response body over a byte cap
while it streams, re-requesting smaller (``fangorn.roots.core.paging``).
"""

from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.core.paging import PagingStats, ResponseTooLargeError, count_vertices
from fangorn.roots.geospatial.ogc.clients.http import OGCHTTPClient
from fangorn.roots.geospatial.ogc.clients.wfs.v200 import WFS200Client
from fangorn.roots.geospatial.ogc.services.wfs.query import WFSQueryService

# Bytes the fake server charges per vertex — roughly real GeoJSON.
BYTES_PER_VERTEX = 20


@pytest.fixture
def wfs_client():
    client = WFS200Client(
        url="http://test.com/wfs", http_client=Mock(spec=OGCHTTPClient)
    )
    client._capabilities_cache = {
        "version": "2.0.0",
        "title": "Test WFS",
        "abstract": None,
        "operations": ["GetCapabilities", "GetFeature"],
        "layers": [],
        "supports_paging": True,
    }
    client.get_capabilities = AsyncMock()
    yield client


def _polygon(vertices: int, fid: int) -> dict:
    ring = [[float(i), 0.0] for i in range(vertices)]
    return {
        "type": "Feature",
        "id": f"f.{fid}",
        "geometry": {"type": "Polygon", "coordinates": [ring]},
        "properties": {},
    }


class FakeServer:
    """Serves ``features`` by startIndex/count and enforces ``max_bytes``."""

    def __init__(self, features: list[dict]) -> None:
        self.features = features
        self.requests: list[tuple[int, int, int | None]] = []

    async def fetch_json(self, params: dict, max_bytes: int | None = None) -> dict:
        start = int(params.get("startIndex", 0))
        count = int(params["count"])
        self.requests.append((start, count, max_bytes))
        page = self.features[start : start + count]
        size = count_vertices(page) * BYTES_PER_VERTEX
        if max_bytes is not None and size > max_bytes:
            raise ResponseTooLargeError("http://test.com/wfs", size, max_bytes)
        return {
            "type": "FeatureCollection",
            "features": page,
            "numberMatched": len(self.features),
        }

    @property
    def counts(self) -> list[int]:
        return [count for _, count, _ in self.requests]


def _service(wfs_client, server: FakeServer, **kwargs) -> WFSQueryService:
    wfs_client.fetch_json = server.fetch_json
    defaults = {"page_vertex_target": None, "max_page_bytes": None}
    return WFSQueryService(wfs_client, default_page_size=100, **{**defaults, **kwargs})


async def _drain(service: WFSQueryService, stats: PagingStats, **kwargs) -> list:
    features = []
    async for page in service.retrieve_pages(
        typename="ns:layer", max_features=1000, stats=stats, **kwargs
    ):
        features.extend(page)
    return features


class TestAdaptivePageSize:
    @pytest.mark.asyncio
    async def test_light_layer_slow_starts_then_reaches_page_size(self, wfs_client):
        server = FakeServer([_polygon(1, i) for i in range(400)])
        service = _service(wfs_client, server, page_vertex_target=100_000)

        features = await _drain(service, PagingStats())

        assert len(features) == 400
        # Each page after the first is requested one feature early (the anchor
        # it must start with), so it reads at most double minus that one.
        assert server.counts[:5] == [10, 20, 38, 74, 100]

    @pytest.mark.asyncio
    async def test_dense_features_shrink_pages_to_the_target(self, wfs_client):
        server = FakeServer([_polygon(10_000, i) for i in range(60)])
        service = _service(wfs_client, server, page_vertex_target=50_000)

        features = await _drain(service, PagingStats())

        assert len(features) == 60
        assert server.counts[0] == 10
        assert set(server.counts[1:]) == {5}

    @pytest.mark.asyncio
    async def test_disabled_keeps_fixed_page_size(self, wfs_client):
        server = FakeServer([_polygon(10_000, i) for i in range(250)])
        service = _service(wfs_client, server)

        await _drain(service, PagingStats())

        assert server.counts == [100, 100, 100]

    @pytest.mark.asyncio
    async def test_dense_layer_is_read_to_max_features(self, wfs_client):
        # No per-query budget: a dense layer is paged to the row cap, in small
        # pages, rather than cut off after a vertex total.
        server = FakeServer([_polygon(10_000, i) for i in range(300)])
        service = _service(wfs_client, server, page_vertex_target=100_000)
        stats = PagingStats()

        features = await _drain(service, stats)

        assert len(features) == 300
        assert stats.vertices == 3_000_000
        assert max(server.counts) == 10


class TestPageByteCap:
    @pytest.mark.asyncio
    async def test_oversized_page_is_refetched_smaller(self, wfs_client):
        # Slow start asks 10 x 1,000 vertices x 20 B = 200 KB; the cap is 50 KB.
        # The vertex target (2,000 = 40 KB) then keeps later pages under it,
        # as the production defaults do (100K vertices ~2 MB under a 4 MB cap).
        server = FakeServer([_polygon(1_000, i) for i in range(20)])
        service = _service(
            wfs_client, server, page_vertex_target=2_000, max_page_bytes=50_000
        )
        stats = PagingStats()

        features = await _drain(service, stats, page_size=10)

        assert [f["id"] for f in features] == [f"f.{i}" for i in range(20)]
        assert server.counts[:4] == [10, 5, 2, 2]
        assert stats.page_refetches == 2
        assert all(cap == 50_000 for _, _, cap in server.requests)

    @pytest.mark.asyncio
    async def test_single_feature_gets_a_relaxed_cap_once(self, wfs_client):
        # One feature at 3x the cap: refused at 1 feature, accepted at 8x.
        server = FakeServer([_polygon(7_500, 0)])
        service = _service(wfs_client, server, max_page_bytes=50_000)

        features = await _drain(service, PagingStats(), page_size=1)

        assert len(features) == 1
        assert [cap for _, _, cap in server.requests] == [50_000, 400_000]

    @pytest.mark.asyncio
    async def test_feature_past_the_relaxed_cap_is_upstream_too_large(self, wfs_client):
        server = FakeServer([_polygon(25_000, 0)])
        service = _service(wfs_client, server, max_page_bytes=50_000)

        with pytest.raises(ResponseTooLargeError, match="narrow the query") as e:
            await _drain(service, PagingStats(), page_size=1)

        assert e.value.error_code == ErrorCode.UPSTREAM_TOO_LARGE


class TestHTTPByteCap:
    @pytest.fixture
    def http_client(self):
        def handler(request: httpx.Request) -> httpx.Response:
            size = int(request.url.params["size"])
            return httpx.Response(200, content=b"x" * size)

        client = OGCHTTPClient()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        yield client

    @pytest.mark.asyncio
    async def test_body_under_cap_is_returned(self, http_client):
        response = await http_client.get(
            "http://t/wfs", params={"size": "100"}, max_bytes=1_000
        )

        assert response.content == b"x" * 100

    @pytest.mark.asyncio
    async def test_body_over_cap_raises_before_returning(self, http_client):
        with pytest.raises(ResponseTooLargeError) as raised:
            await http_client.get(
                "http://t/wfs", params={"size": "5000"}, max_bytes=1_000
            )

        assert raised.value.max_bytes == 1_000
        assert raised.value.size > 1_000

    @pytest.mark.asyncio
    async def test_no_cap_reads_whole_body(self, http_client):
        response = await http_client.get("http://t/wfs", params={"size": "5000"})

        assert len(response.content) == 5000
