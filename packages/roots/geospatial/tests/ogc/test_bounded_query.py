"""A WFS query tool counts first, stops at its cap, and continues by cursor.

Driven end to end through the registered tool against a fake WFS server and a
real (SQLite-backed) Iceberg catalog, because the behaviour under test spans
both: the cursor resumes the server-side query at the offset the stored
dataset holds, and the rows land in the dataset the first call created.
"""

import asyncio
import json
from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from mcp.server.fastmcp import FastMCP
from mcp.shared.exceptions import McpError

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.iceberg import IcebergCatalogConfig
from fangorn.heartwood.models import INGEST_CURSOR_ARG, IngestCursor, WorkspaceObject
from fangorn.roots.core.storage import IcebergStorage
from fangorn.roots.geospatial.ogc.clients.http import OGCHTTPClient
from fangorn.roots.geospatial.ogc.clients.wfs.v100 import WFS100Client
from fangorn.roots.geospatial.ogc.clients.wfs.v110 import WFS110Client
from fangorn.roots.geospatial.ogc.clients.wfs.v200 import WFS200Client
from fangorn.roots.geospatial.ogc.ingest import IngestLimits
from fangorn.roots.geospatial.ogc.models.discovery import (
    LayerInfo,
    ServiceMetadata,
    WFSLayerSchema,
)
from fangorn.roots.geospatial.ogc.models.exceptions import PagingNotSupportedError
from fangorn.roots.geospatial.ogc.models.types import WFSVersion
from fangorn.roots.geospatial.ogc.services.tool_manager import ToolRegistrationManager
from fangorn.roots.geospatial.ogc.services.wfs.query import WFSQueryService

CAP = 25
TOOL = "hazards"
LAYER = LayerInfo(
    typename="ns:hazards",
    title="Hazards",
    layer_schema=WFSLayerSchema(
        properties={"name": "xsd:string", "objectid": "xsd:int"},
        geometry_column="geometry",
    ),
)


def _capabilities_client(cls=WFS200Client, version="2.0.0"):
    client = cls(url="http://test.com/wfs", http_client=Mock(spec=OGCHTTPClient))
    client._capabilities_cache = {
        "version": version,
        "title": "Test WFS",
        "abstract": None,
        "operations": ["GetCapabilities", "GetFeature"],
        "layers": [],
        "supports_paging": True,
    }
    client.get_capabilities = AsyncMock()
    return client


def _json_response(body: dict) -> MagicMock:
    return MagicMock(is_success=True, json=MagicMock(return_value=body))


def _feature(i: int) -> dict:
    return {
        "type": "Feature",
        "id": f"hazards.{i}",
        "geometry": {"type": "Point", "coordinates": [float(i), 1.0]},
        "properties": {"objectid": i, "name": f"warning {i}"},
    }


class FakeServer:
    """Serves features sorted by ``sortBy``, by startIndex/count."""

    def __init__(self, count: int, fail_from_start: int | None = None) -> None:
        # Stored out of order, so an unsorted read would differ.
        self.features = [_feature(i) for i in reversed(range(count))]
        self.fail_from_start = fail_from_start
        self.fail_once_from_start: int | None = None
        self.requests: list[dict] = []
        # Called with the request number before each request is answered, so a
        # test can change the layer between pages the way a live feed does.
        self.before_request: Callable[[int], None] | None = None
        # Positions in the order a request without startIndex reads, if any.
        self.heap_order: list[int] | None = None

    def drop_head(self, n: int, *, sort_by: str | None = None) -> None:
        """Delete the first ``n`` features of a read's order, as NOAA does
        when it expires its oldest hazards (the head of its primary key)."""
        rows = self.features
        if sort_by:
            rows = sorted(rows, key=lambda f: f["properties"][sort_by])
        gone = {f["id"] for f in rows[:n]}
        self.features = [f for f in self.features if f["id"] not in gone]

    async def fetch_json(self, params: dict, max_bytes: int | None = None) -> dict:
        self.requests.append(params)
        if self.before_request is not None:
            self.before_request(len(self.requests))
        start = int(params.get("startIndex", 0))
        if self.fail_from_start is not None and start >= self.fail_from_start:
            raise RuntimeError("upstream went away mid-continuation")
        if self.fail_once_from_start is not None and start >= self.fail_once_from_start:
            self.fail_once_from_start = None
            raise RuntimeError("upstream dropped one request")
        rows = self.features
        if self.heap_order is not None and "startIndex" not in params:
            # GeoServer orders by primary key only for a request that carries
            # startIndex; without one it returns the table's own order.
            rows = [rows[i] for i in self.heap_order]
        if params.get("sortBy"):
            prop = params["sortBy"]
            rows = sorted(rows, key=lambda f: f["properties"][prop])
        size = params.get("count") or params.get("maxFeatures")
        page = rows[start : start + int(size)]
        return {
            "type": "FeatureCollection",
            "features": page,
            "numberMatched": len(self.features),
        }


