"""Tests for the STAC API client."""

import socket
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from fangorn.roots.geospatial.stac.clients.stac import AssetUrlNotAllowed, StacClient


@pytest.fixture
def stac_client():
    return StacClient(catalog_url="https://stac.example.com/v1", timeout=10.0)


@pytest.fixture
def allow_asset_hosts():
    """Treat every asset host as public.

    ``stream_asset`` resolves the host via DNS before connecting, so without
    this a unit test would depend on the runner's resolver — the test hosts here
    (``s3``, ``stac.example.com``) resolve on some networks and not others, and
    an unresolvable host is deliberately blocked. Patch the check so these tests
    exercise streaming, not name resolution; the guard itself is tested
    separately in ``TestStacClientAssetUrlGuard``.
    """
    with patch(
        "fangorn.roots.geospatial.stac.clients.stac._is_blocked_address",
        return_value=False,
    ):
        yield


def _resolves_to(*addresses: str):
    """Build a getaddrinfo stub returning the given addresses."""

    def _fake(host, *args, **kwargs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (addr, 0)) for addr in addresses
        ]

    return _fake


@pytest.fixture
def mock_response():
    def _make(json_data, status_code=200):
        resp = httpx.Response(
            status_code=status_code,
            json=json_data,
            request=httpx.Request("GET", "https://stac.example.com/v1"),
        )
        return resp

    return _make


class TestStacClientSearch:
    @pytest.mark.asyncio
    async def test_search_with_bbox(self, stac_client, mock_response):
        expected = {
            "type": "FeatureCollection",
            "features": [
                {
                    "id": "scene-1",
                    "type": "Feature",
                    "collection": "sentinel-2-l2a",
                    "geometry": {"type": "Point", "coordinates": [44.0, 12.5]},
                    "properties": {"datetime": "2024-06-01T10:00:00Z"},
                    "assets": {},
                }
            ],
        }
        with patch.object(
            stac_client._client,
            "post",
            new_callable=AsyncMock,
            return_value=mock_response(expected),
        ):
            result = await stac_client.search(bbox=[43.0, 12.0, 45.0, 13.0])

        assert result["features"][0]["id"] == "scene-1"
        assert result["features"][0]["collection"] == "sentinel-2-l2a"

    @pytest.mark.asyncio
    async def test_search_with_all_params(self, stac_client, mock_response):
        expected = {"type": "FeatureCollection", "features": []}
        with patch.object(
            stac_client._client,
            "post",
            new_callable=AsyncMock,
            return_value=mock_response(expected),
        ) as mock_post:
            await stac_client.search(
                bbox=[1.0, 2.0, 3.0, 4.0],
                datetime_range="2024-01-01/2024-01-31",
                collections=["sentinel-2-l2a"],
                limit=10,
            )

        call_kwargs = mock_post.call_args
        body = call_kwargs.kwargs["json"]
        assert body["bbox"] == [1.0, 2.0, 3.0, 4.0]
        assert body["datetime"] == "2024-01-01/2024-01-31"
        assert body["collections"] == ["sentinel-2-l2a"]
        assert body["limit"] == 10

    @pytest.mark.asyncio
    async def test_search_limit_capped_at_100(self, stac_client, mock_response):
        expected = {"type": "FeatureCollection", "features": []}
        with patch.object(
            stac_client._client,
            "post",
            new_callable=AsyncMock,
            return_value=mock_response(expected),
        ) as mock_post:
            await stac_client.search(limit=500)

        body = mock_post.call_args.kwargs["json"]
        assert body["limit"] == 100


