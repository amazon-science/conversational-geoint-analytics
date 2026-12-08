"""Tests for XylemClient._parse_tool_results — the response-parsing linchpin.

data.sources enumeration depends on the parser preserving the server's
``tool_group`` (the data-layers discriminator) and the tool's ``annotations``.
A regression that dropped either would otherwise stay green — this locks them in.

Also covers ``enumerate_tools``'s ``{"results": [...]}`` → ``{"items": [...]}``
normalization — the line that actually feeds ``_parse_tool_results`` on the
default discovery path — which had no unit coverage.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from fangorn.entmoot.infrastructure.clients.xylem import XylemClient


def _client() -> XylemClient:
    # _parse_tool_results is pure — the http_client is never touched here.
    return XylemClient(base_url="http://xylem.test", http_client=MagicMock())


def _response(**tool_over):
    tool = {
        "name": "USGSSeismicDatav1",
        "server_id": "roots-geospatial-esri-1",
        "title": "USGS Seismic",
        "description": "Recent earthquakes.",
        "input_schema": {"properties": {"where_clause": {"type": "string"}}},
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "openWorldHint": True,
        },
        "capabilities": ["read-only", "external"],
    }
    tool.update(tool_over)
    return {
        "items": [
            {
                "tool": tool,
                "server": {
                    "id": "roots-geospatial-esri-1",
                    "name": "ESRI Server 1",
                    "endpoint": "http://esri-1:8000/mcp",
                    "transport": "streamable-http",
                    "tool_group": "data-layers",
                    "health_status": "healthy",
                },
                "relevance_score": 0.9,
            }
        ]
    }


class TestParseToolResults:
    def test_preserves_server_tool_group(self):
        """tool_group is the data-layers discriminator list_sources filters on —
        dropping it would silently empty data.sources."""
        results = _client()._parse_tool_results(_response())
        assert len(results) == 1
        assert results[0].server.tool_group == "data-layers"

    def test_preserves_tool_annotations(self):
        results = _client()._parse_tool_results(_response())
        ann = results[0].tool.annotations
        assert ann is not None
        assert ann.read_only_hint is True
        assert ann.open_world_hint is True

    def test_missing_annotations_is_none_not_error(self):
        """A tool without annotations parses cleanly (annotations=None)."""
        resp = _response()
        del resp["items"][0]["tool"]["annotations"]
        results = _client()._parse_tool_results(resp)
        assert results[0].tool.annotations is None

    def test_carries_core_fields(self):
        results = _client()._parse_tool_results(_response())
        t = results[0].tool
        assert t.name == "USGSSeismicDatav1"
        assert t.server_id == "roots-geospatial-esri-1"
        assert t.qualified_name == "roots-geospatial-esri-1_USGSSeismicDatav1"


def _enumerate_context():
    ctx = MagicMock()
    ctx.to_headers.return_value = {"Authorization": "Bearer test-token"}
    return ctx


class TestEnumerateToolsNormalization:
    """``enumerate_tools`` maps the endpoint's ``{"results": [...]}`` envelope
    onto the shared parser's ``{"items": [...]}`` shape. This is the line that
    feeds ``data.sources``; if it read the wrong key, discovery would silently
    return zero sources with no error.
    """

    @pytest.mark.asyncio
    async def test_reads_results_key_and_parses(self):
        http_client = AsyncMock(spec=httpx.AsyncClient)
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 200
        # Endpoint envelope is ``results`` (not the paginated ``items``).
        resp.json.return_value = {"results": _response()["items"]}
        http_client.get.return_value = resp

        client = XylemClient(base_url="http://xylem.test", http_client=http_client)
        with patch(
            "fangorn.entmoot.infrastructure.clients.xylem._require_context",
            return_value=_enumerate_context(),
        ):
            results = await client.enumerate_tools(tool_group="data-layers")

        # The single data-layer tool round-trips through the normalization +
        # parser with its discriminator intact.
        assert len(results) == 1
        assert results[0].tool.name == "USGSSeismicDatav1"
        assert results[0].server.tool_group == "data-layers"
        # It hit the enumerate endpoint, not the search endpoint.
        assert http_client.get.await_args.args[0].endswith("/gateway/tools")

    @pytest.mark.asyncio
    async def test_missing_results_key_yields_empty_not_error(self):
        """An envelope without ``results`` parses to [] (data.sources empty),
        not a KeyError that would surface as an opaque discovery failure."""
        http_client = AsyncMock(spec=httpx.AsyncClient)
        resp = MagicMock(spec=httpx.Response)
        resp.status_code = 200
        resp.json.return_value = {}  # no "results"
        http_client.get.return_value = resp

        client = XylemClient(base_url="http://xylem.test", http_client=http_client)
        with patch(
            "fangorn.entmoot.infrastructure.clients.xylem._require_context",
            return_value=_enumerate_context(),
        ):
            results = await client.enumerate_tools(tool_group="data-layers")

        assert results == []


def _client_returning(payload: dict) -> XylemClient:
    http_client = AsyncMock(spec=httpx.AsyncClient)
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = 200
    resp.json.return_value = payload
    http_client.get.return_value = resp
    return XylemClient(base_url="http://xylem.test", http_client=http_client)


class TestSearchKeepsHasMore:
    """Xylem reports ``has_more`` when a search was capped; the client keeps it."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("has_more", [True, False])
    async def test_page_carries_has_more(self, has_more):
        client = _client_returning({**_response(), "has_more": has_more})
        with patch(
            "fangorn.entmoot.infrastructure.clients.xylem._require_context",
            return_value=_enumerate_context(),
        ):
            page = await client.search_tools_page(query="weather", limit=1)

        assert page.has_more is has_more
        assert len(page.items) == 1

    @pytest.mark.asyncio
    async def test_search_tools_still_returns_the_plain_list(self):
        client = _client_returning({**_response(), "has_more": True})
        with patch(
            "fangorn.entmoot.infrastructure.clients.xylem._require_context",
            return_value=_enumerate_context(),
        ):
            results = await client.search_tools(query="weather")

        assert [r.tool.name for r in results] == ["USGSSeismicDatav1"]

    def test_parser_keeps_an_unhealthy_servers_status(self):
        resp = _response()
        resp["items"][0]["server"]["health_status"] = "unreachable"
        (result,) = _client()._parse_tool_results(resp)
        assert result.server.health_status == "unreachable"


class TestListUnavailableServers:
    @pytest.mark.asyncio
    async def test_parses_status_error_and_last_seen(self):
        client = _client_returning({
            "servers": [
                {
                    "id": "ogc-server-synthetic",
                    "name": "Synthetic OGC",
                    "tool_group": "data-layers",
                    "health_status": "unreachable",
                    "last_seen": "2026-11-16T09:00:00Z",
                    "last_error": "Connection refused",
                }
            ]
        })
        with patch(
            "fangorn.entmoot.infrastructure.clients.xylem._require_context",
            return_value=_enumerate_context(),
        ):
            (server,) = await client.list_unavailable_servers(tool_group="data-layers")

        assert server.id == "ogc-server-synthetic"
        assert server.health_status == "unreachable"
        assert server.last_error == "Connection refused"
        assert server.last_seen is not None
        assert client._http_client.get.await_args.args[0].endswith(
            "/gateway/tools/unavailable-servers"
        )