@pytest.fixture
def storage(tmp_path):
    yield IcebergStorage(
        config=IcebergCatalogConfig(
            catalog_uri=f"sqlite:///{tmp_path}/catalog.db",
            warehouse=str(tmp_path / "warehouse"),
        ),
        source_name="roots-geospatial-ogc",
    )


def _tool(
    storage,
    server: FakeServer,
    *,
    limits=None,
    page_size=100,
    client_cls=None,
    mode="per-layer",
):
    client = (
        _capabilities_client(client_cls, "1.0.0")
        if client_cls
        else _capabilities_client()
    )
    client.fetch_json = server.fetch_json
    client.count_features = AsyncMock(return_value=len(server.features))
    client.sorted_values = AsyncMock(
        side_effect=lambda _t, prop, limit, **_: (
            list(range(limit)) if prop == "objectid" else [None] * limit
        )
    )
    service = WFSQueryService(
        client,
        default_max_features=CAP,
        default_page_size=page_size,
        page_vertex_target=None,
        max_page_bytes=None,
    )
    registered: dict = {}

    def _decorator(*, name: str, **_kwargs):
        def _wrap(fn):
            registered[name] = fn
            return fn

        return _wrap

    app = MagicMock()
    app.tool.side_effect = _decorator
    ToolRegistrationManager(
        max_output=CAP,
        ingest_limits=limits or IngestLimits(dataset_max_rows=100),
    ).register_tools(
        app=app,
        service_metadata=ServiceMetadata(
            url="http://test.com/wfs",
            version=WFSVersion.VERSION_2_0_0,
            title="Test WFS",
            layers=[LAYER],
            capabilities=["GetFeature"],
            supports_paging=True,
        ),
        query_service=service,
        storage=storage,
        mode=mode,
    )
    return registered[TOOL if mode == "per-layer" else "GetFeatures"], client


async def _call(tool, tool_call_id: str, *, cursor: str | None = None, **kwargs):
    args = {"location": None, "filter_expression": None, "max_features": CAP}
    args["ingest_cursor"] = cursor
    with (
        patch(
            "fangorn.roots.geospatial.ogc.services.tool_manager.require_request_context",
            return_value=MagicMock(workspace_id="ws-1"),
        ),
        patch(
            "fangorn.roots.geospatial.ogc.services.tool_manager.read_client_ctx",
            return_value={"tool_call": {"tool_call_id": tool_call_id}},
        ),
    ):
        return await tool(MagicMock(), **{**args, **kwargs})


def _status(response) -> dict:
    line = next(
        ln for ln in response[0].text.splitlines() if ln.startswith("Ingest status: ")
    )
    return json.loads(line.removeprefix("Ingest status: "))


def _object_ids(storage, dataset_id: str = "tc-1") -> list[int]:
    table = storage._catalog.load_table(storage._table_id("ws-1", dataset_id))
    return sorted(table.scan().to_arrow().column("objectid").to_pylist())


