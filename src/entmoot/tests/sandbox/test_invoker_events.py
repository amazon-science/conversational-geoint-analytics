"""SDK tool calls surface as typed events on the response stream.

The chat agent does its real work inside ``execute_python`` via the
SDKToolInvoker, so those calls are invisible to Strands (which only sees the
outer execute_python tool). When a publish sink is wired, each SDK call must
emit a ToolCallEvent before and a ToolReturnEvent (compact result) after —
published from the sandbox thread onto the owning loop via
run_coroutine_threadsafe (the same bridge used for the gateway call).
"""

from __future__ import annotations

import asyncio
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    _CAPABILITY_TOOL_GROUP,
    _COMPACT_ARG_MAX,
    _DATA_SOURCE_TOOL_GROUP,
    SDKToolInvoker,
    _compact_log_args,
    _compact_result,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.ui import UIActionRejected, UINamespace
from fangorn.heartwood.models import (
    PaginatedResponse,
    ServerRegistration,
    ToolContent,
    ToolDefinition,
    ToolInvocationResult,
    ToolSearchResult,
)
from fangorn.heartwood.streaming.events import (
    StatusEvent,
    ToolCallEvent,
    ToolReturnEvent,
    UIActionEvent,
)


class _RunningLoop:
    """A real event loop running in a background thread for the invoker."""

    def __enter__(self) -> asyncio.AbstractEventLoop:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        return self._loop

    def __exit__(self, *exc) -> None:
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        self._loop.close()


def _result(**kw) -> ToolInvocationResult:
    kw.setdefault("content", [ToolContent.from_text("ok")])
    kw.setdefault("is_error", False)
    return ToolInvocationResult(**kw)