class TestStacClientCollections:
    @pytest.mark.asyncio
    async def test_list_collections(self, stac_client, mock_response):
        expected = {
            "collections": [
                {"id": "sentinel-2-l2a", "title": "Sentinel-2 L2A"},
                {"id": "landsat-8", "title": "Landsat 8"},
            ],
            "links": [],
        }
        with patch.object(
            stac_client._client,
            "get",
            new_callable=AsyncMock,
            return_value=mock_response(expected),
        ):
            result = await stac_client.list_collections(limit=10)

        assert len(result) == 2
        assert result[0]["id"] == "sentinel-2-l2a"

    @pytest.mark.asyncio
    async def test_get_collection(self, stac_client, mock_response):
        expected = {
            "id": "sentinel-2-l2a",
            "title": "Sentinel-2 Level 2A",
            "description": "Global optical imagery",
            "extent": {
                "spatial": {"bbox": [[-180, -90, 180, 90]]},
                "temporal": {"interval": [["2015-06-27T00:00:00Z", None]]},
            },
        }
        with patch.object(
            stac_client._client,
            "get",
            new_callable=AsyncMock,
            return_value=mock_response(expected),
        ):
            result = await stac_client.get_collection("sentinel-2-l2a")

        assert result["id"] == "sentinel-2-l2a"
        assert result["title"] == "Sentinel-2 Level 2A"


class TestStacClientItems:
    @pytest.mark.asyncio
    async def test_list_items(self, stac_client, mock_response):
        expected = {
            "type": "FeatureCollection",
            "features": [
                {
                    "id": "S2A_T38QMD_20240601",
                    "type": "Feature",
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [[44, 12], [45, 12], [45, 13], [44, 13], [44, 12]]
                        ],
                    },
                    "properties": {
                        "datetime": "2024-06-01T07:23:00Z",
                        "eo:cloud_cover": 5.2,
                    },
                    "assets": {"B04": {}, "B03": {}, "B02": {}},
                }
            ],
        }
        with patch.object(
            stac_client._client,
            "get",
            new_callable=AsyncMock,
            return_value=mock_response(expected),
        ):
            result = await stac_client.list_items("sentinel-2-l2a", limit=10)

        assert len(result) == 1
        assert result[0]["id"] == "S2A_T38QMD_20240601"

    @pytest.mark.asyncio
    async def test_list_items_with_filters(self, stac_client, mock_response):
        expected = {"type": "FeatureCollection", "features": []}
        with patch.object(
            stac_client._client,
            "get",
            new_callable=AsyncMock,
            return_value=mock_response(expected),
        ) as mock_get:
            await stac_client.list_items(
                "sentinel-2-l2a",
                bbox=[43.0, 12.0, 45.0, 13.0],
                datetime_range="2024-06-01/2024-06-07",
                limit=5,
            )

        call_kwargs = mock_get.call_args
        params = call_kwargs.kwargs.get(
            "params", call_kwargs.args[1] if len(call_kwargs.args) > 1 else {}
        )
        assert "bbox" in params
        assert "datetime" in params

    @pytest.mark.asyncio
    async def test_get_item(self, stac_client, mock_response):
        expected = {
            "id": "S2A_T38QMD_20240601",
            "type": "Feature",
            "collection": "sentinel-2-l2a",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[44, 12], [45, 12], [45, 13], [44, 13], [44, 12]]],
            },
            "properties": {"datetime": "2024-06-01T07:23:00Z"},
            "assets": {"B04": {"href": "s3://bucket/B04.tif", "type": "image/tiff"}},
        }
        with patch.object(
            stac_client._client,
            "get",
            new_callable=AsyncMock,
            return_value=mock_response(expected),
        ):
            result = await stac_client.get_item("sentinel-2-l2a", "S2A_T38QMD_20240601")

        assert result["id"] == "S2A_T38QMD_20240601"
        assert "B04" in result["assets"]