class TestACappedQueryContinuesIntoOneDataset:
    @pytest.mark.asyncio
    async def test_cursor_calls_append_until_complete(self, storage):
        server = FakeServer(60)
        tool, _ = _tool(storage, server)

        first = await _call(tool, "tc-1")
        status = _status(first)
        assert status["status"] == "partial"
        assert status["reason"] == "row_cap"
        assert (status["rows"], status["total_rows"], status["matched"]) == (25, 25, 60)
        assert status["ordering"] == "stable"
        assert "call this tool again" in first[0].text

        second = await _call(tool, "tc-2", cursor=status["cursor"])
        status = _status(second)
        assert (status["status"], status["rows"], status["total_rows"]) == (
            "partial",
            25,
            50,
        )
        assert WorkspaceObject.model_validate_json(second[1].text).id == "tc-1", (
            "a continuation must describe the first call's dataset, not its own"
        )

        third = await _call(tool, "tc-3", cursor=status["cursor"])
        status = _status(third)
        assert status["status"] == "complete"
        assert (status["rows"], status["total_rows"]) == (10, 60)
        assert "cursor" not in status

        merged = WorkspaceObject.model_validate_json(third[1].text)
        assert merged.dimensions.spatial.extent == [0.0, 1.0, 59.0, 1.0], (
            "a continuation must merge its extent with the stored one"
        )
        assert _object_ids(storage) == list(range(60)), (
            "continuations skipped or repeated rows"
        )
        # Each continuation starts one feature early, at the cursor's anchor.
        assert [r["startIndex"] for r in server.requests[1:]] == ["24", "49"]
        assert {r["sortBy"] for r in server.requests} == {"objectid"}

    @pytest.mark.asyncio
    async def test_a_small_answer_is_complete_with_no_cursor(self, storage):
        tool, _ = _tool(storage, FakeServer(7))

        status = _status(await _call(tool, "tc-1"))

        assert status["status"] == "complete"
        assert status["total_rows"] == 7
        assert "cursor" not in status

    @pytest.mark.asyncio
    async def test_a_layer_with_no_sortable_property_is_best_effort(self, storage):
        server = FakeServer(60)
        tool, client = _tool(storage, server)
        client.sorted_values = AsyncMock(return_value=["same"] * 50)

        status = _status(await _call(tool, "tc-1"))

        assert status["ordering"] == "best_effort"
        assert "sortBy" not in server.requests[0]


class TestTheDatasetLimitsHold:
    @pytest.mark.asyncio
    async def test_a_query_over_the_limit_is_continued_up_to_it(self, storage):
        """A whole-layer NOAA query matches ~43k rows. It is continued like any
        other — no cliff where one more match means ten times fewer rows — and
        the dataset limit, not the count, is what stops it."""
        server = FakeServer(60)
        tool, _ = _tool(storage, server, limits=IngestLimits(dataset_max_rows=50))

        first = await _call(tool, "tc-1", max_features=25)
        status = _status(first)
        assert status["status"] == "partial"
        assert (status["matched"], status["dataset_max_rows"]) == (60, 50)
        assert "cannot reach all of them" in first[0].text

        second = await _call(tool, "tc-2", cursor=status["cursor"], max_features=25)
        status = _status(second)
        assert status["status"] == "limit_reached"
        assert status["reason"] == "dataset_rows"
        assert (status["total_rows"], status["matched"]) == (50, 60)
        assert "cursor" not in status
        assert _object_ids(storage) == list(range(50))

    @pytest.mark.asyncio
    async def test_continuation_stops_at_the_row_limit(self, storage):
        """A count under the limit at first can still grow past it as the
        agent follows cursors; the limit caps the last call's budget."""
        server = FakeServer(60)
        tool, client = _tool(storage, server, limits=IngestLimits(dataset_max_rows=40))
        client.count_features = AsyncMock(return_value=None)

        first = _status(await _call(tool, "tc-1"))
        second = _status(await _call(tool, "tc-2", cursor=first["cursor"]))

        assert second["status"] == "limit_reached"
        assert second["reason"] == "dataset_rows"
        assert (second["rows"], second["total_rows"]) == (15, 40)
        assert "cursor" not in second
        assert len(_object_ids(storage)) == 40