class TestSDKCallEvents:
    def test_emits_toolcall_then_toolreturn(self):
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(
            return_value=_result(
                artifact={"id": "cedar-1", "title": "Wildfires", "rows": 412}
            )
        )
        published: list = []

        async def publish(event):
            published.append(event)

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(
                gateway=gateway, loop=loop, publish=publish, response_id="resp-1"
            )
            inv.invoke("roots-platform-analytics_RunSQLQuery", {"sql": "SELECT 1"})

        kinds = [type(e) for e in published]
        assert kinds == [ToolCallEvent, ToolReturnEvent]
        call, ret = published
        assert call.tool_name == "roots-platform-analytics_RunSQLQuery"
        assert call.tool_args == {"sql": "SELECT 1"}
        assert call.tool_id == ret.tool_id  # correlated
        assert call.response_id == "resp-1"

    def test_large_string_arg_is_elided_on_stream(self):
        """A big arg value (e.g. workspace.save's base64 parquet) must NOT ride
        the SSE stream verbatim — it would flood the client and re-enter context.
        The ToolCall event carries a short marker; the gateway still gets the
        real payload (asserted via the recorded invoke arguments)."""
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(return_value=_result())
        published: list = []

        async def publish(event):
            published.append(event)

        big = "A" * (_COMPACT_ARG_MAX + 500)
        with _RunningLoop() as loop:
            inv = SDKToolInvoker(
                gateway=gateway, loop=loop, publish=publish, response_id="resp-1"
            )
            inv.invoke(
                "roots-platform-analytics_SaveDataset",
                {"data": big, "result_name": "x"},
            )

        call = published[0]
        assert isinstance(call, ToolCallEvent)
        # Big value elided on the wire; small sibling arg preserved.
        assert call.tool_args["data"] == f"<{len(big)} chars elided>"
        assert call.tool_args["result_name"] == "x"
        # The gateway received the REAL payload, not the elided marker.
        sent_args = gateway.invoke_tool.await_args.kwargs["arguments"]
        assert sent_args["data"] == big

    def test_large_string_arg_is_elided_in_call_log(self):
        """The call log is drained to derive lineage and output references, so a
        workspace.save base64 payload must NOT bloat it — the recorded args are
        compacted while the gateway still gets the real payload. No publish sink
        here, so this proves the log sink is compacted independently of the
        stream sink."""
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(return_value=_result())

        big = "A" * (_COMPACT_ARG_MAX + 500)
        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)
            inv.invoke(
                "roots-platform-analytics_SaveDataset",
                {"data": big, "result_name": "x"},
            )
            logged = inv.drain_call_log()

        assert len(logged) == 1
        assert logged[0].arguments["data"] == f"<{len(big)} chars elided>"
        assert logged[0].arguments["result_name"] == "x"
        # The gateway still received the real payload.
        assert gateway.invoke_tool.await_args.kwargs["arguments"]["data"] == big

    def test_compact_log_args_passes_small_values_through(self):
        args = {"sql": "SELECT 1", "limit": 10, "flag": True}
        assert _compact_log_args(args) == args

    def test_dataset_ref_args_are_reduced_to_identifying_fields(self):
        """Passing a handle serializes the whole ref — schema, extent, format.

        Recorded verbatim, a two-line `analytics.sql` fills the trace with
        hundreds of lines of metadata the gateway re-resolves from the id anyway.
        The recorded copy keeps only what a reader (or the SEADS extractor) uses;
        the gateway still gets the full ref.
        """
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(return_value=_result())
        published: list = []

        async def publish(event):
            published.append(event)

        ref = {
            "id": "cedar-1",
            "title": "Marine forecasts",
            "table_name": "marinebeachforecastsummary",
            "structure": "structured",
            "mime_type": "application/vnd.apache.parquet",
            "table_format": "iceberg",
            "workspace_id": "ws-1",
            "columns": [{"name": f"c{i}", "type": "string"} for i in range(24)],
            "dimensions": {"spatial": {"crs": "EPSG:4326"}},
        }
        with _RunningLoop() as loop:
            inv = SDKToolInvoker(
                gateway=gateway, loop=loop, publish=publish, response_id="resp-1"
            )
            inv.invoke(
                "roots-platform-analytics_RunSQLQuery",
                {"datasets": [ref], "sql_query": "SELECT 1"},
            )
            logged = inv.drain_call_log()

        compact = {
            "id": "cedar-1",
            "title": "Marine forecasts",
            "table_name": "marinebeachforecastsummary",
        }
        assert published[0].tool_args["datasets"] == [compact]
        assert published[0].tool_args["sql_query"] == "SELECT 1"
        assert logged[0].arguments["datasets"] == [compact]
        # The gateway received the REAL ref — the columns/dimensions still flow.
        assert gateway.invoke_tool.await_args.kwargs["arguments"]["datasets"] == [ref]

    def test_bare_id_and_non_ref_dict_args_pass_through(self):
        """Only workspace-object-shaped dicts are reduced.

        A ref given as a bare id string, and an unrelated dict argument that
        happens to carry an ``id``, must reach the record untouched.
        """
        condition = {"id": "cond-1", "field": "mag", "operator": ">", "value": 4}
        args = {"dataset": "cedar-1", "conditions": [condition]}
        assert _compact_log_args(args) == args

    def test_parent_tool_id_stamped_as_source(self):
        """When execute_python sets the parent step id, emitted events carry
        it as ``source`` so clients can nest SDK calls under the step."""
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(return_value=_result())
        published: list = []

        async def publish(event):
            published.append(event)

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(
                gateway=gateway, loop=loop, publish=publish, response_id="resp-1"
            )
            inv.set_parent_tool_id("tooluse_ABC123")
            inv.invoke("roots-platform-analytics_RunSQLQuery", {"sql": "SELECT 1"})
            inv.set_parent_tool_id(None)
            inv.invoke("roots-platform-analytics_PreviewDataset", {"dataset": "x"})

        assert len(published) == 4
        nested_call, nested_ret, bare_call, bare_ret = published
        assert nested_call.source == "tooluse_ABC123"
        assert nested_ret.source == "tooluse_ABC123"
        # After the step clears the parent, events revert to unparented.
        assert bare_call.source is None
        assert bare_ret.source is None

    def test_no_sink_emits_nothing(self):
        """Without a publish sink (how spawned workers are built), no events are
        produced and the call still returns normally."""
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(return_value=_result())
        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)  # no publish
            out = inv.invoke("roots-platform-analytics_RunSQLQuery", {})
        assert out == {"text": "ok"}  # normal return, no crash

    def test_publish_status_emits_a_processing_status_event(self):
        """A long SDK poll (training/deploy) surfaces progress as a StatusEvent
        so the UI shows a live line instead of a silent spinner."""
        gateway = MagicMock()
        published: list = []

        async def publish(event):
            published.append(event)

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(
                gateway=gateway, loop=loop, publish=publish, response_id="resp-1"
            )
            inv.publish_status("Training xgboost model — 20s elapsed")

        assert len(published) == 1
        evt = published[0]
        assert isinstance(evt, StatusEvent)
        assert evt.status == "processing"
        assert evt.response_id == "resp-1"
        assert "Training" in evt.message

    def test_publish_status_is_noop_without_sink(self):
        gateway = MagicMock()
        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)  # no publish
            inv.publish_status("should vanish")  # must not raise

    def test_toolreturn_result_is_compact(self):
        """The return event must carry a compact ref, never row data."""
        big_rows = [{"a": i} for i in range(500)]
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(
            return_value=_result(
                artifact={
                    "id": "cedar-9",
                    "title": "Big",
                    "rows": 500,
                    "data": big_rows,
                }
            )
        )
        published: list = []

        async def publish(event):
            published.append(event)

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(
                gateway=gateway, loop=loop, publish=publish, response_id="r"
            )
            inv.invoke("roots-platform-analytics_RunSQLQuery", {})

        ret = published[1]
        assert isinstance(ret, ToolReturnEvent)
        assert "data" not in ret.result  # no row payload on the wire
        assert ret.result.get("id") == "cedar-9"
        assert ret.result.get("rows") == 500

    def test_publish_failure_does_not_break_call(self):
        """Event surfacing is best-effort — a failing sink must not fail the
        tool call."""
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(return_value=_result())

        async def bad_publish(event):
            raise RuntimeError("stream gone")

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(
                gateway=gateway, loop=loop, publish=bad_publish, response_id="r"
            )
            out = inv.invoke(
                "roots-platform-analytics_RunSQLQuery", {}
            )  # must not raise
        assert out == {"text": "ok"}

    def test_validated_ui_event_follows_tool_return(self):
        """The browser effect must follow Xylem's validation round trip."""
        report = (
            "UI action request processed: 1 requested, 0 rejected.\n"
            "1. set_active_dataset — UI action requested."
        )
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(
            return_value=_result(content=[ToolContent.from_text(report)])
        )
        published: list = []

        async def publish(event):
            published.append(event)

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(
                gateway=gateway, loop=loop, publish=publish, response_id="resp-ui"
            )
            inv.set_parent_tool_id("execute-1")
            UINamespace(inv).show({"id": "dataset-real"}, fit=False)

        assert [type(event) for event in published] == [
            ToolCallEvent,
            ToolReturnEvent,
            UIActionEvent,
        ]
        ui_event = published[-1]
        assert ui_event.action == "set_active_dataset"
        assert ui_event.params == {"dataset_id": "dataset-real"}
        assert ui_event.source == "execute-1"
        assert inv.has_surfaced_dataset is True

    def test_rejected_ui_action_never_emits_or_marks_surfaced(self):
        report = (
            "UI action request processed: 0 requested, 1 rejected.\n"
            "1. set_active_dataset — REJECTED: dataset was not found."
        )
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(
            return_value=_result(content=[ToolContent.from_text(report)])
        )
        published: list = []

        async def publish(event):
            published.append(event)

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(
                gateway=gateway, loop=loop, publish=publish, response_id="resp-ui"
            )
            # A fully-rejected request raises so the model cannot narrate it as
            # a success; the ToolCall/ToolReturn pair describing the round trip
            # is still published, and no UIActionEvent is.
            with pytest.raises(UIActionRejected):
                UINamespace(inv).show({"id": "invented-id"}, fit=False)

        assert [type(event) for event in published] == [
            ToolCallEvent,
            ToolReturnEvent,
        ]
        assert inv.has_surfaced_dataset is False


