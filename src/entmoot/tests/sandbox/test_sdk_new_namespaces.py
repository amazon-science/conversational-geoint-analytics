"""Tests for the tools and spatial SDK namespaces.

Covers the generic tool bridge (``tools.call``), a sample of the spatial
pipeline wrappers, and ``SDKToolInvoker.describe`` (kept for the invoke
self-heal path — it surfaces a tool's schema when a call fails validation).
"""

from __future__ import annotations

import asyncio
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.entmoot.infrastructure.sandbox.sdk import workspace
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SDK_TOOL_ERROR,
    SDK_TOOL_FAILED,
    SDK_TOOL_TIMED_OUT,
    SDKToolError,
    SDKToolInvoker,
    format_sdk_tool_failure,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.spatial import SpatialNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.tools import ToolsNamespace
from fangorn.entmoot.infrastructure.sandbox.sdk.workspace import WorkspaceNamespace
from fangorn.heartwood.exceptions import ErrorCode, FangornError
from fangorn.heartwood.models import (
    ServerRegistration,
    ToolContent,
    ToolDefinition,
    ToolInvocationResult,
    ToolSearchResult,
    TransportType,
)


@pytest.fixture()
def invoker():
    mock = MagicMock()
    mock.invoke = MagicMock(return_value={"status": "ok"})
    mock.coerce_ref = MagicMock(side_effect=lambda v: v)
    mock.describe = MagicMock(
        return_value={
            "qualified_name": "roots-platform-analytics_RunSQLQuery",
            "description": "Run a SQL query.",
            "input_schema": {"type": "object", "properties": {"sql_query": {}}},
        }
    )
    return mock


class TestToolsNamespace:
    def test_call_passes_qualified_name_and_kwargs(self, invoker):
        tools = ToolsNamespace(invoker)
        tools.call(
            "roots-platform-analytics_RunSQLQuery", sql_query="SELECT 1", limit=10
        )
        invoker.invoke.assert_called_once_with(
            "roots-platform-analytics_RunSQLQuery",
            {"sql_query": "SELECT 1", "limit": 10},
        )

    def test_call_with_no_args_passes_empty_dict(self, invoker):
        tools = ToolsNamespace(invoker)
        tools.call("roots-platform-analytics_SummarizeDataset")
        invoker.invoke.assert_called_once_with(
            "roots-platform-analytics_SummarizeDataset", {}
        )