class TestACursorIsCheckedOnUse:
    @pytest.mark.asyncio
    async def test_a_cursor_with_its_own_filters_is_refused(self, storage):
        tool, _ = _tool(storage, FakeServer(60))
        cursor = _status(await _call(tool, "tc-1"))["cursor"]

        with pytest.raises(McpError) as exc:
            await _call(tool, "tc-2", cursor=cursor, filter_expression="objectid > 1")

        assert exc.value.error.data["error_code"] == ErrorCode.VALIDATION_ERROR

    @pytest.mark.asyncio
    async def test_a_replayed_cursor_is_stale(self, storage):
        tool, _ = _tool(storage, FakeServer(60))
        cursor = _status(await _call(tool, "tc-1"))["cursor"]
        await _call(tool, "tc-2", cursor=cursor)

        with pytest.raises(McpError) as exc:
            await _call(tool, "tc-3", cursor=cursor)

        assert "stale" in exc.value.error.message
        assert len(_object_ids(storage)) == 50

    @pytest.mark.asyncio
    async def test_a_cursor_into_another_workspace_is_denied(self, storage):
        tool, _ = _tool(storage, FakeServer(60))
        cursor = _status(await _call(tool, "tc-1"))["cursor"]
        forged = IngestCursor.decode(cursor).model_copy(update={"workspace_id": "ws-2"})

        with pytest.raises(McpError) as exc:
            await _call(tool, "tc-2", cursor=forged.encode())

        assert exc.value.error.data["error_code"] == ErrorCode.PERMISSION_DENIED


class TestAFailedContinuationKeepsWhatCameBefore:
    @pytest.mark.asyncio
    async def test_rows_appended_before_the_failure_are_rolled_back(self, storage):
        """Small pages make the continuation flush (10 pages) before failing,
        so there is something of its own to undo."""
        server = FakeServer(60)
        tool, _ = _tool(storage, server, page_size=2)
        cursor = _status(await _call(tool, "tc-1"))["cursor"]
        server.fail_from_start = 47

        with pytest.raises(McpError):
            await _call(tool, "tc-2", cursor=cursor)

        assert _object_ids(storage) == list(range(25))


class TestTheClientCountsAndSorts:
    def test_get_carries_sort_by_and_post_renders_a_sort_element(self):
        v2 = _capabilities_client()
        v1 = _capabilities_client(WFS110Client, "1.1.0")

        fes = v2._sort_by_element("objectid")
        ogc = v1._sort_by_element("objectid")

        assert "<fes:ValueReference>objectid</fes:ValueReference>" in fes
        assert "<ogc:PropertyName>objectid</ogc:PropertyName>" in ogc
        assert v2._sort_by_element(None) == ""

    def test_the_sort_element_escapes_the_property(self):
        assert "a&amp;b" in _capabilities_client()._sort_by_element("a&b")

    @pytest.mark.asyncio
    async def test_a_count_fetches_one_feature_without_paging_or_sort(self):
        client = _capabilities_client()
        client._get_feature_response = AsyncMock(
            return_value=_json_response({"numberMatched": 43658, "features": [{}]})
        )
        client._probe_hits = AsyncMock(return_value=2000)

        matched = await client.count_features(
            {
                "typenames": "ns:hazards",
                "count": "25",
                "startIndex": "50",
                "outputFormat": "text/xml",
                "sortBy": "objectid",
                "cql_filter": "severity = 'Severe'",
            },
            max_bytes=4_000_000,
        )

        assert matched == 43658
        sent = client._get_feature_response.await_args
        assert sent.args[0] == {
            "typenames": "ns:hazards",
            "cql_filter": "severity = 'Severe'",
            "count": "1",
            "outputFormat": client.output_format,
        }
        assert sent.kwargs["max_bytes"] == 4_000_000

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "results_count, hits, expected",
        [
            # NOAA's GeoServer: results right, hits capped at maxFeatures.
            (43658, 2000, 43658),
            # GeoServer 2.26 on a GeoPackage store: count=0 said 0; take hits.
            (0, 50000, 50000),
            # Results request failed (e.g. one feature over the byte cap).
            (None, 2000, 2000),
            (None, None, None),
        ],
    )
    async def test_the_larger_of_two_counts_wins(self, results_count, hits, expected):
        """Every wrong count measured so far errs low, so neither is trusted
        alone and the larger answer is kept."""
        client = _capabilities_client()
        client._get_feature_response = (
            AsyncMock(side_effect=RuntimeError("400"))
            if results_count is None
            else AsyncMock(
                return_value=_json_response({"numberMatched": results_count})
            )
        )
        client._probe_hits = AsyncMock(return_value=hits)

        assert await client.count_features({"typenames": "ns:hazards"}) == expected

    @pytest.mark.asyncio
    async def test_a_refused_sort_reads_no_values(self):
        client = _capabilities_client()
        client._get_feature_response = AsyncMock(side_effect=RuntimeError("400"))

        assert await client.sorted_values("ns:hazards", "id", 50) is None

    @pytest.mark.asyncio
    async def test_sorted_values_fetch_only_the_property(self):
        client = _capabilities_client()
        client._get_feature_response = AsyncMock(
            return_value=_json_response({
                "features": [{"properties": {"warnid": v}} for v in ("a", "b")]
            })
        )

        assert await client.sorted_values("ns:hazards", "warnid", 50) == ["a", "b"]
        sent = client._get_feature_response.await_args.args[0]
        assert sent["propertyName"] == "warnid", "the probe must not fetch geometry"
        assert sent["sortBy"] == "warnid"