class TestCompactResult:
    def test_dataset_dict_reduced_to_ref_fields(self):
        out = _compact_result(
            {"id": "cedar-1", "title": "X", "rows": 10, "data": [1, 2, 3]}, None
        )
        assert out == {"id": "cedar-1", "title": "X", "rows": 10}

    def test_mime_type_survives_for_artifact_returns(self):
        """mime_type must ride the compact result — the client keys the
        artifact renderer off it for CreateArtifact returns."""
        out = _compact_result(
            {
                "id": "art-1",
                "title": "Report",
                "mime_type": "text/html",
                "structure": "unstructured",
                "content": "<h1>huge body</h1>" * 500,
            },
            None,
        )
        assert out == {
            "id": "art-1",
            "title": "Report",
            "mime_type": "text/html",
            "structure": "unstructured",
        }

    def test_text_dict_truncated(self):
        out = _compact_result({"text": "y" * 1000}, None)
        assert len(out["text"]) == 280

    def test_list_becomes_count(self):
        assert _compact_result([1, 2, 3, 4], None) == {"count": 4}

    def test_datastore_ref_used_when_no_id(self):
        out = _compact_result({"text": "hi"}, "cedar-ref")
        assert out == {"text": "hi"}  # text takes precedence
        out2 = _compact_result({}, "cedar-ref")
        assert out2 == {"id": "cedar-ref"}