class TestWorkspaceNamespace:
    """workspace.datasets() must paginate so dataset accumulation can't flood
    the agent's context — it passes an explicit limit, not an unbounded {}."""

    def test_datasets_defaults_are_bounded(self, invoker):
        ws = WorkspaceNamespace(invoker)
        ws.datasets()
        invoker.invoke.assert_called_once_with(
            "xylem-workspace_ListWorkspaceDatasets",
            {"limit": 20, "offset": 0},
        )

    def test_datasets_forwards_pagination(self, invoker):
        ws = WorkspaceNamespace(invoker)
        ws.datasets(limit=50, offset=100)
        invoker.invoke.assert_called_once_with(
            "xylem-workspace_ListWorkspaceDatasets",
            {"limit": 50, "offset": 100},
        )

    def test_datasets_returns_iterable_record_list(self, invoker):
        """#596: the agent iterates the result and calls ds['id']/ds.get(...);
        datasets() must return a list of record dicts, not a container dict
        (iterating a dict yields keys → 'str has no attribute get')."""
        invoker.invoke = MagicMock(
            return_value={
                "datasets": [
                    {"id": "cedar-1", "title": "Quakes"},
                    {"id": "cedar-2", "title": "Bikes"},
                ],
                "total": 2,
                "offset": 0,
            }
        )
        ws = WorkspaceNamespace(invoker)
        result = ws.datasets()
        # Iterable of dicts — the exact ticket-failing usage now works.
        assert [ds["id"] for ds in result] == ["cedar-1", "cedar-2"]
        assert result[0].get("title") == "Quakes"

    def test_datasets_empty_workspace_returns_empty_list(self, invoker):
        # Empty workspace returns a {"text": "No datasets..."} message; normalize
        # to [] so `for ds in workspace.datasets()` is always safe.
        invoker.invoke = MagicMock(
            return_value={"text": "No datasets found in the current workspace"}
        )
        ws = WorkspaceNamespace(invoker)
        assert ws.datasets() == []

    def test_datasets_tolerates_legacy_items_string_wrapping(self, invoker):
        # Defense: a {"items": ["<json string>"]} shape still yields records.
        invoker.invoke = MagicMock(
            return_value={"items": ['{"datasets": [{"id": "cedar-9"}], "total": 1}']}
        )
        ws = WorkspaceNamespace(invoker)
        assert [ds["id"] for ds in ws.datasets()] == ["cedar-9"]

    def test_datasets_logs_warning_on_unparseable_record(self, invoker, monkeypatch):
        """A malformed record must be logged, not silently dropped (!403 review).

        Mirrors notes.py's handling of the same unparseable-entry case: the
        good records still come through, but the dropped one leaves a
        breadcrumb — a dataset that should have appeared and didn't is exactly
        the anomaly worth surfacing."""
        warnings: list[str] = []
        monkeypatch.setattr(
            workspace.logger, "warning", lambda msg, *a, **k: warnings.append(msg)
        )
        invoker.invoke = MagicMock(
            return_value={"items": ['{"id": "cedar-ok"}', "{not valid json"]}
        )
        ws = WorkspaceNamespace(invoker)
        # The parseable record still comes through…
        assert [ds["id"] for ds in ws.datasets()] == ["cedar-ok"]
        # …and the malformed one is logged, not silently swallowed.
        assert len(warnings) == 1
        assert "unparseable" in warnings[0]

    def test_datasets_empty_workspace_does_not_warn(self, invoker, monkeypatch):
        """The empty-workspace {"text": ...} branch is known-good — no warning.

        Only the parse-failure path is an anomaly; a quiet empty workspace must
        not spam the log on every browse."""
        warnings: list[str] = []
        monkeypatch.setattr(
            workspace.logger, "warning", lambda msg, *a, **k: warnings.append(msg)
        )
        invoker.invoke = MagicMock(
            return_value={"text": "No datasets found in the current workspace"}
        )
        ws = WorkspaceNamespace(invoker)
        assert ws.datasets() == []
        assert warnings == []

    def test_find_searches_datasets_by_name(self, invoker):
        """workspace.find() must route to SearchDatasets — the reliable
        by-name path that finds a dataset regardless of recency, unlike the
        paginated newest-first datasets(). This is the fix for the flaky
        "dataset not found" failures when a named dataset fell outside the
        default 20-item datasets() page."""
        ws = WorkspaceNamespace(invoker)
        ws.find("ab20-ais-westcoast")
        invoker.invoke.assert_called_once_with(
            "xylem-workspace_SearchDatasets",
            {"query": "ab20-ais-westcoast", "limit": 10},
        )

    def test_find_defaults_and_limit(self, invoker):
        ws = WorkspaceNamespace(invoker)
        ws.find()
        invoker.invoke.assert_called_once_with(
            "xylem-workspace_SearchDatasets",
            {"query": "", "limit": 10},
        )

    def test_find_returns_indexable_record_list_not_wrapper(self, invoker):
        """find() must return a LIST of records, not the {"datasets": [...]}
        wrapper — the agent's reflex is find(q)[0], which raised KeyError: 0 on a
        dict (observed thrashing 4 golden scenarios). Same shape as datasets()."""
        invoker.invoke = MagicMock(
            return_value={
                "datasets": [
                    {"id": "ab20-ais-westcoast", "title": "AIS West Coast"},
                    {"id": "cedar-2", "title": "Other"},
                ],
                "count": 2,
            }
        )
        ws = WorkspaceNamespace(invoker)
        result = ws.find("ais")
        # The exact reflex that used to KeyError now works.
        assert result[0]["id"] == "ab20-ais-westcoast"
        assert [d["id"] for d in result] == ["ab20-ais-westcoast", "cedar-2"]

    def test_find_no_match_returns_empty_list(self, invoker):
        # Empty-workspace message normalizes to [] so `for ds in find(...)` and
        # `find(...)[0]` (guarded) never explode on a container dict.
        invoker.invoke = MagicMock(
            return_value={"text": "No datasets found in the current workspace"}
        )
        ws = WorkspaceNamespace(invoker)
        assert ws.find("nope") == []


