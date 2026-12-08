"""Tests for the shared size-capped paging helpers in ``fangorn.roots.core.paging``."""

import httpx
import pytest

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.core.paging import (
    SINGLE_FEATURE_BYTE_FACTOR,
    PagingStats,
    ResponseTooLargeError,
    count_vertices,
    fetch_page_capped,
    next_page_size,
    read_capped,
)


@pytest.fixture
def sized_client():
    """An httpx client whose response body is ``?size=`` bytes long."""

    def handler(request: httpx.Request) -> httpx.Response:
        size = int(request.url.params["size"])
        if request.url.params.get("chunked"):
            return httpx.Response(200, content=_chunks(size))
        return httpx.Response(200, content=b"x" * size)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    yield client


def _chunks(size: int):
    async def gen():
        for _ in range(size // 100):
            yield b"x" * 100

    return gen()


class TestReadCapped:
    @pytest.mark.asyncio
    async def test_body_under_cap_is_returned(self, sized_client):
        request = sized_client.build_request("GET", "http://t/", params={"size": 100})

        response = await read_capped(sized_client, request, 1_000)

        assert response.content == b"x" * 100
        assert response.request is request

    @pytest.mark.asyncio
    async def test_declared_length_over_cap_is_refused(self, sized_client):
        request = sized_client.build_request("GET", "http://t/", params={"size": 5000})

        with pytest.raises(ResponseTooLargeError) as raised:
            await read_capped(sized_client, request, 1_000)

        assert raised.value.size == 5000
        assert raised.value.max_bytes == 1_000

    @pytest.mark.asyncio
    async def test_streamed_body_is_abandoned_past_cap(self, sized_client):
        # No Content-Length: the cap trips while counting chunks.
        request = sized_client.build_request(
            "GET", "http://t/", params={"size": 5000, "chunked": 1}
        )

        with pytest.raises(ResponseTooLargeError) as raised:
            await read_capped(sized_client, request, 1_000)

        assert 1_000 < raised.value.size <= 1_100

    def test_error_carries_upstream_too_large_code(self):
        error = ResponseTooLargeError("http://t/", 2, 1)

        assert error.error_code == ErrorCode.UPSTREAM_TOO_LARGE
        assert "narrow the query" in str(error)


class FakeFetch:
    """Fails with ResponseTooLargeError when ``size * bytes_per_feature > cap``."""

    def __init__(self, bytes_per_feature: int) -> None:
        self.bytes_per_feature = bytes_per_feature
        self.calls: list[tuple[int, int | None]] = []

    async def __call__(self, size: int, max_bytes: int | None) -> str:
        self.calls.append((size, max_bytes))
        body = size * self.bytes_per_feature
        if max_bytes is not None and body > max_bytes:
            raise ResponseTooLargeError("http://t/", body, max_bytes)
        return f"page of {size}"


class TestFetchPageCapped:
    @pytest.mark.asyncio
    async def test_page_under_cap_is_fetched_once(self):
        fetch = FakeFetch(bytes_per_feature=10)
        stats = PagingStats()

        page, size = await fetch_page_capped(
            fetch, size=10, max_bytes=1_000, stats=stats, source="layer"
        )

        assert (page, size) == ("page of 10", 10)
        assert fetch.calls == [(10, 1_000)]
        assert stats.page_refetches == 0

    @pytest.mark.asyncio
    async def test_oversized_page_is_halved_until_it_fits(self):
        fetch = FakeFetch(bytes_per_feature=300)
        stats = PagingStats()

        _, size = await fetch_page_capped(
            fetch, size=10, max_bytes=1_000, stats=stats, source="layer"
        )

        assert size == 2
        assert [s for s, _ in fetch.calls] == [10, 5, 2]
        assert stats.page_refetches == 2

    @pytest.mark.asyncio
    async def test_single_feature_gets_the_relaxed_cap_once(self):
        fetch = FakeFetch(bytes_per_feature=3_000)
        stats = PagingStats()

        _, size = await fetch_page_capped(
            fetch, size=1, max_bytes=1_000, stats=stats, source="layer"
        )

        assert size == 1
        assert fetch.calls == [(1, 1_000), (1, 1_000 * SINGLE_FEATURE_BYTE_FACTOR)]

    @pytest.mark.asyncio
    async def test_feature_past_the_relaxed_cap_is_refused(self):
        fetch = FakeFetch(bytes_per_feature=1_000 * SINGLE_FEATURE_BYTE_FACTOR + 1)

        with pytest.raises(ResponseTooLargeError) as raised:
            await fetch_page_capped(
                fetch, size=4, max_bytes=1_000, stats=PagingStats(), source="layer"
            )

        assert raised.value.error_code == ErrorCode.UPSTREAM_TOO_LARGE
        assert [s for s, _ in fetch.calls] == [4, 2, 1, 1]

    @pytest.mark.asyncio
    async def test_no_cap_fetches_uncapped(self):
        fetch = FakeFetch(bytes_per_feature=10**9)

        _, size = await fetch_page_capped(
            fetch, size=100, max_bytes=None, stats=PagingStats(), source="layer"
        )

        assert size == 100
        assert fetch.calls == [(100, None)]


class TestNextPageSize:
    @pytest.mark.parametrize(
        ("page_features", "page_vertices", "target", "expected"),
        [
            (10, 10, 100_000, 20),  # light page: at most doubles
            (80, 80, 100_000, 100),  # ...and never past page_size
            (10, 100_000, 50_000, 5),  # dense page: shrinks to the target
            (10, 10**9, 1, 1),  # never below one
            (10, 0, 100_000, 20),  # no geometry: grow like a light page
            (10, 100_000, None, 100),  # no target: fixed page size
            (0, 0, 100_000, 100),  # empty page: fixed page size
        ],
    )
    def test_sizes(self, page_features, page_vertices, target, expected):
        assert next_page_size(100, page_features, page_vertices, target) == expected


class TestCountVertices:
    @pytest.mark.parametrize(
        ("geometry", "expected"),
        [
            ({"type": "Point", "coordinates": [1.0, 2.0]}, 1),
            ({"type": "LineString", "coordinates": [[0, 0], [1, 1], [2, 2]]}, 3),
            (
                {
                    "type": "MultiPolygon",
                    "coordinates": [[[[0, 0], [1, 0], [0, 1], [0, 0]]], [[[5, 5]]]],
                },
                5,
            ),
            (
                {
                    "type": "GeometryCollection",
                    "geometries": [
                        {"type": "Point", "coordinates": [0, 0]},
                        {"type": "LineString", "coordinates": [[0, 0], [1, 1]]},
                    ],
                },
                3,
            ),
            (None, 0),
        ],
        ids=["point", "line", "multipolygon", "collection", "null"],
    )
    def test_counts_positions(self, geometry, expected):
        assert count_vertices([{"type": "Feature", "geometry": geometry}]) == expected