def _sorting_service(
    values_by_prop: dict, tail_by_prop: dict | None = None
) -> tuple[WFSQueryService, AsyncMock]:
    """A service whose probes read ``values_by_prop`` ascending, and
    ``tail_by_prop`` (default: the same values) descending."""
    tails = values_by_prop if tail_by_prop is None else tail_by_prop
    client = _capabilities_client()
    client.sorted_values = AsyncMock(
        side_effect=lambda _t, prop, _limit, descending=False, **_: (
            tails if descending else values_by_prop
        ).get(prop)
    )
    return WFSQueryService(client), client.sorted_values


def _ascending_probes(probe: AsyncMock) -> list[str]:
    return [c.args[1] for c in probe.await_args_list if not c.kwargs.get("descending")]


PROPERTIES = {
    "name": "xsd:string",
    "population": "xsd:int",
    "warnid": "xsd:string",
    "objectid": "xsd:int",
}


class TestASortIsOnlyUsedIfItIsStable:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "values, expected",
        [
            ([None, None, None], None),  # NOAA warnid: accepted, always null
            (["a", "a", "b"], None),  # NOAA cap_id: one alert, many zones
            ([{"a": 1}, {"b": 2}], None),  # unhashable: cannot be judged
            (["a", "b", "c"], "warnid"),
        ],
    )
    async def test_only_unique_leading_values_qualify(self, values, expected):
        """A sort the server accepts on a repeating property leaves ties in an
        arbitrary order, which is worse than the server's own paging order."""
        service, _ = _sorting_service({"objectid": [1, 1], "warnid": values})

        assert await service.resolve_sort_property("ns:hazards", PROPERTIES) == expected

    @pytest.mark.asyncio
    async def test_integers_are_probed_first_and_the_answer_cached(self):
        service, probe = _sorting_service({"objectid": [1, 1], "warnid": ["a", "b"]})

        first = await service.resolve_sort_property("ns:hazards", PROPERTIES)
        second = await service.resolve_sort_property("ns:hazards", PROPERTIES)

        assert first == second == "warnid"
        assert _ascending_probes(probe) == ["objectid", "warnid"]

    @pytest.mark.asyncio
    async def test_a_failed_probe_is_not_cached(self):
        """A transient failure must not pin the layer to best-effort ordering
        for the life of the process."""
        service, probe = _sorting_service({"objectid": None, "warnid": None})

        assert await service.resolve_sort_property("ns:hazards", PROPERTIES) is None
        await service.resolve_sort_property("ns:hazards", PROPERTIES)

        assert probe.await_count == 4

    @pytest.mark.asyncio
    async def test_concurrent_first_queries_probe_once(self):
        service, probe = _sorting_service({"objectid": [1, 2]})

        results = await asyncio.gather(*[
            service.resolve_sort_property("ns:hazards", PROPERTIES) for _ in range(5)
        ])

        assert results == ["objectid"] * 5
        assert probe.await_count == 2, "one ascending and one descending read"

    @pytest.mark.asyncio
    async def test_trailing_nulls_disqualify_a_property(self):
        """PostgreSQL sorts nulls last on an ascending sort, so the leading
        values look unique; the descending read sees the nulls."""
        service, _ = _sorting_service(
            {"objectid": [1, 2, 3], "warnid": ["a", "b"]},
            tail_by_prop={"objectid": [None, None, 3], "warnid": ["b", "a"]},
        )

        assert await service.resolve_sort_property("ns:hazards", PROPERTIES) == (
            "warnid"
        )

    @pytest.mark.asyncio
    async def test_repeats_at_the_top_disqualify_a_property(self):
        service, _ = _sorting_service(
            {"objectid": [1, 2, 3]}, tail_by_prop={"objectid": [9, 9, 8]}
        )

        assert await service.resolve_sort_property("ns:hazards", PROPERTIES) is None

    @pytest.mark.asyncio
    async def test_a_plain_integer_is_never_a_candidate(self):
        """A count or a code is rarely unique; only id-named properties are
        probed."""
        service, probe = _sorting_service({"population": [1, 2, 3]})

        assert await service.resolve_sort_property("ns:hazards", PROPERTIES) is None
        assert "population" not in _ascending_probes(probe)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "cls, version, suffix",
        [(WFS200Client, "2.0.0", "DESC"), (WFS110Client, "1.1.0", "D")],
    )
    async def test_the_descending_probe_uses_the_versions_syntax(
        self, cls, version, suffix
    ):
        client = _capabilities_client(cls, version)
        client._get_feature_response = AsyncMock(
            return_value=_json_response({"features": []})
        )

        await client.sorted_values("ns:hazards", "objectid", 50, descending=True)

        sent = client._get_feature_response.await_args.args[0]
        assert sent["sortBy"] == f"objectid {suffix}"