class TestStacClientPagination:
    @pytest.mark.asyncio
    async def test_list_collections_follows_next_link(self, stac_client, mock_response):
        page1 = {
            "collections": [{"id": "sentinel-2-l2a"}],
            "links": [
                {
                    "rel": "next",
                    "href": "https://stac.example.com/v1/collections?cursor=abc",
                }
            ],
        }
        page2 = {
            "collections": [{"id": "landsat-c2-l2"}],
            "links": [],
        }
        with patch.object(
            stac_client._client,
            "get",
            new_callable=AsyncMock,
            side_effect=[mock_response(page1), mock_response(page2)],
        ):
            result = await stac_client.list_collections(limit=10)

        assert len(result) == 2
        assert result[0]["id"] == "sentinel-2-l2a"
        assert result[1]["id"] == "landsat-c2-l2"

    @pytest.mark.asyncio
    async def test_list_collections_respects_limit(self, stac_client, mock_response):
        page1 = {
            "collections": [{"id": f"coll-{i}"} for i in range(3)],
            "links": [{"rel": "next", "href": "/collections?cursor=xyz"}],
        }
        with patch.object(
            stac_client._client,
            "get",
            new_callable=AsyncMock,
            return_value=mock_response(page1),
        ):
            result = await stac_client.list_collections(limit=2)

        assert len(result) == 2

    @pytest.mark.asyncio
    async def test_list_collections_handles_relative_next(
        self, stac_client, mock_response
    ):
        page1 = {
            "collections": [{"id": "coll-a"}],
            "links": [{"rel": "next", "href": "/collections?offset=1"}],
        }
        page2 = {
            "collections": [{"id": "coll-b"}],
            "links": [],
        }
        with patch.object(
            stac_client._client,
            "get",
            new_callable=AsyncMock,
            side_effect=[mock_response(page1), mock_response(page2)],
        ):
            result = await stac_client.list_collections(limit=10)

        assert len(result) == 2
        assert result[1]["id"] == "coll-b"


class TestStacClientSearchPagination:
    """Tests for search pagination via next links."""

    @pytest.mark.asyncio
    async def test_search_paginates_with_body_link(self, stac_client, mock_response):
        """Search follows next link when it provides a merge body."""
        page1 = {
            "type": "FeatureCollection",
            "features": [{"id": f"item-{i}"} for i in range(3)],
            "links": [
                {
                    "rel": "next",
                    "method": "POST",
                    "body": {"token": "page2-token"},
                }
            ],
        }
        page2 = {
            "type": "FeatureCollection",
            "features": [{"id": f"item-{i}"} for i in range(3, 5)],
            "links": [],
        }
        with patch.object(
            stac_client._client,
            "post",
            new_callable=AsyncMock,
            side_effect=[mock_response(page1), mock_response(page2)],
        ):
            result = await stac_client.search(collections=["test"], limit=10)

        assert len(result["features"]) == 5
        assert result["features"][0]["id"] == "item-0"
        assert result["features"][4]["id"] == "item-4"

    @pytest.mark.asyncio
    async def test_search_paginates_with_token_url(self, stac_client, mock_response):
        """Search follows next link when token is encoded in href."""
        page1 = {
            "type": "FeatureCollection",
            "features": [{"id": "item-0"}],
            "links": [
                {
                    "rel": "next",
                    "href": "https://stac.example.com/v1/search?token=abc123",
                }
            ],
        }
        page2 = {
            "type": "FeatureCollection",
            "features": [{"id": "item-1"}],
            "links": [],
        }
        with patch.object(
            stac_client._client,
            "post",
            new_callable=AsyncMock,
            side_effect=[mock_response(page1), mock_response(page2)],
        ) as mock_post:
            result = await stac_client.search(collections=["test"], limit=10)

        assert len(result["features"]) == 2
        # Second call should include the token
        second_body = mock_post.call_args_list[1].kwargs["json"]
        assert second_body["token"] == "abc123"

    @pytest.mark.asyncio
    async def test_search_respects_limit_across_pages(self, stac_client, mock_response):
        """Search stops paginating once limit is reached."""
        page1 = {
            "type": "FeatureCollection",
            "features": [{"id": f"item-{i}"} for i in range(3)],
            "links": [
                {
                    "rel": "next",
                    "method": "POST",
                    "body": {"token": "more"},
                }
            ],
        }
        with patch.object(
            stac_client._client,
            "post",
            new_callable=AsyncMock,
            return_value=mock_response(page1),
        ) as mock_post:
            result = await stac_client.search(limit=2)

        # Should only make one request since first page exceeds limit
        assert mock_post.call_count == 1
        # Result is trimmed to limit
        assert len(result["features"]) == 2

    @pytest.mark.asyncio
    async def test_search_stops_on_empty_page(self, stac_client, mock_response):
        """Search stops when a page returns no features."""
        page1 = {
            "type": "FeatureCollection",
            "features": [{"id": "item-0"}],
            "links": [
                {
                    "rel": "next",
                    "method": "POST",
                    "body": {"token": "more"},
                }
            ],
        }
        page2 = {
            "type": "FeatureCollection",
            "features": [],
            "links": [],
        }
        with patch.object(
            stac_client._client,
            "post",
            new_callable=AsyncMock,
            side_effect=[mock_response(page1), mock_response(page2)],
        ):
            result = await stac_client.search(limit=100)

        assert len(result["features"]) == 1

    @pytest.mark.asyncio
    async def test_search_preserves_number_matched(self, stac_client, mock_response):
        """Search returns numberMatched from first response."""
        page1 = {
            "type": "FeatureCollection",
            "features": [{"id": "item-0"}],
            "numberMatched": 500,
            "links": [],
        }
        with patch.object(
            stac_client._client,
            "post",
            new_callable=AsyncMock,
            return_value=mock_response(page1),
        ):
            result = await stac_client.search(limit=10)

        assert result["numberMatched"] == 500

    @pytest.mark.asyncio
    async def test_search_no_pagination_when_no_next(self, stac_client, mock_response):
        """Search makes only one request when there is no next link."""
        page1 = {
            "type": "FeatureCollection",
            "features": [{"id": "item-0"}],
            "links": [{"rel": "self", "href": "/search"}],
        }
        with patch.object(
            stac_client._client,
            "post",
            new_callable=AsyncMock,
            return_value=mock_response(page1),
        ) as mock_post:
            result = await stac_client.search(limit=100)

        assert mock_post.call_count == 1
        assert len(result["features"]) == 1