# The trajectory tools require all six column roles (#715). Tests that exercise
# unrelated behaviour still have to supply them, so keep one canonical mapping.
_TRACK_COLS = {
    "entity_id_col": "CRAFT_ID",
    "time_col": "TIMESTAMP",
    "lat_col": "LAT",
    "lon_col": "LON",
    "speed_col": "SPEED",
    "bearing_col": "BEARING",
}


class TestSpatialNamespace:
    def test_build_kde_tool_name_and_title(self, invoker):
        spatial = SpatialNamespace(invoker)
        spatial.build_kde("ds-1", title="density")
        invoker.coerce_ref.assert_called_once_with("ds-1")
        invoker.invoke.assert_called_once_with(
            "roots-geospatial-spatial-analytics_BuildKDE",
            {
                "dataset": "ds-1",
                "kernels": "spatial",
                "bandwidth_km": 80.0,
                "output_title": "density",
            },
        )

    def test_segment_tracks_coerces_and_names(self, invoker):
        spatial = SpatialNamespace(invoker)
        spatial.segment_tracks("ds-2", entity_id_col="MMSI", title="tracks")
        invoker.coerce_ref.assert_called_once_with("ds-2")
        invoker.invoke.assert_called_once_with(
            "roots-geospatial-spatial-analytics_SegmentTracks",
            {
                "dataset": "ds-2",
                "entity_id_col": "MMSI",
                "gap_minutes": 360.0,
                "output_title": "tracks",
            },
        )

    def test_tag_visits_coerces_both_datasets(self, invoker):
        spatial = SpatialNamespace(invoker)
        spatial.tag_visits("tracks-ds", "hotspots-ds", entity_id_col="MMSI", title="v")
        assert invoker.coerce_ref.call_count == 2
        invoker.invoke.assert_called_once_with(
            "roots-geospatial-spatial-analytics_TagVisits",
            {
                "tracks_dataset": "tracks-ds",
                "hotspots_dataset": "hotspots-ds",
                "entity_id_col": "MMSI",
                "output_title": "v",
            },
        )

    def test_extract_corridors_forwards_column_overrides(self, invoker):
        """The ExtractCorridors tool accepts lat_col/lon_col/etc. (default
        lowercase). The SDK wrapper must expose them, else uppercase AIS data
        (LAT/LON) fails 'column not found' and a lat_col= retry hits a
        TypeError (unexpected keyword) — a dead-end seen in the traces."""
        spatial = SpatialNamespace(invoker)
        spatial.extract_corridors(
            "tracks-ds", "visits-ds", "corridors", lat_col="LAT", lon_col="LON"
        )
        args = invoker.invoke.call_args[0][1]
        assert args["lat_col"] == "LAT"
        assert args["lon_col"] == "LON"
        # omitted overrides fall through to the server default
        assert "time_col" not in args and "speed_col" not in args

    def test_tag_visits_forwards_column_overrides(self, invoker):
        spatial = SpatialNamespace(invoker)
        spatial.tag_visits(
            "tracks-ds",
            "hotspots-ds",
            entity_id_col="CRAFT_ID",
            title="v",
            lat_col="LAT",
            lon_col="LON",
        )
        args = invoker.invoke.call_args[0][1]
        assert args["lat_col"] == "LAT" and args["lon_col"] == "LON"

    def test_segment_tracks_forwards_time_col(self, invoker):
        spatial = SpatialNamespace(invoker)
        spatial.segment_tracks(
            "ds", entity_id_col="CRAFT_ID", title="t", time_col="TIMESTAMP"
        )
        assert invoker.invoke.call_args[0][1]["time_col"] == "TIMESTAMP"

    def test_analyze_dwell_no_title(self, invoker):
        spatial = SpatialNamespace(invoker)
        spatial.analyze_dwell("visits-ds")
        invoker.invoke.assert_called_once_with(
            "roots-geospatial-spatial-analytics_AnalyzeDwell",
            {"visits_dataset": "visits-ds"},
        )

    def test_score_anomaly_omits_none_datasets(self, invoker):
        spatial = SpatialNamespace(invoker)
        spatial.score_anomaly("presence", kde_dataset="kde-ds")
        args = invoker.invoke.call_args[0][1]
        assert args["kde_dataset"] == "kde-ds"
        assert "visits_dataset" not in args
        assert "corridors_dataset" not in args

    def test_column_overrides_omitted_when_none(self, invoker):
        """A method with column overrides sends none of them when the caller
        omits them — so the tool's own server-side default applies."""
        spatial = SpatialNamespace(invoker)
        spatial.analyze_signal("ds-1", dimension="spatial")
        args = invoker.invoke.call_args[0][1]
        assert args == {"dataset": "ds-1", "dimension": "spatial"}
        for col in ("lat_col", "lon_col", "time_col", "speed_col", "bearing_col"):
            assert col not in args

    def test_column_overrides_forwarded_when_passed(self, invoker):
        """Column overrides reach the tool so AIS-style uppercase data works."""
        spatial = SpatialNamespace(invoker)
        spatial.analyze_signal(
            "ds-1", dimension="spatial", lat_col="LAT", lon_col="LON"
        )
        args = invoker.invoke.call_args[0][1]
        assert args["lat_col"] == "LAT"
        assert args["lon_col"] == "LON"
        # Untouched overrides are still omitted.
        assert "speed_col" not in args

    def test_analyze_signal_forwards_entity_id_col(self, invoker):
        """``entity_id_col`` has no server-side default and cannot get one.

        The ``trend`` and ``periodicity`` dimensions count distinct entities per
        cell over time, and no name pattern reliably identifies which column
        carries entity identity — so grouping by the wrong one returns a confident
        wrong answer rather than an error, as the SDK docstring warns. That makes
        it the override most worth pinning: a silent failure to forward it is
        indistinguishable from a correct answer.
        """
        spatial = SpatialNamespace(invoker)
        spatial.analyze_signal(
            "ds-1", dimension="periodicity", entity_id_col="CRAFT_ID"
        )

        args = invoker.invoke.call_args[0][1]
        assert args["entity_id_col"] == "CRAFT_ID"

    def test_analyze_signal_omits_entity_id_col_when_not_given(self, invoker):
        """Omitted means absent, not None: the dimensions that ignore it must not
        receive a null the server would have to interpret."""
        spatial = SpatialNamespace(invoker)
        spatial.analyze_signal("ds-1", dimension="spatial")

        assert "entity_id_col" not in invoker.invoke.call_args[0][1]

    def test_build_kde_forwards_entity_id_col(self, invoker):
        """Required by the ``cyclic`` kernel, which counts distinct entities per
        cell over time; ignored by the others."""
        spatial = SpatialNamespace(invoker)
        spatial.build_kde(
            "ds-1", title="density", kernels="spatial,cyclic", entity_id_col="MMSI"
        )

        args = invoker.invoke.call_args[0][1]
        assert args["entity_id_col"] == "MMSI"
        assert args["kernels"] == "spatial,cyclic"

    def test_build_kde_omits_entity_id_col_when_not_given(self, invoker):
        spatial = SpatialNamespace(invoker)
        spatial.build_kde("ds-1", title="density")

        assert "entity_id_col" not in invoker.invoke.call_args[0][1]

    def test_find_hotspots_forwards_min_distance_km_when_given(self, invoker):
        spatial = SpatialNamespace(invoker)
        spatial.find_hotspots("kde-ds", title="spots", min_distance_km=2.5)

        assert invoker.invoke.call_args[0][1]["min_distance_km"] == 2.5

    def test_find_hotspots_omits_min_distance_km_by_default(self, invoker):
        """Omitted means the server derives the separation from the analysis
        extent, which is usually right. Sending a value would defeat that."""
        spatial = SpatialNamespace(invoker)
        spatial.find_hotspots("kde-ds", title="spots")

        assert "min_distance_km" not in invoker.invoke.call_args[0][1]

    def test_detect_route_deviations_defaults(self, invoker):
        spatial = SpatialNamespace(invoker)
        spatial.detect_route_deviations("ais-ds", title="deviations", **_TRACK_COLS)
        invoker.coerce_ref.assert_called_once_with("ais-ds")
        invoker.invoke.assert_called_once_with(
            "roots-geospatial-spatial-analytics_DetectRouteDeviations",
            {
                "dataset": "ais-ds",
                "n_anomalies": 5,
                "n_steps": 3,
                "step_offset": 6,
                "bandwidth_km": 5.0,
                "output_title": "deviations",
                **_TRACK_COLS,
            },
        )

    def test_detect_route_deviations_forwards_eval_interval(self, invoker):
        spatial = SpatialNamespace(invoker)
        spatial.detect_route_deviations(
            "ais-ds", title="dev", eval_interval_hours=2.0, **_TRACK_COLS
        )
        args = invoker.invoke.call_args[0][1]
        assert args["eval_interval_hours"] == 2.0

    def test_detect_route_deviations_forwards_transition_table(self, invoker):
        spatial = SpatialNamespace(invoker)
        spatial.detect_route_deviations(
            "test-ds", title="dev", transition_table="tt-ds", **_TRACK_COLS
        )
        # coerce_ref called for both dataset and transition_table
        assert invoker.coerce_ref.call_count == 2
        args = invoker.invoke.call_args[0][1]
        assert args["transition_table_dataset"] == "tt-ds"

    def test_detect_route_deviations_omits_transition_table_when_none(self, invoker):
        spatial = SpatialNamespace(invoker)
        spatial.detect_route_deviations("ais-ds", title="dev", **_TRACK_COLS)
        args = invoker.invoke.call_args[0][1]
        assert "transition_table_dataset" not in args

    def test_build_transition_table_omits_none_interval(self, invoker):
        spatial = SpatialNamespace(invoker)
        spatial.build_transition_table("ais-ds", title="tt", **_TRACK_COLS)
        args = invoker.invoke.call_args[0][1]
        assert invoker.invoke.call_args[0][0] == (
            "roots-geospatial-spatial-analytics_BuildTransitionTable"
        )
        assert "sampling_interval_min" not in args
        assert args["output_title"] == "tt"

    def test_trajectory_column_roles_are_required(self, invoker):
        """The six roles are required, so a call that omits them fails loudly
        in the sandbox rather than silently analysing the wrong columns (#715).

        These tools accept arbitrary movement data, so there is no default
        naming convention that could be correct; the previous OMTAD defaults
        looked authoritative while being wrong for AIS and everything else.
        """
        spatial = SpatialNamespace(invoker)
        for call in (
            lambda: spatial.build_transition_table("ais-ds", title="tt"),
            lambda: spatial.detect_route_deviations("ais-ds", title="dev"),
        ):
            with pytest.raises(TypeError, match="entity_id_col"):
                call()
        invoker.invoke.assert_not_called()

    def test_trajectory_accepts_arbitrary_column_names(self, invoker):
        """Non-standard names are forwarded verbatim — no synonym mapping.

        A dataset using ``spd``/``brg`` is the case no default set or synonym
        table would cover, and is exactly what explicit roles make work.
        """
        spatial = SpatialNamespace(invoker)
        spatial.build_transition_table(
            "odd-ds",
            title="tt",
            entity_id_col="vessel",
            time_col="ts",
            lat_col="y",
            lon_col="x",
            speed_col="spd",
            bearing_col="brg",
        )
        args = invoker.invoke.call_args[0][1]
        assert args["speed_col"] == "spd"
        assert args["bearing_col"] == "brg"
        assert args["entity_id_col"] == "vessel"

    def test_predict_trajectory_passes_state(self, invoker):
        spatial = SpatialNamespace(invoker)
        spatial.predict_trajectory(
            "tt-ds", lat=-25.0, lon=113.0, speed=12.0, bearing=90.0, title="pred"
        )
        invoker.coerce_ref.assert_called_once_with("tt-ds")
        args = invoker.invoke.call_args[0][1]
        assert invoker.invoke.call_args[0][0] == (
            "roots-geospatial-spatial-analytics_PredictTrajectory"
        )
        assert args["lat"] == -25.0
        assert args["bearing"] == 90.0
        assert args["mode"] == "diverse"