def _search_result(name, server_id, tool_group):
    """A ToolSearchResult with a server carrying the given tool_group."""
    return ToolSearchResult(
        tool=ToolDefinition(name=name, server_id=server_id, description=f"{name} src"),
        server=ServerRegistration(
            id=server_id,
            name=server_id,
            endpoint=f"http://{server_id}:8000/mcp",
            transport="streamable-http",
            tool_group=tool_group,
        ),
        relevance_score=1.0,
    )


class TestListSources:
    """list_sources enumerates only data-layers tools (the honest discriminator).

    Verified against the live registry: open_world_hint is True for nearly every
    tool, so only server.tool_group == 'data-layers' separates external data
    sources from in-platform operations.
    """

    def test_keeps_only_data_layers_servers(self):
        gateway = MagicMock()
        gateway.enumerate_tools = AsyncMock(
            return_value=[
                _search_result(
                    "USGSSeismicDatav1",
                    "roots-geospatial-esri-1",
                    _DATA_SOURCE_TOOL_GROUP,
                ),
                # An operation server leaks through the "global OR group" filter;
                # it must be dropped by the client-side tool_group check.
                _search_result("RunSQLQuery", "roots-platform-analytics", None),
            ]
        )

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)
            sources = inv.list_sources()

        names = [r.tool.name for r in sources]
        assert names == ["USGSSeismicDatav1"]

    def test_empty_when_no_data_layers(self):
        gateway = MagicMock()
        gateway.enumerate_tools = AsyncMock(
            return_value=[
                _search_result("RunSQLQuery", "roots-platform-analytics", None)
            ]
        )

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)
            assert inv.list_sources() == []

    def test_uses_enumerate_not_search(self):
        """The default discovery path must NOT ride the ranked search API.

        Regression guard for the paginate-then-filter truncation bug: list_sources
        calls the gateway's plain ``enumerate_tools`` (no query/limit/cursor), not
        ``search_tools``. Riding search re-introduced silent catalogue truncation
        once unauthorized tools crowded the early pages.
        """
        gateway = MagicMock()
        gateway.enumerate_tools = AsyncMock(
            return_value=[
                _search_result("A", "roots-geospatial-esri-1", _DATA_SOURCE_TOOL_GROUP),
                _search_result("B", "roots-geospatial-esri-2", _DATA_SOURCE_TOOL_GROUP),
            ]
        )
        # search_tools must never be called by the default discovery path.
        gateway.search_tools = AsyncMock(side_effect=AssertionError("used search"))

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)
            sources = inv.list_sources()

        assert {r.tool.name for r in sources} == {"A", "B"}
        gateway.enumerate_tools.assert_awaited_once()
        # Enumeration passes NO limit/cursor — it returns the whole scoped set.
        _, kwargs = gateway.enumerate_tools.await_args
        assert "limit" not in kwargs and "cursor" not in kwargs
        assert kwargs.get("tool_group") == _DATA_SOURCE_TOOL_GROUP


