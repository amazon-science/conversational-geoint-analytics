"""Tests for reading WFS features past a CDN cache.

NOAA's WFS sits behind Akamai, which caches each GET for about two minutes,
keyed on the query string, and ignores ``Cache-Control: no-store``. NOAA reloads
the layer every minute or two with new feature IDs, so a cursor's first page and
its resume could come from snapshots minutes apart and stop with
``source_changed``. With ``ROOTS_OGC_WFS_BYPASS_CDN_CACHE`` on (NOAA only), feature reads
carry a unique, ignored query parameter.
"""

import httpx
import pytest

from fangorn.roots.geospatial.ogc.clients.http import CACHE_BUST_PARAM, OGCHTTPClient
from fangorn.roots.geospatial.ogc.clients.wfs.v200 import WFS200Client
from fangorn.roots.geospatial.ogc.models.config import OGCMCPServerConfig

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def sent() -> list[httpx.Request]:
    return []


def _client(sent: list[httpx.Request], **kwargs: bool) -> OGCHTTPClient:
    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"type": "FeatureCollection", "features": []})

    client = OGCHTTPClient(**{"bypass_cdn_cache": True, **kwargs})
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client


@pytest.fixture
def http_client(sent: list[httpx.Request]):
    yield _client(sent)


@pytest.fixture
def wfs_client(http_client: OGCHTTPClient):
    client = WFS200Client(url="http://test.com/wfs", http_client=http_client)
    client._capabilities_cache = {"version": "2.0.0", "supports_paging": True}
    yield client


# ============================================================================
# Tests
# ============================================================================


class TestFreshGet:
    @pytest.mark.asyncio
    async def test_each_fresh_get_carries_a_different_value(self, http_client, sent):
        params = {"request": "GetFeature", "count": "5"}

        await http_client.get("http://t/wfs", params=params, fresh=True)
        await http_client.get("http://t/wfs", params=params, fresh=True)

        first, second = (r.url.params.get(CACHE_BUST_PARAM) for r in sent)
        assert first and second and first != second
        assert all(r.url.params["count"] == "5" for r in sent)

    @pytest.mark.asyncio
    async def test_callers_params_are_not_mutated(self, http_client):
        params = {"request": "GetFeature"}

        await http_client.get("http://t/wfs", params=params, fresh=True)

        assert params == {"request": "GetFeature"}

    @pytest.mark.asyncio
    async def test_fresh_get_without_params(self, http_client, sent):
        await http_client.get("http://t/wfs", fresh=True)

        assert CACHE_BUST_PARAM in sent[0].url.params

    @pytest.mark.asyncio
    async def test_fresh_next_link_keeps_its_own_query(self, http_client, sent):
        await http_client.get("http://t/wfs?startIndex=4&count=6", fresh=True)

        assert sent[0].url.params["startIndex"] == "4"
        assert sent[0].url.params["count"] == "6"
        assert CACHE_BUST_PARAM in sent[0].url.params

    @pytest.mark.asyncio
    async def test_plain_get_stays_cacheable(self, http_client, sent):
        await http_client.get("http://t/wfs", params={"request": "GetCapabilities"})

        assert CACHE_BUST_PARAM not in sent[0].url.params

    @pytest.mark.asyncio
    async def test_off_by_default(self, sent):
        client = OGCHTTPClient()
        client._client = _client(sent)._client

        await client.get("http://t/wfs", params={"count": "5"}, fresh=True)

        assert CACHE_BUST_PARAM not in sent[0].url.params

    @pytest.mark.asyncio
    async def test_bypass_off_sends_no_parameter(self, sent):
        client = _client(sent, bypass_cdn_cache=False)

        await client.get("http://t/wfs", params={"count": "5"}, fresh=True)

        assert CACHE_BUST_PARAM not in sent[0].url.params


class TestWfsFeatureReads:
    @pytest.mark.asyncio
    async def test_get_feature_page_bypasses_cache(self, wfs_client, sent):
        await wfs_client.fetch_json({
            "request": "GetFeature",
            "typeNames": "hazards",
            "count": "6",
            "startIndex": "4",
        })

        assert CACHE_BUST_PARAM in sent[0].url.params
        assert sent[0].url.params["startIndex"] == "4"

    @pytest.mark.asyncio
    async def test_next_link_page_bypasses_cache(self, wfs_client, sent):
        await wfs_client.fetch_url_json("http://test.com/wfs?startIndex=10")

        assert sent[0].url.params["startIndex"] == "10"
        assert CACHE_BUST_PARAM in sent[0].url.params

    @pytest.mark.asyncio
    async def test_hits_count_bypasses_cache(self, wfs_client, sent):
        await wfs_client._probe_hits({"typeNames": "hazards"})

        assert sent[0].url.params["resulttype"] == "hits"
        assert CACHE_BUST_PARAM in sent[0].url.params

    @pytest.mark.asyncio
    async def test_filtered_post_is_unchanged(self, wfs_client, sent):
        await wfs_client.fetch_json({
            "request": "GetFeature",
            "typeNames": "hazards",
            "filter": "<fes:Filter/>",
        })

        assert sent[0].method == "POST"
        assert CACHE_BUST_PARAM not in sent[0].url.params


class TestConfig:
    @pytest.fixture
    def required_env(self, monkeypatch):
        monkeypatch.setenv("ROOTS_OGC_WFS_URL", "https://example.com/wfs")
        monkeypatch.setenv("ROOTS_OGC_WARDEN_URL", "http://localhost:8001")
        monkeypatch.setenv("ROOTS_OGC_S3_BUCKET", "test-bucket")
        monkeypatch.delenv("ROOTS_OGC_WFS_BYPASS_CDN_CACHE", raising=False)
        yield

    def test_off_by_default(self, required_env):
        assert OGCMCPServerConfig().wfs_bypass_cdn_cache is False

    def test_env_turns_it_on(self, required_env, monkeypatch):
        monkeypatch.setenv("ROOTS_OGC_WFS_BYPASS_CDN_CACHE", "true")

        assert OGCMCPServerConfig().wfs_bypass_cdn_cache is True
