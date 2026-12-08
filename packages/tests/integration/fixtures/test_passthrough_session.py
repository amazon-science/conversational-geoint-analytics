"""Unit tests for reaching roots servers through Xylem's passthrough gateway.

Pure unit tests — no cluster, no network. The gateway's ``/roots/*`` routes are
off, so every roots fixture URL is a ``xylem-passthrough://<server-id>``
address that ``create_mcp_session`` turns into a ``PassthroughSession`` on the
gateway MCP. These pin the address parsing, the tool-name scoping, the receipt
parsing and the registry health gate those sessions rely on.
"""

from __future__ import annotations

import httpx
import pytest
from fixtures import services
from fixtures.mcp import PassthroughSession, passthrough_server_id, persisted_dataset_id
from fixtures.resources import DatasetTracker
from fixtures.services import check_registered_server_health, roots_passthrough_url
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

pytestmark = pytest.mark.static


class _FakeGatewaySession:
    """Stands in for a gateway-MCP ``TimeoutClientSession``: records calls and
    lists a fixed menu spanning two servers."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def call_tool(
        self, name: str, arguments: dict | None = None, meta: dict | None = None
    ) -> CallToolResult:
        self.calls.append(name)
        return CallToolResult(content=[TextContent(type="text", text="ok")])

    async def list_tools(self) -> ListToolsResult:
        return ListToolsResult(
            tools=[
                Tool(
                    name="roots-platform-analytics_RunSQLQuery",
                    description="[Passthrough: roots-platform-analytics] Run DuckDB SQL",
                    inputSchema={"type": "object"},
                ),
                Tool(
                    name="roots-analytics-extra_Other",
                    description="[Passthrough: roots-analytics-extra] Other",
                    inputSchema={"type": "object"},
                ),
                Tool(
                    name="roots-geospatial-esri-1_ASAMeventsV1",
                    description="[Passthrough: roots-geospatial-esri-1] ASAM",
                    inputSchema={"type": "object"},
                ),
            ]
        )


class _FakeClient:
    """AsyncClient stand-in: one scripted answer per ``get``, counting calls."""

    def __init__(self, sequence: list[httpx.Response | Exception]) -> None:
        self._sequence = list(sequence)
        self.calls = 0

    async def get(self, url: str, **_: object) -> httpx.Response:
        item = self._sequence[self.calls]
        self.calls += 1
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture(autouse=True)
def _no_retry_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """Zero the inter-attempt delay so these unit tests don't actually wait."""

    async def _instant(_seconds: float) -> None:
        return None

    monkeypatch.setattr(services.asyncio, "sleep", _instant)


class TestPassthroughServerId:
    """The address names a server; anything else is an ordinary URL."""

    @pytest.mark.parametrize("suffix", ["", "/mcp", "/mcp/"])
    def test_address_names_the_server(self, suffix: str) -> None:
        url = roots_passthrough_url("roots-platform-analytics") + suffix
        assert passthrough_server_id(url) == "roots-platform-analytics"

    def test_ordinary_url_is_not_an_address(self) -> None:
        url = "http://localhost:3000/xylem/api/v1/gateway/mcp/"
        assert passthrough_server_id(url) is None

    def test_other_path_on_an_address_is_refused(self) -> None:
        # e.g. f"{roots_x_url}/health" — the server's own HTTP surface, which
        # has no route; it must not silently become a gateway MCP session.
        with pytest.raises(ValueError, match="has no gateway route"):
            passthrough_server_id(
                roots_passthrough_url("roots-geospatial-stac") + "/health"
            )