class TestSearchGroup:
    """search_group is the RANKED search sibling of enumeration (backs search()).

    Unlike list_sources, this deliberately rides the gateway's search_tools —
    the ranked full-text/semantic query that closes the lexical gap dir() leans
    on the LLM to bridge — and re-filters to the exact tool_group.
    """

    def test_rides_search_tools_with_query_and_group(self):
        gateway = MagicMock()
        gateway.search_tools_page = AsyncMock(
            return_value=PaginatedResponse[ToolSearchResult](
                items=[
                    _search_result(
                        "USGSSeismicDatav1",
                        "roots-geospatial-esri-1",
                        _DATA_SOURCE_TOOL_GROUP,
                    ),
                ],
                has_more=True,
            )
        )
        # enumerate_tools must NOT be used by the search path.
        gateway.enumerate_tools = AsyncMock(
            side_effect=AssertionError("used enumerate")
        )

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)
            hits = inv.search_group("earthquake", _DATA_SOURCE_TOOL_GROUP, limit=5)

        assert [r.tool.name for r in hits] == ["USGSSeismicDatav1"]
        gateway.search_tools_page.assert_awaited_once()
        _, kwargs = gateway.search_tools_page.await_args
        assert kwargs.get("query") == "earthquake"
        assert kwargs.get("tool_group") == _DATA_SOURCE_TOOL_GROUP
        assert kwargs.get("limit") == 5

    def test_page_keeps_has_more_from_the_gateway(self):
        gateway = MagicMock()
        gateway.search_tools_page = AsyncMock(
            return_value=PaginatedResponse[ToolSearchResult](
                items=[
                    _search_result(
                        "A", "roots-geospatial-esri-1", _DATA_SOURCE_TOOL_GROUP
                    )
                ],
                has_more=True,
            )
        )

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)
            page = inv.search_group_page("q", _DATA_SOURCE_TOOL_GROUP, limit=1)

        assert page.has_more is True
        assert [r.tool.name for r in page.items] == ["A"]

    def test_refilters_group_leakage(self):
        """The 'global (NULL) OR group' gateway filter can leak a NULL-group
        server; search_group drops it client-side like enumeration does."""
        gateway = MagicMock()
        gateway.search_tools_page = AsyncMock(
            return_value=PaginatedResponse[ToolSearchResult](
                items=[
                    _search_result(
                        "A", "roots-geospatial-esri-1", _DATA_SOURCE_TOOL_GROUP
                    ),
                    _search_result("RunSQLQuery", "roots-platform-analytics", None),
                ]
            )
        )

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)
            hits = inv.search_group("anything", _DATA_SOURCE_TOOL_GROUP)

        assert {r.tool.name for r in hits} == {"A"}


class TestListUnavailableServers:
    """The invoker's note on down servers must never break discovery."""

    def test_passes_servers_through(self):
        down = _search_result(
            "A", "roots-geospatial-esri-1", _DATA_SOURCE_TOOL_GROUP
        ).server
        gateway = MagicMock()
        gateway.list_unavailable_servers = AsyncMock(return_value=[down])

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)
            found = inv.list_unavailable_servers(_DATA_SOURCE_TOOL_GROUP)

        assert found == [down]
        gateway.list_unavailable_servers.assert_awaited_once_with(
            tool_group=_DATA_SOURCE_TOOL_GROUP
        )

    def test_drops_ungrouped_servers(self):
        """The gateway returns "this group OR ungrouped"; only this group is named."""
        grouped = _search_result(
            "A", "roots-geospatial-esri-1", _DATA_SOURCE_TOOL_GROUP
        ).server
        ungrouped = _search_result("Q", "roots-mlops-training", None).server
        gateway = MagicMock()
        gateway.list_unavailable_servers = AsyncMock(return_value=[grouped, ungrouped])

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)
            found = inv.list_unavailable_servers(_DATA_SOURCE_TOOL_GROUP)

        assert found == [grouped]

    def test_a_gateway_error_yields_no_servers(self):
        """An older Xylem answers 404 for the new endpoint; discovery goes on."""
        gateway = MagicMock()
        gateway.list_unavailable_servers = AsyncMock(side_effect=RuntimeError("404"))

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)
            assert inv.list_unavailable_servers(_DATA_SOURCE_TOOL_GROUP) == []

    def test_a_refused_bridge_still_raises(self):
        gateway = MagicMock()
        gateway.list_unavailable_servers = AsyncMock()

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)

            async def _on_loop():
                try:
                    inv.list_unavailable_servers(_DATA_SOURCE_TOOL_GROUP)
                except BaseException as exc:  # noqa: BLE001
                    return exc

            err = asyncio.run_coroutine_threadsafe(_on_loop(), loop).result(10)

        # Called from the loop thread, the guard refuses rather than the note
        # swallowing it into an empty list.
        assert isinstance(err, RuntimeError)


