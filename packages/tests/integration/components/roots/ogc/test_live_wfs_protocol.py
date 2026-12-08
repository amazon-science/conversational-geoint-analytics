"""WFS protocol negotiation and discovery against a live external endpoint.

The sibling ``test_wfs.py`` drives the deployed OGC MCP servers over HTTP, which
covers the whole path but cannot ask for a particular WFS version — the server
negotiates one at startup. These tests construct the client classes in process
so each advertised version is exercised against a real GeoServer, which is where
a version-specific parameter or namespace spelling is actually rejected; a mock
accepts whatever we send it.

They need network access to a third party, not a running Fangorn platform, so
they are the one file in this suite that imports ``roots`` directly.

Run with:
    uv run pytest packages/tests/integration/components/roots/ogc/ -v
"""

import pytest
from fixtures.live_feed import MAX_LIVE_FEED_ATTEMPTS, warn_if_retried

from fangorn.roots.core.paging import PagingStats
from fangorn.roots.geospatial.ogc.clients.http import OGCHTTPClient
from fangorn.roots.geospatial.ogc.clients.wfs.factory import WFSClientFactory
from fangorn.roots.geospatial.ogc.models.types import WFSVersion
from fangorn.roots.geospatial.ogc.services.wfs.discovery import (
    WFSServiceDiscoveryEngine,
)
from fangorn.roots.geospatial.ogc.services.wfs.query import WFSQueryService

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

# NOAA Weather Hazards WFS — a public GeoServer advertising 1.0.0/1.1.0/2.0.0.
NOAA_WFS_URL = "https://opengeo.ncep.noaa.gov/geoserver/wwa/hazards/ows"
NOAA_TYPENAME = "wwa:hazards"


@pytest.fixture
def http_client():
    # NOAA's CDN holds pages ~2 min; read past it, as its deployed server does.
    return OGCHTTPClient(timeout=60, bypass_cdn_cache=True)


class TestVersionNegotiation:
    """Every version the factory can build must build against a real server."""

    async def test_a_version_is_negotiated_when_none_is_asked_for(self, http_client):
        async with http_client:
            client = await WFSClientFactory.create(
                url=NOAA_WFS_URL,
                http_client=http_client,
                version=None,
            )

            assert client.version in {
                WFSVersion.VERSION_1_0_0,
                WFSVersion.VERSION_1_1_0,
                WFSVersion.VERSION_2_0_0,
            }

    @pytest.mark.parametrize(
        "version",
        [
            WFSVersion.VERSION_1_0_0,
            WFSVersion.VERSION_1_1_0,
            WFSVersion.VERSION_2_0_0,
        ],
    )
    async def test_an_explicit_version_is_honoured_and_answers(
        self, http_client, version
    ):
        """The version-specific capabilities parsing has to hold per version."""
        async with http_client:
            client = await WFSClientFactory.create(
                url=NOAA_WFS_URL,
                http_client=http_client,
                version=version,
            )
            capabilities = await client.get_capabilities()
            layers = await client.get_layers()

            assert client.version == version
            assert capabilities is not None
            assert len(layers) > 0
            assert layers[0].typename is not None


class TestServiceDiscovery:
    """Discovery is launch-critical: a server that cannot discover will not start."""

    async def test_metadata_and_layers_are_discovered(self, http_client):
        async with http_client:
            engine = WFSServiceDiscoveryEngine(
                http_client=http_client,
                # Schema fetch is per-layer and not what this asserts.
                fetch_schemas=False,
            )
            metadata = await engine.discover_and_analyze(NOAA_WFS_URL)

            assert metadata.url == NOAA_WFS_URL
            assert metadata.version is not None
            assert len(metadata.layers) > 0

    async def test_discovery_honours_an_explicit_version(self, http_client):
        async with http_client:
            engine = WFSServiceDiscoveryEngine(
                http_client=http_client,
                fetch_schemas=False,
            )
            metadata = await engine.discover_and_analyze(
                NOAA_WFS_URL,
                version=WFSVersion.VERSION_2_0_0,
            )

            assert metadata.version == WFSVersion.VERSION_2_0_0