class TestPassthroughSession:
    """A session scoped to one server reads like a direct connection to it."""

    async def test_call_tool_qualifies_the_name(self) -> None:
        gateway = _FakeGatewaySession()
        session = PassthroughSession(gateway, "roots-platform-analytics")
        await session.call_tool("RunSQLQuery", {"sql_query": "SELECT 1"})
        assert gateway.calls == ["roots-platform-analytics_RunSQLQuery"]

    async def test_already_qualified_name_is_left_alone(self) -> None:
        gateway = _FakeGatewaySession()
        session = PassthroughSession(gateway, "roots-platform-analytics")
        await session.call_tool("roots-platform-analytics_RunSQLQuery")
        assert gateway.calls == ["roots-platform-analytics_RunSQLQuery"]

    async def test_list_tools_shows_only_this_servers_tools(self) -> None:
        # ``roots-analytics-extra_`` shares the prefix text but is another
        # server: matching is on ``<server-id>_``, so it stays out.
        session = PassthroughSession(_FakeGatewaySession(), "roots-platform-analytics")
        tools = (await session.list_tools()).tools
        assert [(t.name, t.description) for t in tools] == [
            ("RunSQLQuery", "Run DuckDB SQL")
        ]


class TestPersistedDatasetId:
    """The receipt line names the catalogue id of the registered output."""

    def test_reads_the_id_from_the_receipt_line(self) -> None:
        result = CallToolResult(
            content=[
                TextContent(type="text", text="3 rows"),
                TextContent(type="text", text="Result persisted as dataset 'x'."),
                TextContent(
                    type="text", text="Result persisted to datastore: ds-abc_123"
                ),
            ]
        )
        assert persisted_dataset_id(result) == "ds-abc_123"

    def test_no_receipt_means_nothing_persisted(self) -> None:
        result = CallToolResult(content=[TextContent(type="text", text="3 rows")])
        assert persisted_dataset_id(result) is None


class TestDatasetTrackerTrackOutput:
    """A persisted tool output is queued for teardown deletion; no receipt, no-op."""

    def test_receipt_is_tracked(self) -> None:
        tracker = DatasetTracker()
        result = CallToolResult(
            content=[
                TextContent(type="text", text="Result persisted to datastore: ds-1")
            ]
        )
        assert tracker.track_output("ws-a", result) == "ds-1"
        assert tracker.tracked == [("ws-a", "ds-1")]

    def test_no_receipt_tracks_nothing(self) -> None:
        tracker = DatasetTracker()
        result = CallToolResult(content=[TextContent(type="text", text="3 rows")])
        assert tracker.track_output("ws-a", result) is None
        assert tracker.tracked == []


class TestCheckRegisteredServerHealth:
    """The require_* gate asks Xylem's registry, with the same retry contract
    as the direct probe it replaced."""

    async def test_healthy_server_passes_first_time(self) -> None:
        client = _FakeClient([httpx.Response(200, json={"status": "healthy"})])
        ok, msg = await check_registered_server_health(client, "s", "S", {})
        assert ok is True, msg
        assert client.calls == 1

    async def test_cold_server_is_waited_out(self) -> None:
        client = _FakeClient([
            httpx.Response(404),
            httpx.TimeoutException("t"),
            httpx.Response(200, json={"status": "degraded"}),
            httpx.Response(200, json={"status": "healthy"}),
        ])
        ok, msg = await check_registered_server_health(client, "s", "S", {})
        assert ok is True, msg
        assert client.calls == 4

    async def test_unhealthy_server_fails_after_all_attempts(self) -> None:
        attempts = services._HEALTH_RETRY_ATTEMPTS
        client = _FakeClient(
            [httpx.Response(200, json={"status": "unreachable"})] * attempts
        )
        ok, msg = await check_registered_server_health(client, "s", "S", {})
        assert ok is False
        assert "unreachable" in msg
        assert client.calls == attempts

    async def test_refused_probe_fails_fast(self) -> None:
        # The probe's own token was refused — not a cold server; don't wait.
        client = _FakeClient([httpx.Response(403, text="denied")])
        ok, msg = await check_registered_server_health(client, "s", "S", {})
        assert ok is False
        assert "refused" in msg
        assert client.calls == 1