class TestStacClientStreamAsset:
    @pytest.mark.asyncio
    async def test_stream_asset_yields_bytes_type_and_length(
        self, stac_client, allow_asset_hosts
    ):
        payload = b"COG-bytes-payload"

        def _handler(request: httpx.Request) -> httpx.Response:
            assert request.headers["accept"] == "*/*"
            return httpx.Response(
                200,
                content=payload,
                headers={
                    "content-type": "image/tiff",
                    "content-length": str(len(payload)),
                },
            )

        transport = httpx.MockTransport(_handler)
        real_client = httpx.AsyncClient

        def _client_with_transport(*args, **kwargs):
            kwargs["transport"] = transport
            return real_client(*args, **kwargs)

        with patch(
            "fangorn.roots.geospatial.stac.clients.stac.httpx.AsyncClient",
            side_effect=_client_with_transport,
        ):
            async with stac_client.stream_asset("https://s3/scene/visual.tif") as (
                chunks,
                content_type,
                content_length,
            ):
                collected = b"".join([c async for c in chunks])

        assert collected == payload
        assert content_type == "image/tiff"
        assert content_length == len(payload)

    @pytest.mark.asyncio
    async def test_stream_asset_raises_on_error_status(
        self, stac_client, allow_asset_hosts
    ):
        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404)

        transport = httpx.MockTransport(_handler)
        real_client = httpx.AsyncClient

        def _client_with_transport(*args, **kwargs):
            kwargs["transport"] = transport
            return real_client(*args, **kwargs)

        with (
            patch(
                "fangorn.roots.geospatial.stac.clients.stac.httpx.AsyncClient",
                side_effect=_client_with_transport,
            ),
            pytest.raises(httpx.HTTPStatusError),
        ):
            async with stac_client.stream_asset("https://s3/missing.tif"):
                pass

    @pytest.mark.asyncio
    async def test_stream_asset_absent_content_length_is_none(
        self, stac_client, allow_asset_hosts
    ):
        async def _body():
            # A streaming body has no known length, so httpx sends no
            # content-length header (chunked transfer).
            yield b"x"

        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, content=_body(), headers={"content-type": "image/png"}
            )

        transport = httpx.MockTransport(_handler)
        real_client = httpx.AsyncClient

        def _client_with_transport(*args, **kwargs):
            kwargs["transport"] = transport
            return real_client(*args, **kwargs)

        with patch(
            "fangorn.roots.geospatial.stac.clients.stac.httpx.AsyncClient",
            side_effect=_client_with_transport,
        ):
            async with stac_client.stream_asset("https://s3/x.png") as (
                _chunks,
                _content_type,
                content_length,
            ):
                pass
        assert content_length is None


