"""Tests that retrieve_pages never silently drops a requested filter.

With no CQL support (always the case for WFS 1.0.0 with no advertised
operators) ``location`` and ``filter_expression`` must still reach the server,
as an XML ``filter`` parameter, and a ``filter_expression`` with no XML
equivalent is refused with a filter error rather than returning the whole
layer. The layer and GetFeatures tools report that refusal as QUERY_ERROR.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.geospatial.ogc.clients.http import OGCHTTPClient
from fangorn.roots.geospatial.ogc.clients.wfs.v100 import WFS100Client
from fangorn.roots.geospatial.ogc.clients.wfs.v200 import WFS200Client
from fangorn.roots.geospatial.ogc.models.discovery import ServiceMetadata
from fangorn.roots.geospatial.ogc.models.exceptions import FilterError
from fangorn.roots.geospatial.ogc.models.types import WFSVersion
from fangorn.roots.geospatial.ogc.services.tool_manager import ToolRegistrationManager
from fangorn.roots.geospatial.ogc.services.wfs.query import WFSQueryService

LOCATION = "POLYGON((-122.5 37.5, -121.5 37.5, -121.5 38.5, -122.5 38.5, -122.5 37.5))"
UNTRANSLATABLE = "name = 'a' OR name = 'b'"
FEATURE = {
    "type": "Feature",
    "id": "parks.1",
    "properties": {"name": "a"},
    "geometry": {"type": "Point", "coordinates": [-122.0, 38.0]},
}


def _client(cls: type, version: str, *, supports_cql: bool, paging: bool):
    client = cls(
        url="http://test.com/wfs",
        http_client=Mock(spec=OGCHTTPClient),
        supports_cql=supports_cql,
    )
    client._capabilities_cache = {
        "version": version,
        "title": "Test WFS",
        "abstract": None,
        "operations": ["GetCapabilities", "GetFeature"],
        "layers": [],
        "supports_paging": paging,
    }
    client.get_layers = AsyncMock(return_value=[])
    client.applies_cql = AsyncMock(return_value=supports_cql)
    client.uses_lat_first_filters = AsyncMock(return_value=False)
    client.fetch_json = AsyncMock(return_value={"features": [FEATURE]})
    return client


async def _collect(service: WFSQueryService, **kwargs) -> list[dict]:
    features: list[dict] = []
    async for page in service.retrieve_pages(typename="ns:parks", **kwargs):
        features.extend(page)
    return features


class TestNoCqlFallback:
    @pytest.mark.asyncio
    async def test_wfs100_location_becomes_xml_filter(self):
        client = _client(WFS100Client, "1.0.0", supports_cql=False, paging=False)

        await _collect(WFSQueryService(client), location=LOCATION)

        params = client.fetch_json.await_args.args[0]
        assert "geometry" in params["filter"]
        assert "cql_filter" not in params

    @pytest.mark.asyncio
    async def test_translatable_filter_expression_is_kept(self):
        client = _client(WFS100Client, "1.0.0", supports_cql=False, paging=False)

        await _collect(WFSQueryService(client), filter_expression="name = 'a'")

        params = client.fetch_json.await_args.args[0]
        assert "PropertyIsEqualTo" in params["filter"]
        assert "cql_filter" not in params

    @pytest.mark.asyncio
    async def test_untranslatable_filter_expression_is_refused(self):
        client = _client(WFS100Client, "1.0.0", supports_cql=False, paging=False)

        with pytest.raises(FilterError, match="cannot be expressed"):
            await _collect(
                WFSQueryService(client),
                location=LOCATION,
                filter_expression=UNTRANSLATABLE,
            )

        client.fetch_json.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cql_path_unchanged(self):
        client = _client(WFS200Client, "2.0.0", supports_cql=True, paging=True)

        await _collect(
            WFSQueryService(client),
            location=LOCATION,
            filter_expression="name = 'a'",
            max_features=1,
        )

        params = client.fetch_json.await_args.args[0]
        assert "INTERSECTS" in params["cql_filter"]
        assert "name = 'a'" in params["cql_filter"]
        assert "filter" not in params


class TestLayerToolReportsFilterError:
    @pytest.mark.asyncio
    async def test_refused_filter_is_query_error(self):
        client = _client(WFS100Client, "1.0.0", supports_cql=False, paging=False)
        registered: dict = {}
        app = MagicMock()
        app.tool = lambda **_: lambda fn: registered.setdefault("fn", fn)

        ToolRegistrationManager()._register_layer_query_tool(
            app,
            "parks",
            "Parks",
            "Parks layer",
            "ns:parks",
            WFSQueryService(client),
            MagicMock(),
        )

        request_context = MagicMock(workspace_id="ws-1")
        meta = {"tool_call": {"tool_call_id": "tc-1"}}
        with (
            patch(
                "fangorn.roots.geospatial.ogc.services.tool_manager.require_request_context",
                return_value=request_context,
            ),
            patch(
                "fangorn.roots.geospatial.ogc.services.tool_manager.read_client_ctx",
                return_value=meta,
            ),
            pytest.raises(McpError) as exc,
        ):
            await registered["fn"](
                MagicMock(),
                location=None,
                filter_expression=UNTRANSLATABLE,
                max_features=10,
                ingest_cursor=None,
            )

        assert exc.value.error.data["error_code"] == ErrorCode.QUERY_ERROR
        assert "cannot be expressed" in exc.value.error.message


class TestGetFeaturesToolReportsFilterError:
    @pytest.mark.asyncio
    async def test_refused_filter_is_query_error(self):
        client = _client(WFS100Client, "1.0.0", supports_cql=False, paging=False)
        registered: dict = {}
        app = MagicMock()
        app.tool = lambda **_: lambda fn: registered.setdefault("fn", fn)

        ToolRegistrationManager()._register_get_features_tool(
            app,
            ServiceMetadata(
                url="http://test.com/wfs", version=WFSVersion.VERSION_1_0_0
            ),
            WFSQueryService(client),
            MagicMock(),
        )

        request_context = MagicMock(workspace_id="ws-1")
        meta = {"tool_call": {"tool_call_id": "tc-1"}}
        with (
            patch(
                "fangorn.roots.geospatial.ogc.services.tool_manager.require_request_context",
                return_value=request_context,
            ),
            patch(
                "fangorn.roots.geospatial.ogc.services.tool_manager.read_client_ctx",
                return_value=meta,
            ),
            pytest.raises(McpError) as exc,
        ):
            await registered["fn"](
                MagicMock(),
                typename="ns:parks",
                location=None,
                filter_expression=UNTRANSLATABLE,
                max_features=10,
                ingest_cursor=None,
            )

        assert exc.value.error.data["error_code"] == ErrorCode.QUERY_ERROR
        assert "cannot be expressed" in exc.value.error.message