def _make_result(qualified: str, server: str, desc: str, schema: dict):
    server_id, tool_name = qualified.split("_", 1)
    tool = ToolDefinition(
        name=tool_name,
        server_id=server_id,
        description=desc,
        input_schema=schema,
    )
    registration = ServerRegistration(
        id=server,
        name=server,
        endpoint="http://x",
        transport=TransportType.STREAMABLE_HTTP,
    )
    return ToolSearchResult(tool=tool, server=registration, relevance_score=0.75)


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


class TestInvokerDescribe:
    def test_describe_returns_full_schema(self):
        gateway = MagicMock()
        gateway.search_tools = AsyncMock(
            return_value=[
                _make_result(
                    "roots-platform-analytics_RunSQLQuery",
                    "roots-platform-analytics",
                    "Run a SQL query.",
                    {"type": "object", "properties": {"sql_query": {}}},
                )
            ]
        )
        with _RunningLoop() as loop:
            invoker = SDKToolInvoker(gateway=gateway, loop=loop)
            result = invoker.describe("roots-platform-analytics_RunSQLQuery")

        gateway.search_tools.assert_awaited_once_with(
            server_id="roots-platform-analytics",
            tool_names=["RunSQLQuery"],
            limit=1,
        )
        assert result["input_schema"] == {
            "type": "object",
            "properties": {"sql_query": {}},
        }
        assert result["description"] == "Run a SQL query."

    def test_describe_trims_long_prose_but_keeps_full_schema(self):
        """A multi-KB tool description is trimmed to its lead; schema is full."""
        long_desc = "Build a kernel density estimate from observations.\n\n" + (
            "KERNEL GUIDE: " + "x" * 5000
        )
        big_schema = {
            "type": "object",
            "properties": {f"p{i}": {"description": "d"} for i in range(30)},
        }
        gateway = MagicMock()
        gateway.search_tools = AsyncMock(
            return_value=[
                _make_result(
                    "roots-geospatial-spatial-analytics_BuildKDE",
                    "roots-geospatial-spatial-analytics",
                    long_desc,
                    big_schema,
                )
            ]
        )
        with _RunningLoop() as loop:
            invoker = SDKToolInvoker(gateway=gateway, loop=loop)
            result = invoker.describe("roots-geospatial-spatial-analytics_BuildKDE")

        # Lead paragraph kept; the multi-KB guide dropped.
        assert result["description"].startswith("Build a kernel density")
        assert "KERNEL GUIDE" not in result["description"]
        assert len(result["description"]) < 700
        # The schema — the actionable part — is returned in full.
        assert result["input_schema"] == big_schema

    def test_describe_raises_when_not_found(self):
        gateway = MagicMock()
        gateway.search_tools = AsyncMock(return_value=[])
        with _RunningLoop() as loop:
            invoker = SDKToolInvoker(gateway=gateway, loop=loop)
            with pytest.raises(RuntimeError, match="not found"):
                invoker.describe("roots-platform-analytics_RunSQLQuery")