class TestASlowLayerDoesNotBlockAnother:
    @pytest.mark.asyncio
    async def test_layer_b_resolves_while_layer_a_is_still_probing(self):
        client = _capabilities_client()
        b_done = asyncio.Event()

        async def sorted_values(typename, prop, limit, **_):
            if typename == "ns:a":
                await b_done.wait()
            return list(range(limit))

        client.sorted_values = sorted_values
        service = WFSQueryService(client)

        slow = asyncio.create_task(service.resolve_sort_property("ns:a", PROPERTIES))
        fast = await asyncio.wait_for(
            service.resolve_sort_property("ns:b", PROPERTIES), timeout=2
        )
        b_done.set()

        assert fast == "objectid"
        assert await slow == "objectid"


class TestConcurrentContinuationsOfOneDataset:
    """Two calls with one cursor (a retry after a timeout) must not both
    append, and a failing one must not roll back the other's rows."""

    @pytest.mark.asyncio
    async def test_the_second_call_with_the_same_cursor_is_stale(self, storage):
        tool, _ = _tool(storage, FakeServer(60))
        cursor = _status(await _call(tool, "tc-1"))["cursor"]

        results = await asyncio.gather(
            _call(tool, "tc-2", cursor=cursor),
            _call(tool, "tc-3", cursor=cursor),
            return_exceptions=True,
        )

        errors = [r for r in results if isinstance(r, Exception)]
        assert len(errors) == 1
        assert isinstance(errors[0], McpError)
        assert "stale" in errors[0].error.message
        assert len(_object_ids(storage)) == 50

    @pytest.mark.asyncio
    async def test_a_failing_continuation_keeps_another_calls_rows(self, storage):
        """Unserialized, both calls open at the same snapshot; the one that
        succeeds commits, and the failing one's rollback to that snapshot
        removes the committed rows."""
        server = FakeServer(60)
        tool, _ = _tool(storage, server, page_size=2)
        cursor = _status(await _call(tool, "tc-1"))["cursor"]
        server.fail_once_from_start = 47

        results = await asyncio.gather(
            _call(tool, "tc-2", cursor=cursor),
            _call(tool, "tc-3", cursor=cursor),
            return_exceptions=True,
        )

        assert sum(isinstance(r, McpError) for r in results) == 1, results
        assert _object_ids(storage) == list(range(50)), (
            "a failed continuation rolled back rows another call committed"
        )


class TestANonPagingServerIssuesNoCursor:
    @pytest.mark.asyncio
    async def test_wfs_100_caps_without_a_cursor(self, storage):
        server = FakeServer(60)
        tool, client = _tool(storage, server, client_cls=WFS100Client)

        status = _status(await _call(tool, "tc-1"))

        assert status["status"] == "partial"
        assert "cursor" not in status
        assert len(server.requests) == 1

    @pytest.mark.asyncio
    async def test_an_offset_on_a_non_paging_server_is_refused(self):
        client = _capabilities_client(WFS100Client, "1.0.0")
        client.fetch_json = FakeServer(60).fetch_json

        with pytest.raises(PagingNotSupportedError):
            async for _ in WFSQueryService(client).retrieve_pages(
                typename="ns:hazards", max_features=10, start_offset=10
            ):
                pass


