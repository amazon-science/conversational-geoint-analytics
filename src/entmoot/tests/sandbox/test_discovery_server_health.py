"""data.sources / capabilities say when a server is down or a search was capped.

A server that is down is named, not silently absent from ``dir()``; its tools
are flagged rather than listed as healthy; a capped search says so.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock

from fangorn.entmoot.infrastructure.sandbox.sdk.capabilities import (
    CapabilitiesNamespace,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.resolving import HandleList
from fangorn.entmoot.infrastructure.sandbox.sdk.sources import SourcesNamespace
from fangorn.heartwood.models import (
    HealthStatus,
    PaginatedResponse,
    ServerRegistration,
    ToolDefinition,
    ToolSearchResult,
    TransportType,
)


def _server(health: HealthStatus, server_id: str = "ogc-server-synthetic"):
    return ServerRegistration(
        id=server_id,
        name=server_id,
        endpoint="http://x/mcp",
        transport=TransportType.STREAMABLE_HTTP,
        tool_group="data-layers",
        health_status=health,
    )


def _hit(name: str, health: HealthStatus) -> ToolSearchResult:
    return ToolSearchResult(
        tool=ToolDefinition(
            name=name,
            server_id="ogc-server-synthetic",
            description="Synthetic layer.",
            input_schema={"type": "object"},
        ),
        server=_server(health),
    )


def _sources(*hits: ToolSearchResult, down=()) -> tuple[SourcesNamespace, MagicMock]:
    inv = MagicMock()
    inv.list_sources.return_value = list(hits)
    inv.list_unavailable_servers.return_value = list(down)
    return SourcesNamespace(inv), inv


def _down_server() -> ServerRegistration:
    server = _server(HealthStatus.UNREACHABLE)
    server.last_seen = datetime(2026, 11, 16, 9, 0, tzinfo=timezone.utc)
    server.record_error("Connection refused")
    return server


class TestToolsOfAnUnhealthyServer:
    def test_are_still_listed_but_flagged(self):
        s, _ = _sources(_hit("SyntheticLayerv1", HealthStatus.UNREACHABLE))

        assert "synthetic_layer" in dir(s)
        assert "[server unreachable]" in repr(s.synthetic_layer)
        assert "[server unreachable]" in s.synthetic_layer.__doc__

    def test_healthy_tools_carry_no_flag(self):
        s, _ = _sources(_hit("SyntheticLayerv1", HealthStatus.HEALTHY))

        assert "server" not in repr(s.synthetic_layer)

    def test_degraded_is_flagged_too(self):
        s, _ = _sources(_hit("SyntheticLayerv1", HealthStatus.DEGRADED))

        assert "[server degraded]" in repr(s.synthetic_layer)


class TestARegisteredServerWithNoTools:
    def test_is_named_in_the_namespace_repr(self):
        s, _ = _sources(down=[_down_server()])

        text = repr(s)

        assert "no external sources available" in text
        assert "ogc-server-synthetic" in text
        assert "currently unreachable" in text
        assert "Connection refused" in text
        assert "2026-11-16 09:00" in text

    def test_unavailable_lists_it_with_the_error(self):
        s, inv = _sources(down=[_down_server()])

        (line,) = s.unavailable()

        assert line.startswith("ogc-server-synthetic: registered, currently")
        assert "Connection refused" in line
        inv.list_unavailable_servers.assert_called_with("data-layers")

    def test_never_answered_says_so(self):
        server = _server(HealthStatus.UNREACHABLE)
        s, _ = _sources(down=[server])

        assert "never answered since registration" in s.unavailable()[0]

    def test_a_wrong_name_is_not_reported_as_plain_absent(self):
        s, _ = _sources(down=[_down_server()])

        try:
            s.synthetic_layer
        except AttributeError as e:
            message = str(e)

        assert "not absent" in message
        assert "ogc-server-synthetic" in message

    def test_all_servers_answering_adds_nothing(self):
        s, _ = _sources(_hit("SyntheticLayerv1", HealthStatus.HEALTHY))

        assert s.unavailable() == []
        assert "not answering" not in repr(s)

    def test_unavailable_is_discoverable_via_dir(self):
        s, _ = _sources()

        assert "unavailable" in dir(s)

    def test_capabilities_namespace_names_them_too(self):
        inv = MagicMock()
        inv.list_capabilities.return_value = []
        inv.list_unavailable_servers.return_value = [_down_server()]
        caps = CapabilitiesNamespace(inv)

        assert "ogc-server-synthetic" in caps.unavailable()[0]
        inv.list_unavailable_servers.assert_called_with("capabilities")


class TestSearchSaysWhenItWasCapped:
    def test_has_more_is_carried_and_shown(self):
        s, inv = _sources(_hit("SyntheticLayerv1", HealthStatus.HEALTHY))
        inv.search_group_page.return_value = PaginatedResponse[ToolSearchResult](
            items=[_hit("SyntheticLayerv1", HealthStatus.HEALTHY)], has_more=True
        )

        hits = s.search("synthetic", limit=1)

        assert isinstance(hits, HandleList)
        assert hits.has_more is True
        assert "showing 1; more available" in repr(hits)
        assert len(hits) == 1

    def test_an_uncapped_search_reads_like_a_plain_list(self):
        s, inv = _sources(_hit("SyntheticLayerv1", HealthStatus.HEALTHY))
        inv.search_group_page.return_value = PaginatedResponse[ToolSearchResult](
            items=[_hit("SyntheticLayerv1", HealthStatus.HEALTHY)]
        )

        hits = s.search("synthetic")

        assert hits.has_more is False
        assert "showing" not in repr(hits)

    def test_the_unavailable_list_is_fetched_once_per_load(self):
        s, inv = _sources(down=[_down_server()])

        repr(s)
        repr(s)
        s.unavailable()

        assert inv.list_unavailable_servers.call_count == 1

    def test_a_hit_from_an_unhealthy_server_is_flagged(self):
        s, inv = _sources()
        inv.search_group_page.return_value = PaginatedResponse[ToolSearchResult](
            items=[_hit("SyntheticLayerv1", HealthStatus.UNREACHABLE)]
        )

        (handle,) = s.search("synthetic")

        assert "[server unreachable]" in repr(handle)