class TestSchemaHintOnError:
    """A validation-shaped tool error self-heals by appending the schema."""

    def _invoker_with_schema(self):
        inv = SDKToolInvoker(gateway=MagicMock(), loop=MagicMock())
        inv.describe = MagicMock(  # type: ignore[method-assign]
            return_value={
                "qualified_name": "roots-geospatial-esri-1_X",
                "input_schema": {
                    "type": "object",
                    "required": ["layer", "location"],
                    "properties": {
                        "layer": {"type": "integer", "description": "Layer ID"},
                        "location": {"type": "string", "description": "WKT polygon"},
                    },
                },
            }
        )
        return inv

    def test_validation_error_appends_schema(self):
        inv = self._invoker_with_schema()
        hint = inv._schema_hint_for_error(
            "roots-geospatial-esri-1_X", "1 validation error: location Field required"
        )
        assert "Schema for roots-geospatial-esri-1_X" in hint
        assert "required: layer, location" in hint
        assert "location: string (required)" in hint
        inv.describe.assert_called_once_with("roots-geospatial-esri-1_X")

    def test_unrelated_error_no_hint_no_lookup(self):
        inv = self._invoker_with_schema()
        hint = inv._schema_hint_for_error(
            "roots-geospatial-esri-1_X", "Connection reset by peer"
        )
        assert hint == ""
        inv.describe.assert_not_called()

    def test_hint_lookup_uses_only_the_remaining_relay_budget(self):
        inv = self._invoker_with_schema()

        inv._schema_hint_for_error(
            "roots-geospatial-esri-1_X",
            "field required",
            timeout=0.25,
        )

        inv.describe.assert_called_once_with("roots-geospatial-esri-1_X", timeout=0.25)

    def test_exhausted_relay_budget_skips_hint_lookup(self):
        inv = self._invoker_with_schema()

        hint = inv._schema_hint_for_error(
            "roots-geospatial-esri-1_X",
            "field required",
            timeout=0,
        )

        assert hint == ""
        inv.describe.assert_not_called()

    def test_describe_failure_never_masks_original_error(self):
        inv = SDKToolInvoker(gateway=MagicMock(), loop=MagicMock())
        inv.describe = MagicMock(side_effect=RuntimeError("gateway down"))  # type: ignore[method-assign]
        hint = inv._schema_hint_for_error("roots-geospatial-esri-1_X", "field required")
        assert hint == ""  # swallowed — the caller still raises the real error