class TestStacClientCert:
    def test_client_forwards_cert_to_httpx(self):
        with patch(
            "fangorn.roots.geospatial.stac.clients.stac.httpx.AsyncClient"
        ) as mock_client:
            StacClient(
                catalog_url="https://stac.example.com",
                cert=("/certs/client.crt", "/certs/client.key"),
            )
            assert mock_client.call_args.kwargs["cert"] == (
                "/certs/client.crt",
                "/certs/client.key",
            )

    def test_client_passes_none_cert_by_default(self):
        with patch(
            "fangorn.roots.geospatial.stac.clients.stac.httpx.AsyncClient"
        ) as mock_client:
            StacClient(catalog_url="https://stac.example.com")
            assert mock_client.call_args.kwargs["cert"] is None


class TestStacClientAssetUrlGuard:
    """Asset hrefs are catalog-controlled, so they are validated before fetch.

    Covers the SSRF surface: scheme, host resolution, per-redirect-hop
    revalidation, and host-scoping of the mTLS client cert.
    """

    @pytest.mark.parametrize(
        "href",
        [
            "file:///etc/passwd",
            "ftp://catalog.example.com/asset.tif",
            "gopher://catalog.example.com/asset.tif",
        ],
    )
    @pytest.mark.asyncio
    async def test_non_http_scheme_rejected(self, stac_client, href):
        """Only http/https are fetchable — file:// would read the pod's disk."""
        with pytest.raises(AssetUrlNotAllowed, match="scheme"):
            async with stac_client.stream_asset(href):
                pass

    @pytest.mark.parametrize(
        ("address", "label"),
        [
            ("169.254.169.254", "EC2 IMDS"),
            ("127.0.0.1", "loopback"),
            ("10.0.0.5", "RFC1918"),
            ("192.168.1.1", "RFC1918"),
            ("172.16.0.1", "RFC1918"),
        ],
    )
    @pytest.mark.asyncio
    async def test_private_address_rejected(self, stac_client, address, label):
        """A host resolving into internal space is refused, whatever its name."""
        with (
            patch("socket.getaddrinfo", _resolves_to(address)),
            pytest.raises(AssetUrlNotAllowed, match="non-public"),
        ):
            async with stac_client.stream_asset("https://evil.example.com/a.tif"):
                pass

    @pytest.mark.asyncio
    async def test_unresolvable_host_rejected(self, stac_client):
        """Fails closed: a name we cannot resolve cannot be shown to be safe."""

        def _boom(*args, **kwargs):
            raise socket.gaierror("nope")

        with (
            patch("socket.getaddrinfo", _boom),
            pytest.raises(AssetUrlNotAllowed, match="non-public or unresolvable"),
        ):
            async with stac_client.stream_asset("https://nx.example.com/a.tif"):
                pass

    @pytest.mark.asyncio
    async def test_multi_record_host_rejected_if_any_is_private(self, stac_client):
        """Every resolved address must be public, not merely the first.

        A name with both a public and an internal record would slip past a
        check that only inspected one answer.
        """
        with (
            patch("socket.getaddrinfo", _resolves_to("93.184.216.34", "10.0.0.5")),
            pytest.raises(AssetUrlNotAllowed, match="non-public"),
        ):
            async with stac_client.stream_asset("https://split.example.com/a.tif"):
                pass

    @pytest.mark.asyncio
    async def test_redirect_to_private_address_rejected(self, stac_client):
        """A redirect hop is revalidated — Location is no more trusted."""

        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                302, headers={"location": "http://169.254.169.254/latest/meta-data/"}
            )

        def _block_internal(host: str) -> bool:
            return host == "169.254.169.254"

        transport = httpx.MockTransport(_handler)
        real_client = httpx.AsyncClient

        def _client_with_transport(*args, **kwargs):
            kwargs["transport"] = transport
            return real_client(*args, **kwargs)

        with (
            patch(
                "fangorn.roots.geospatial.stac.clients.stac.httpx.AsyncClient",
                side_effect=_client_with_transport,
            ),
            patch(
                "fangorn.roots.geospatial.stac.clients.stac._is_blocked_address",
                side_effect=_block_internal,
            ),
            pytest.raises(AssetUrlNotAllowed, match="non-public"),
        ):
            async with stac_client.stream_asset("https://cdn.example.com/a.tif"):
                pass

    @pytest.mark.asyncio
    async def test_redirect_to_public_host_is_followed(
        self, stac_client, allow_asset_hosts
    ):
        """A legitimate redirect (the common S3 case) still works."""
        payload = b"redirected-bytes"

        def _handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "cdn.example.com":
                return httpx.Response(
                    302, headers={"location": "https://bucket.example.com/a.tif"}
                )
            return httpx.Response(
                200, content=payload, headers={"content-type": "image/tiff"}
            )

        transport = httpx.MockTransport(_handler)
        real_client = httpx.AsyncClient

        def _client_with_transport(*args, **kwargs):
            kwargs["transport"] = transport
            return real_client(*args, **kwargs)

        with patch(
            "fangorn.roots.geospatial.stac.clients.stac.httpx.AsyncClient",
            side_effect=_client_with_transport,
        ):
            async with stac_client.stream_asset("https://cdn.example.com/a.tif") as (
                chunks,
                content_type,
                _length,
            ):
                collected = b"".join([c async for c in chunks])

        assert collected == payload
        assert content_type == "image/tiff"

    @pytest.mark.asyncio
    async def test_redirect_loop_is_bounded(self, stac_client, allow_asset_hosts):
        """An endless redirect chain terminates rather than spinning."""

        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                302, headers={"location": "https://loop.example.com/next"}
            )

        transport = httpx.MockTransport(_handler)
        real_client = httpx.AsyncClient

        def _client_with_transport(*args, **kwargs):
            kwargs["transport"] = transport
            return real_client(*args, **kwargs)

        with (
            patch(
                "fangorn.roots.geospatial.stac.clients.stac.httpx.AsyncClient",
                side_effect=_client_with_transport,
            ),
            pytest.raises(AssetUrlNotAllowed, match="redirects"),
        ):
            async with stac_client.stream_asset("https://loop.example.com/a.tif"):
                pass

    @pytest.mark.parametrize("href", ["./asset.tif", "/collections/x/asset.tif"])
    @pytest.mark.asyncio
    async def test_relative_href_is_rejected(
        self, stac_client, allow_asset_hosts, href
    ):
        """Relative hrefs are unsupported and rejected with a clear error.

        The docstring used to claim catalog-relative hrefs worked; they never
        did (there is no ``base_url``, deliberately, because asset hrefs point
        at arbitrary hosts). Previously httpx raised a bare
        ``UnsupportedProtocol``; the scheme guard now catches it first and says
        why. Both are handled by the download tool, so neither escapes as an
        unhandled traceback.
        """
        with pytest.raises(AssetUrlNotAllowed, match="scheme"):
            async with stac_client.stream_asset(href):
                pass