class TestTheToolTakesTheArgumentTheGatewayChecks:
    def test_the_continuation_argument_is_named_as_xylem_expects(self, storage):
        """Xylem refuses an unwritable continuation before dispatch by looking
        for this argument by name; a renamed parameter would bypass it."""
        tool, _ = _tool(storage, FakeServer(1))
        mcp = FastMCP("schema-probe")
        mcp.add_tool(tool, name="probe")

        params = mcp._tool_manager.get_tool("probe").parameters["properties"]

        assert INGEST_CURSOR_ARG in params


class TestASearchModeCursorIsFollowedWithoutATypename:
    """GetFeatures takes its layer as an argument; the hint tells the agent to
    pass only the cursor, so the cursor must supply the layer."""

    @pytest.mark.asyncio
    async def test_a_cursor_alone_continues_to_complete(self, storage):
        tool, _ = _tool(storage, FakeServer(60), mode="search")

        status = _status(await _call(tool, "tc-1", typename="ns:hazards"))
        while status["status"] == "partial":
            status = _status(
                await _call(tool, "tc-next", cursor=status["cursor"], typename=None)
            )

        assert (status["status"], status["total_rows"]) == ("complete", 60)
        assert _object_ids(storage) == list(range(60))

    @pytest.mark.asyncio
    async def test_a_cursor_with_another_typename_is_refused(self, storage):
        tool, _ = _tool(storage, FakeServer(60), mode="search")
        cursor = _status(await _call(tool, "tc-1", typename="ns:hazards"))["cursor"]

        with pytest.raises(McpError) as exc:
            await _call(tool, "tc-2", cursor=cursor, typename="ns:other")

        assert "different tool" in exc.value.error.message

    @pytest.mark.asyncio
    async def test_neither_a_typename_nor_a_cursor_is_refused(self, storage):
        tool, _ = _tool(storage, FakeServer(60), mode="search")

        with pytest.raises(McpError) as exc:
            await _call(tool, "tc-1", typename=None)

        assert "typename is required" in exc.value.error.message


def _unsortable(client) -> None:
    """No id-named property probes unique, as on NOAA hazards: server order."""
    client.sorted_values = AsyncMock(return_value=["same"] * 50)