class TestInvokeErrorPath:
    """A tool that runs and returns an error must be logged ONCE and raised
    with a single, clean message — not double-logged / double-wrapped by the
    transport-failure except handler."""

    def _error_gateway(self) -> MagicMock:
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(
            return_value=ToolInvocationResult(
                content=[ToolContent(type="text", text="boom")],
                is_error=True,
                error_message="Bad Request 400: bad input",
            )
        )
        return gateway

    def test_tool_error_logs_one_entry_and_single_wrap(self):
        with _RunningLoop() as loop:
            invoker = SDKToolInvoker(gateway=self._error_gateway(), loop=loop)
            with pytest.raises(RuntimeError) as exc:
                invoker.invoke(
                    "roots-platform-analytics_RunSQLQuery", {"sql_query": "x"}
                )
            log = invoker.drain_call_log()

        # Exactly one call-log entry, flagged as an error (not two).
        assert len(log) == 1
        assert log[0].is_error is True
        assert log[0].tool_name == "roots-platform-analytics_RunSQLQuery"
        # Message is wrapped once — no "SDK tool failed (...): SDK tool error"
        # nesting that would bury a schema hint.
        msg = str(exc.value)
        assert msg.startswith("SDK tool error (roots-platform-analytics_RunSQLQuery):")
        assert "SDK tool failed" not in msg
        assert "Bad Request 400: bad input" in msg

    @pytest.mark.parametrize(
        ("code", "tag"),
        [
            ("SERVICE_UNAVAILABLE", "[SERVICE_UNAVAILABLE, retryable]"),
            ("TIMEOUT", "[TIMEOUT, retryable]"),
            ("RATE_LIMITED", "[RATE_LIMITED, retryable]"),
            ("WORKSPACE_ACCESS_DENIED", "[WORKSPACE_ACCESS_DENIED, not retryable]"),
            ("DATA_UNAVAILABLE", "[DATA_UNAVAILABLE]"),
            ("INVOCATION_ERROR", "[INVOCATION_ERROR]"),
            ("UNKNOWN", "[UNKNOWN]"),
            ("VALIDATION_ERROR", "[VALIDATION_ERROR, not retryable]"),
        ],
    )
    def test_error_text_names_the_code_and_retryability(self, code, tag):
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(
            return_value=ToolInvocationResult(
                content=[ToolContent(type="text", text="boom")],
                is_error=True,
                error_message="it failed",
                error_code=code,
            )
        )
        with _RunningLoop() as loop:
            invoker = SDKToolInvoker(gateway=gateway, loop=loop)
            with pytest.raises(SDKToolError) as exc:
                invoker.invoke("xylem-workspace_SearchDatasets", {})

        assert str(exc.value).startswith(
            f"SDK tool error (xylem-workspace_SearchDatasets) {tag}: it failed"
        )
        assert exc.value.error_code == code

    def test_not_found_about_an_argument_gets_no_wrong_tool_name_hint(self):
        """ "not found" from the tool itself (a dataset id) is not a wrong tool name."""
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(
            return_value=ToolInvocationResult(
                content=[ToolContent(type="text", text="x")],
                is_error=True,
                error_message="Dataset 'ds-1' not found in workspace.",
                error_code="DATASET_NOT_FOUND",
            )
        )
        gateway.search_tools = AsyncMock()
        with _RunningLoop() as loop:
            invoker = SDKToolInvoker(gateway=gateway, loop=loop)
            with pytest.raises(SDKToolError) as exc:
                invoker.invoke("xylem-workspace_GetDatasetSchema", {})

        assert "No tool is registered" not in str(exc.value)
        gateway.search_tools.assert_not_called()

    @pytest.mark.parametrize(
        "code", ["TOOL_NOT_FOUND", "SERVER_NOT_FOUND", None, "SOMETHING_NEW"]
    )
    def test_wrong_tool_name_hint_still_appears_for_lookup_errors(self, code):
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(
            return_value=ToolInvocationResult(
                content=[ToolContent(type="text", text="x")],
                is_error=True,
                error_message="Tool not found: ogc_server_noaa_QueryFeature",
                error_code=code,
            )
        )
        match = MagicMock()
        match.tool.qualified_name = "roots-geospatial-ogc-noaa_QueryFeature"
        gateway.search_tools = AsyncMock(return_value=[match])
        with _RunningLoop() as loop:
            invoker = SDKToolInvoker(gateway=gateway, loop=loop)
            with pytest.raises(SDKToolError) as exc:
                invoker.invoke("ogc_server_noaa_QueryFeature", {})

        assert "roots-geospatial-ogc-noaa_QueryFeature" in str(exc.value)
        assert "No tool is registered" in str(exc.value)

    def test_gateway_exception_carries_its_code_into_the_text(self):
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(
            side_effect=FangornError(
                "no access", error_code=ErrorCode.WORKSPACE_ACCESS_DENIED
            )
        )
        with _RunningLoop() as loop:
            invoker = SDKToolInvoker(gateway=gateway, loop=loop)
            with pytest.raises(SDKToolError) as exc:
                invoker.invoke("xylem-workspace_GetDatasetSchema", {})

        assert str(exc.value).startswith(
            "SDK tool failed (xylem-workspace_GetDatasetSchema) "
            "[WORKSPACE_ACCESS_DENIED, not retryable]: no access"
        )
        assert exc.value.error_code == "WORKSPACE_ACCESS_DENIED"

    def test_transport_failure_logs_one_entry(self):
        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(side_effect=ConnectionError("reset"))
        with _RunningLoop() as loop:
            invoker = SDKToolInvoker(gateway=gateway, loop=loop)
            with pytest.raises(RuntimeError) as exc:
                invoker.invoke("roots-platform-analytics_RunSQLQuery", {})
            log = invoker.drain_call_log()

        assert len(log) == 1
        assert log[0].is_error is True
        assert "SDK tool failed" in str(exc.value)

    def test_timeout_raises_timed_out_message(self):
        async def hang(*_args, **_kwargs):
            await asyncio.sleep(5)

        gateway = MagicMock()
        gateway.invoke_tool = AsyncMock(side_effect=hang)
        with _RunningLoop() as loop:
            invoker = SDKToolInvoker(gateway=gateway, loop=loop)
            with pytest.raises(TimeoutError) as exc:
                invoker.invoke("roots-platform-analytics_RunSQLQuery", {}, timeout=0.05)

        assert (
            str(exc.value)
            == "SDK tool timed out (roots-platform-analytics_RunSQLQuery): 0.05s"
        )