class TestStacClientCertScoping:
    """The mTLS cert is for the catalog and must not go anywhere else."""

    # httpx loads the cert chain when a client is constructed, so patch it out
    # (same approach as TestStacClientCert) — no real key material needed.
    _CERT = ("/certs/client.crt", "/certs/client.key")

    def test_cert_attached_for_catalog_host(self):
        with patch("fangorn.roots.geospatial.stac.clients.stac.httpx.AsyncClient"):
            client = StacClient(
                catalog_url="https://stac.example.com/v1", cert=self._CERT
            )
        assert client._cert_for(httpx.URL("https://stac.example.com/a.tif")) == (
            self._CERT
        )

    def test_cert_withheld_from_other_hosts(self):
        """Prevents presenting the client cert to an arbitrary asset host."""
        with patch("fangorn.roots.geospatial.stac.clients.stac.httpx.AsyncClient"):
            client = StacClient(
                catalog_url="https://stac.example.com/v1", cert=self._CERT
            )
        assert client._cert_for(httpx.URL("https://s3.amazonaws.com/a.tif")) is None
        assert client._cert_for(httpx.URL("https://evil.example.com/a.tif")) is None

    def test_no_cert_configured_stays_none(self):
        with patch("fangorn.roots.geospatial.stac.clients.stac.httpx.AsyncClient"):
            client = StacClient(catalog_url="https://stac.example.com/v1")
        assert client._cert_for(httpx.URL("https://stac.example.com/a.tif")) is None