class TestGetFeature:
    """GetFeature is where the version-specific spellings actually differ.

    WFS 1.x caps a request with ``maxFeatures`` and 2.0 with ``count``, and only
    2.0 pages. A mock accepts either spelling; a real GeoServer rejects the
    wrong one, which is the whole reason these tests reach a live endpoint.

    WFS 1.1.0 is absent on purpose: ``retrieve_pages`` refuses a 1.1.0 endpoint
    that does not advertise startIndex paging, and this one does not, so the
    only reachable request for it is the 1.0.0 one it shares a spelling with.
    """

    @pytest.mark.parametrize(
        "version",
        [WFSVersion.VERSION_1_0_0, WFSVersion.VERSION_2_0_0],
    )
    async def test_features_come_back_for_each_version(self, http_client, version):
        async with http_client:
            client = await WFSClientFactory.create(
                url=NOAA_WFS_URL,
                http_client=http_client,
                version=version,
            )
            service = WFSQueryService(client)

            pages = [
                page
                async for page in service.retrieve_pages(
                    typename=NOAA_TYPENAME, max_features=3, page_size=3
                )
            ]

            features = [f for page in pages for f in page]
            assert 0 < len(features) <= 3
            assert "geometry" in features[0]

    async def test_a_capped_fetch_pages_rather_than_repeating_itself(self, http_client):
        """Two pages, different features — paging that re-sent page one would
        look identical in the row count alone.

        The feed can change between the two pages; paging then stops after one
        with ``source_changed`` (see ``TestBoundedIngestAgainstNoaa``), which
        says nothing about whether it would have repeated itself. Such a read
        must still be duplicate-free, and the two-page check waits for a quiet
        one."""
        async with http_client:
            client = await WFSClientFactory.create(
                url=NOAA_WFS_URL,
                http_client=http_client,
                version=WFSVersion.VERSION_2_0_0,
            )
            service = WFSQueryService(client)

            for attempt in range(1, MAX_LIVE_FEED_ATTEMPTS + 1):
                stats = PagingStats()
                pages = [
                    page
                    async for page in service.retrieve_pages(
                        typename=NOAA_TYPENAME,
                        max_features=4,
                        page_size=2,
                        stats=stats,
                    )
                ]

                assert pages, "the first page is read before any change check"
                # No `if f.get("id")`: features without one would make this
                # vacuous, and the regression it guards is page two repeating
                # page one.
                ids = [f["id"] for page in pages for f in page]
                assert len(set(ids)) == len(ids) == sum(len(page) for page in pages)
                if stats.source_changed:
                    continue
                assert len(pages) >= 2
                break
            else:
                pytest.fail(
                    f"NOAA changed during all {MAX_LIVE_FEED_ATTEMPTS} attempts, "
                    "or the anchor check reports a change on every read"
                )
            warn_if_retried(attempt)


class TestBoundedIngestAgainstNoaa:
    """What a continuation relies on, measured against the real server: the
    count is the true one (GeoServer caps ``resultType=hits`` at 2000), and a
    resume either lands on the next unseen feature or says the source changed.

    NOAA hazards is a live feed: it deletes its oldest rows and appends new
    ones every minute or two, so an offset taken before a change lands past
    rows that slid back. The order itself is stable (GeoServer pages by
    primary key); the set under it is not, which no sort can fix."""

    async def test_the_count_matches_the_servers_own_number_matched(self, http_client):
        async with http_client:
            client = await WFSClientFactory.create(
                url=NOAA_WFS_URL,
                http_client=http_client,
                version=WFSVersion.VERSION_2_0_0,
            )
            service = WFSQueryService(client)

            counted = await service.count_matches(NOAA_TYPENAME)
            page = await client.fetch_json({
                "service": "WFS",
                "version": "2.0.0",
                "request": "GetFeature",
                client.typename_param: NOAA_TYPENAME,
                client.count_param: "1",
                "outputFormat": client.output_format,
            })

            assert counted is not None
            assert counted == page["numberMatched"]

    async def test_resumed_pages_neither_skip_nor_repeat(self, http_client):
        """[0, 20) + [20, 40) resumed from the first read's last feature is
        either exactly [0, 40) of the layer as read just before or just after,
        or stops early with ``source_changed`` — never a silently different
        run of features.

        Every page of the resumed read is anchor-checked, so the feed can
        change between its pages: paging then stops at the first page that
        no longer starts where the previous one ended, and keeps the pages
        it read before (``PagingStats.source_changed``)."""
        async with http_client:
            client = await WFSClientFactory.create(
                url=NOAA_WFS_URL,
                http_client=http_client,
                version=WFSVersion.VERSION_2_0_0,
            )
            layer = (await client.get_layers())[0]
            service = WFSQueryService(client)
            schema = await client.get_layer_schema(layer.typename)
            sort_by = await service.resolve_sort_property(
                layer.typename, schema.properties
            )

            async def ids(
                offset: int,
                n: int,
                stats: PagingStats | None = None,
                anchor: str | None = None,
            ) -> list[str]:
                return [
                    f["id"]
                    async for page in service.retrieve_pages(
                        typename=layer.typename,
                        max_features=n,
                        start_offset=offset,
                        sort_by=sort_by,
                        stats=stats,
                        anchor_id=anchor,
                    )
                    for f in page
                ]

            # The feed may change during any read; each one that sees it says
            # so, and the comparison is retried on a quieter moment.
            for _ in range(3):
                before, first, second, after_stats = (PagingStats() for _ in range(4))
                whole = await ids(0, 40, before)
                head = await ids(0, 20, first)
                tail = await ids(20, 20, second, anchor=first.last_id)
                after = await ids(0, 40, after_stats)

                assert first.last_id is not None, "NOAA features carry ids"
                if second.source_changed:
                    # The pages kept before the change continue ``head``: none
                    # repeats a feature, and the read stopped short.
                    assert len(tail) < 20, "a changed source must stop the read"
                    assert len(set(tail)) == len(tail), "no feature twice"
                    assert not set(tail) & set(head), "no feature from head again"
                    assert second.features == len(tail)
                if any(s.source_changed for s in (before, first, second, after_stats)):
                    continue
                assert len(whole) == 40
                assert head + tail in (whole, after)
                break
            else:
                pytest.fail(
                    "NOAA changed during all 3 attempts, or the anchor check "
                    "reports a mismatch on every read"
                )