class TestSdkToolFailureFormat:
    """The eval harness parses these messages out of sandbox stdout to count
    tool failures, so their shape is a contract, not wording."""

    @pytest.mark.parametrize(
        ("prefix", "expected"),
        [
            (SDK_TOOL_FAILED, "SDK tool failed (roots-x_Y): detail"),
            (SDK_TOOL_TIMED_OUT, "SDK tool timed out (roots-x_Y): detail"),
            (SDK_TOOL_ERROR, "SDK tool error (roots-x_Y): detail"),
        ],
    )
    def test_format_is_pinned(self, prefix, expected):
        assert format_sdk_tool_failure(prefix, "roots-x_Y", "detail") == expected

    def test_code_is_bracketed_after_the_tool_name(self):
        assert (
            format_sdk_tool_failure(SDK_TOOL_ERROR, "roots-x_Y", "d", "TIMEOUT")
            == "SDK tool error (roots-x_Y) [TIMEOUT, retryable]: d"
        )

    @pytest.mark.parametrize(
        "code",
        [
            ErrorCode.TIMEOUT,
            ErrorCode.CAPABILITY_TIMEOUT,
            ErrorCode.RATE_LIMITED,
            ErrorCode.SERVICE_UNAVAILABLE,
            ErrorCode.SERVER_UNREACHABLE,
            ErrorCode.CONNECTION_ERROR,
        ],
    )
    def test_every_code_the_client_treats_as_transient_is_retryable(self, code):
        """The client maps these to timeout/dependency errors; the tag must agree."""
        assert "not retryable" not in format_sdk_tool_failure(
            SDK_TOOL_ERROR, "roots-x_Y", "d", code.value
        )

    def test_unrecognised_code_makes_no_retry_claim(self):
        assert (
            format_sdk_tool_failure(SDK_TOOL_ERROR, "roots-x_Y", "d", "MADE_UP")
            == "SDK tool error (roots-x_Y) [MADE_UP]: d"
        )