class TestAContinuationOverAChangedSourceStops:
    """A live feed (NOAA hazards) deletes and appends rows every minute or
    two. Offset paging over it skips the rows that slid back past the offset,
    whatever the sort, so each page is checked against the feature the
    previous one ended on and paging stops, rather than skip or repeat rows,
    when it moved."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("sortable", [True, False], ids=["sorted", "unsorted"])
    async def test_rows_removed_between_calls_refuse_the_resume(
        self, storage, sortable
    ):
        server = FakeServer(60)
        tool, client = _tool(storage, server)
        if not sortable:
            _unsortable(client)
        first = _status(await _call(tool, "tc-1"))
        held = _object_ids(storage)
        server.drop_head(10, sort_by="objectid" if sortable else None)

        second = await _call(tool, "tc-2", cursor=first["cursor"])
        status = _status(second)

        assert (status["status"], status["reason"]) == ("partial", "source_changed")
        assert (status["rows"], status["total_rows"]) == (0, 25)
        assert "cursor" not in status
        assert "data changed while it was being read" in second[0].text
        assert _object_ids(storage) == held, (
            "a resume over a changed source must not append skipped-past rows"
        )

    @pytest.mark.asyncio
    async def test_the_unchecked_resume_would_have_skipped_rows(self, storage):
        """The bug itself: without the check, offset 25 of the shrunken layer
        is 10 rows further on, so rows 25-34 are never fetched."""
        server = FakeServer(60)
        before = await server.fetch_json({"startIndex": "25", "count": "5"})
        server.drop_head(10)
        after = await server.fetch_json({"startIndex": "25", "count": "5"})

        def objectids(page: dict) -> list[int]:
            return [f["properties"]["objectid"] for f in page["features"]]

        assert objectids(before) == [34, 33, 32, 31, 30]
        assert objectids(after) == [24, 23, 22, 21, 20]

    @pytest.mark.asyncio
    async def test_a_change_mid_call_keeps_the_consistent_prefix(self, storage):
        """Rows removed between two pages of one call: the call keeps the
        pages read before the change and ends without a cursor."""
        server = FakeServer(60)
        tool, client = _tool(storage, server, page_size=10)
        _unsortable(client)
        server.before_request = lambda n: server.drop_head(5) if n == 3 else None

        status = _status(await _call(tool, "tc-1"))

        assert (status["status"], status["reason"]) == ("partial", "source_changed")
        assert "cursor" not in status
        # Pages of 10 and 9 (the second requested one early) before the change.
        assert _object_ids(storage) == list(range(41, 60)), (
            "rows read before the change must be kept, unrepeated, in order"
        )

    @pytest.mark.asyncio
    async def test_a_reshuffled_order_is_caught_too(self, storage):
        """A server whose default order differs between requests is caught by
        the same check: the anchor is not where the previous page left it."""
        server = FakeServer(60)
        tool, client = _tool(storage, server)
        _unsortable(client)
        first = _status(await _call(tool, "tc-1"))
        server.features = list(reversed(server.features))

        status = _status(await _call(tool, "tc-2", cursor=first["cursor"]))

        assert status["reason"] == "source_changed"
        assert len(_object_ids(storage)) == 25

    @pytest.mark.asyncio
    async def test_an_unchanged_source_resumes_to_complete(self, storage):
        server = FakeServer(60)
        tool, client = _tool(storage, server, page_size=10)
        _unsortable(client)

        status = _status(await _call(tool, "tc-1"))
        while status["status"] == "partial":
            assert status["ordering"] == "best_effort"
            status = _status(await _call(tool, "tc-n", cursor=status["cursor"]))

        assert (status["status"], status["total_rows"]) == ("complete", 60)
        assert _object_ids(storage) == list(range(60))
        anchored = [r for r in server.requests if r.get("startIndex", "0") != "0"]
        assert anchored and all(int(r["count"]) >= 2 for r in anchored)

    @pytest.mark.asyncio
    async def test_a_cursor_without_an_anchor_or_a_sort_is_refused(self, storage):
        """A cursor issued before anchors, on an unsorted layer, cannot be
        checked, so it is refused rather than trusted."""
        server = FakeServer(60)
        tool, client = _tool(storage, server)
        _unsortable(client)
        cursor = IngestCursor.decode(_status(await _call(tool, "tc-1"))["cursor"])
        legacy = cursor.model_copy(update={"anchor": None}).encode()

        with pytest.raises(McpError) as exc:
            await _call(tool, "tc-2", cursor=legacy)

        assert exc.value.error.data["error_code"] == ErrorCode.VALIDATION_ERROR
        assert "cannot be continued safely" in exc.value.error.message

    @pytest.mark.asyncio
    async def test_features_without_ids_on_an_unsorted_layer_get_no_cursor(
        self, storage
    ):
        server = FakeServer(60)
        for feature in server.features:
            del feature["id"]
        tool, client = _tool(storage, server)
        _unsortable(client)

        status = _status(await _call(tool, "tc-1"))

        assert (status["status"], status["total_rows"]) == ("partial", 25)
        assert "cursor" not in status


class TestEveryPageIsReadInOneOrder:
    @pytest.mark.asyncio
    async def test_the_first_page_carries_start_index_too(self, storage):
        """NOAA answers ``count=5`` in table order (761377273, 761390029, …)
        and ``count=5&startIndex=0`` in key order (761373170, 761373171, …).
        A first page sent without startIndex was read in the one order and
        every later page in the other, repeating and skipping rows."""
        server = FakeServer(60)
        server.heap_order = list(range(0, 60, 2)) + list(range(1, 60, 2))
        tool, client = _tool(storage, server, page_size=10)
        _unsortable(client)

        status = _status(await _call(tool, "tc-1"))
        while status["status"] == "partial":
            status = _status(await _call(tool, "tc-n", cursor=status["cursor"]))

        assert status["status"] == "complete"
        assert _object_ids(storage) == list(range(60))
        assert all("startIndex" in r for r in server.requests)