class TestListCapabilitiesExcludesManagementTools:
    """The capabilities server's own management tools carry the capabilities
    tool_group at the server level, so a plain group enumeration sweeps them in.
    They are NOT capabilities — surfacing them would pollute dir(capabilities)
    and let the resolver land capabilities.delete on DeleteCapability, a
    destructive verb reachable from chat. They must be filtered out.
    """

    def test_management_tools_dropped_from_enumeration(self):
        gateway = MagicMock()
        gateway.enumerate_tools = AsyncMock(
            return_value=[
                _search_result(
                    "wildfire_risk", "roots-mlops-capabilities", _CAPABILITY_TOOL_GROUP
                ),
                _search_result(
                    "RegisterCapability",
                    "roots-mlops-capabilities",
                    _CAPABILITY_TOOL_GROUP,
                ),
                _search_result(
                    "DeleteCapability",
                    "roots-mlops-capabilities",
                    _CAPABILITY_TOOL_GROUP,
                ),
                _search_result(
                    "ListCapabilities",
                    "roots-mlops-capabilities",
                    _CAPABILITY_TOOL_GROUP,
                ),
                _search_result(
                    "ListCapabilityVersions",
                    "roots-mlops-capabilities",
                    _CAPABILITY_TOOL_GROUP,
                ),
                _search_result(
                    "DeleteEndpoint", "roots-mlops-capabilities", _CAPABILITY_TOOL_GROUP
                ),
                _search_result(
                    "EvaluateCapabilityVersion",
                    "roots-mlops-capabilities",
                    _CAPABILITY_TOOL_GROUP,
                ),
                _search_result(
                    "PublishCapabilityVersion",
                    "roots-mlops-capabilities",
                    _CAPABILITY_TOOL_GROUP,
                ),
            ]
        )

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)
            caps = inv.list_capabilities()

        # Only the real deployed model survives — never the authoring verbs.
        assert {r.tool.name for r in caps} == {"wildfire_risk"}

    def test_management_tools_dropped_from_search(self):
        gateway = MagicMock()
        gateway.search_tools_page = AsyncMock(
            return_value=PaginatedResponse[ToolSearchResult](
                items=[
                    _search_result(
                        "wildfire_risk",
                        "roots-mlops-capabilities",
                        _CAPABILITY_TOOL_GROUP,
                    ),
                    _search_result(
                        "DeleteCapability",
                        "roots-mlops-capabilities",
                        _CAPABILITY_TOOL_GROUP,
                    ),
                ]
            )
        )

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)
            hits = inv.search_group("delete", _CAPABILITY_TOOL_GROUP)

        assert {r.tool.name for r in hits} == {"wildfire_risk"}

    def test_management_tools_kept_for_other_groups(self):
        """The exclusion is capabilities-group-specific: a data-layers tool that
        happens to share a management name is NOT dropped (defensive — names
        collide only within the capabilities server in practice)."""
        gateway = MagicMock()
        gateway.enumerate_tools = AsyncMock(
            return_value=[
                _search_result(
                    "DeleteCapability",
                    "roots-geospatial-esri-1",
                    _DATA_SOURCE_TOOL_GROUP,
                ),
            ]
        )

        with _RunningLoop() as loop:
            inv = SDKToolInvoker(gateway=gateway, loop=loop)
            sources = inv.list_sources()

        assert {r.tool.name for r in sources} == {"DeleteCapability"}
