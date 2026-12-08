"""Tool-body tests for ``spatial_analytics.tools.tracks``.

These invoke the five MCP handlers in that module — SegmentTracks, TagVisits,
ExtractCorridors, AnalyzeDwell, BuildODMatrix — in-process against a mocked
storage and worker context, following the harness pattern documented in
``test_tool_invocation.py``. The science beneath them is covered elsewhere;
what is exercised here is the wiring: which columns each handler forwards,
what it emits, how it reports an empty result, and how it translates a
failure into a structured ``McpError``.

Two harness rules carried over from ``test_tool_invocation.py``:

1. **Pass every parameter explicitly.** Calling an ``@app.tool``-decorated
   function directly does not resolve its ``Field`` defaults, so an omitted
   argument arrives as a ``FieldInfo`` and fails far downstream.
2. **Patch ``get_worker_context`` where it is used** — in ``tools._helpers``
   — not at its definition in ``fangorn.heartwood.mcp``.

The fixtures deliberately use column names (``hull``/``ts``/``y``/``x``/
``spd``/``brg``) that match no default in the package, so a handler can only
succeed by forwarding the caller's column arguments.
"""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import contextmanager, nullcontext
from unittest.mock import AsyncMock, MagicMock, patch

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest

os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_WARDEN_URL", "http://warden:8010")

from mcp.shared.exceptions import McpError  # noqa: E402

from fangorn.heartwood.exceptions import ErrorCode  # noqa: E402
from fangorn.heartwood.mcp import WorkerContextError  # noqa: E402
from fangorn.roots.geospatial.spatial_analytics.app import app  # noqa: E402
from fangorn.roots.geospatial.spatial_analytics.config import (  # noqa: E402
    SpatialAnalyticsWorkerConfig,
)
from fangorn.roots.geospatial.spatial_analytics.services.artifact_codec import (  # noqa: E402
    decode_artifact,
    encode_artifact,
)
from fangorn.roots.geospatial.spatial_analytics.tools.tracks import (  # noqa: E402
    analyze_dwell_tool,
    build_od_matrix_tool,
    extract_corridors_tool,
    segment_tracks_tool,
    tag_visits_tool,
)

from ._state import restore_app_state  # noqa: F401

_PATCH_CTX = (
    "fangorn.roots.geospatial.spatial_analytics.tools._helpers.get_worker_context"
)

# Two square hotspots at either end of the synthetic route. Boundaries are
# (lat, lon) pairs — that is what ``tag_visits`` feeds to matplotlib's Path,
# and it is the one place in this package that is not lon-lat.
_HOTSPOT_A = {
    "boundary": [
        (54.9, 10.9),
        (54.9, 11.1),
        (55.1, 11.1),
        (55.1, 10.9),
        (54.9, 10.9),
    ]
}
_HOTSPOT_B = {
    "boundary": [
        (55.4, 11.4),
        (55.4, 11.6),
        (55.6, 11.6),
        (55.6, 11.4),
        (55.4, 11.4),
    ]
}

# Indices of a 20-point run that fall inside each hotspot box, and the
# timestamps of the resulting visit boundaries. Derived from the linspace in
# ``_run`` and asserted on directly, so a change to either must be deliberate.
_RUN_POINTS = 20
_VISIT_A_LAST = 3
_VISIT_B_FIRST = 16


def _run(entity: str, start: str, n: int = _RUN_POINTS) -> pd.DataFrame:
    """One straight south-west to north-east run at 10-minute spacing.

    The track starts inside hotspot A, transits open space, and finishes
    inside hotspot B, which is the shape ExtractCorridors needs to build a
    leg between the two.
    """
    return pd.DataFrame({
        "hull": [entity] * n,
        "ts": pd.date_range(start, periods=n, freq="10min"),
        "y": np.linspace(55.0, 55.5, n),
        "x": np.linspace(11.0, 11.5, n),
        "spd": np.full(n, 9.5),
        "brg": np.full(n, 45.0),
    })


def _two_runs_per_entity(points_per_run: int = 6) -> pd.DataFrame:
    """Two entities, each observed in two runs separated by ~11.2 hours.

    The gap sits between the 6-hour and 24-hour thresholds used in the
    segmentation tests, so the same frame yields 4 tracks or 2 depending on
    ``gap_minutes``.
    """
    frames = [
        _run(entity, start, points_per_run)
        for entity in ("v0", "v1")
        for start in ("2024-01-01T00:00", "2024-01-01T12:00")
    ]
    return pd.concat(frames, ignore_index=True)


def _segmented_tracks() -> pd.DataFrame:
    """Two full runs carrying a ``track_id``, as SegmentTracks emits them."""
    frames = []
    for track_id, entity in enumerate(("v0", "v1")):
        run = _run(entity, "2024-01-01T00:00")
        run["track_id"] = track_id
        frames.append(run)
    return pd.concat(frames, ignore_index=True)


def _visits_for_segmented_tracks() -> pd.DataFrame:
    """TagVisits output matching ``_segmented_tracks``: A then B, per track."""
    times = pd.date_range("2024-01-01T00:00", periods=_RUN_POINTS, freq="10min")
    rows = []
    for track_id, entity in enumerate(("v0", "v1")):
        rows.append({
            "track_id": track_id,
            "entity_id": entity,
            "hotspot_index": 0,
            "entry_time": times[0],
            "exit_time": times[_VISIT_A_LAST],
            "dwell_hours": 0.5,
            "n_pings": _VISIT_A_LAST + 1,
            "visit_order": 0,
        })
        rows.append({
            "track_id": track_id,
            "entity_id": entity,
            "hotspot_index": 1,
            "entry_time": times[_VISIT_B_FIRST],
            "exit_time": times[_RUN_POINTS - 1],
            "dwell_hours": 0.5,
            "n_pings": _RUN_POINTS - _VISIT_B_FIRST,
            "visit_order": 1,
        })
    return pd.DataFrame(rows)


def _dwell_visits() -> pd.DataFrame:
    """15 visits: 12 at hotspot 0 by 4 entities, 3 at hotspot 1 by 3.

    ``dwell_profile`` needs at least 10 positive durations, so hotspot 0 gets
    a KDE profile and hotspot 1 does not — both branches in one frame.
    """
    rows = []
    dwells = {0: [float(h) for h in range(1, 13)], 1: [0.5, 1.5, 2.5]}
    entity_counts = {0: 4, 1: 3}
    track = 0
    for hotspot, durations in dwells.items():
        for i, hours in enumerate(durations):
            entry = pd.Timestamp("2024-01-01") + pd.Timedelta(days=track)
            rows.append({
                "track_id": track,
                "entity_id": f"e{i % entity_counts[hotspot]}",
                "hotspot_index": hotspot,
                "entry_time": entry,
                "exit_time": entry + pd.Timedelta(hours=hours),
                "dwell_hours": hours,
                "n_pings": 5,
                "visit_order": 0,
            })
            track += 1
    return pd.DataFrame(rows)


def _visit_legs(legs: list[tuple[int, list[int]]]) -> pd.DataFrame:
    """Minimal TagVisits frame from ``(track_id, [hotspot, ...])`` pairs."""
    rows = []
    for track_id, sequence in legs:
        for order, hotspot in enumerate(sequence):
            entry = pd.Timestamp("2024-01-01") + pd.Timedelta(hours=order)
            rows.append({
                "track_id": track_id,
                "entity_id": f"e{track_id}",
                "hotspot_index": hotspot,
                "entry_time": entry,
                "exit_time": entry + pd.Timedelta(minutes=30),
                "dwell_hours": 0.5,
                "n_pings": 4,
                "visit_order": order,
            })
    return pd.DataFrame(rows)


def _hotspot_rows(n: int) -> pd.DataFrame:
    """A FindHotspots-shaped frame; only its row count is read by BuildODMatrix."""
    return pd.DataFrame({
        "hotspot_index": list(range(n)),
        "peak_lat": np.linspace(55.0, 56.0, n),
        "peak_lon": np.linspace(11.0, 12.0, n),
    })


def _dataset(location: str = "s3://bucket/input.parquet") -> MagicMock:
    dataset = MagicMock()
    dataset.location = location
    dataset.id = "ds-1"
    dataset.title = "Input"
    return dataset


def _harness(
    *frames: pd.DataFrame, read_error: Exception | None = None
) -> tuple[MagicMock, MagicMock]:
    """Wire ``app.state`` to serve ``frames`` in read order.

    Returns ``(worker_ctx, storage)``. ``storage`` is the assertion surface:
    the handlers report through ``persist_and_respond`` or ``empty_result``,
    so the arguments they pass are the observable output.
    """
    worker_ctx = MagicMock()
    worker_ctx.workspace_id = "ws-test"
    worker_ctx.tool_call_id = "tc-test"
    worker_ctx.log_context.return_value = {}

    storage = MagicMock()
    if read_error is not None:
        storage.read_dataset = AsyncMock(side_effect=read_error)
    else:
        storage.read_dataset = AsyncMock(
            side_effect=[gpd.GeoDataFrame(f) for f in frames]
        )
    storage.persist_and_respond = AsyncMock(return_value=["persisted"])
    storage.empty_result = MagicMock(return_value=["empty"])
    storage.get_output_location = MagicMock(return_value="s3://bucket/out.parquet")
    storage.workspace_prefix = MagicMock(return_value="s3://bucket/")
    app.state.storage = storage
    app.state.config = SpatialAnalyticsWorkerConfig(
        s3_bucket="test-bucket", warden_url="http://warden:8010"
    )
    return worker_ctx, storage


@contextmanager
def _worker_context(worker_ctx: MagicMock, *, missing: bool = False):
    """Patch ``get_worker_context`` at its use site in ``tools._helpers``."""
    kwargs = (
        {"side_effect": WorkerContextError("no workspace in request")}
        if missing
        else {"return_value": worker_ctx}
    )
    with patch(_PATCH_CTX, **kwargs):
        yield


def _payload(exc: McpError) -> dict:
    """Decode the structured JSON body ``raise_tool_error`` encodes."""
    return json.loads(exc.error.message)


def _persisted(storage: MagicMock) -> dict:
    """Keyword arguments the handler passed to ``persist_and_respond``."""
    assert storage.persist_and_respond.await_count == 1, (
        "handler must report exactly one persisted dataset"
    )
    return storage.persist_and_respond.await_args.kwargs


def _empty(storage: MagicMock) -> dict:
    assert storage.empty_result.call_count == 1
    assert storage.persist_and_respond.await_count == 0, (
        "an empty result must not also persist a dataset"
    )
    return storage.empty_result.call_args.kwargs


# --------------------------------------------------------------------------
# Call helpers — every Field default is supplied explicitly.
# --------------------------------------------------------------------------


def _call_segment_tracks(
    df: pd.DataFrame,
    *,
    gap_minutes: float = 360.0,
    min_points: int = 5,
    entity_id_col: str = "hull",
    time_col: str = "ts",
    missing_context: bool = False,
    read_error: Exception | None = None,
    dataset: MagicMock | None = None,
) -> tuple[list, MagicMock]:
    worker_ctx, storage = _harness(df, read_error=read_error)
    with _worker_context(worker_ctx, missing=missing_context):
        result = asyncio.run(
            segment_tracks_tool(
                ctx=MagicMock(),
                dataset=dataset if dataset is not None else _dataset(),
                gap_minutes=gap_minutes,
                min_points=min_points,
                entity_id_col=entity_id_col,
                time_col=time_col,
                output_title="Tracks",
            )
        )
    return result, storage


def _call_tag_visits(
    tracks_df: pd.DataFrame,
    hotspots: list[dict],
    *,
    min_pings: int = 2,
    entity_id_col: str = "hull",
    time_col: str = "ts",
    lat_col: str = "y",
    lon_col: str = "x",
    missing_context: bool = False,
    read_error: Exception | None = None,
    artifact_error: Exception | None = None,
) -> tuple[list, MagicMock]:
    worker_ctx, storage = _harness(tracks_df, read_error=read_error)
    loader = AsyncMock(
        side_effect=artifact_error if artifact_error else None,
        return_value=hotspots,
    )
    with (
        _worker_context(worker_ctx, missing=missing_context),
        patch(
            "fangorn.roots.geospatial.spatial_analytics.tools.tracks.load_artifact",
            new=loader,
        ),
    ):
        result = asyncio.run(
            tag_visits_tool(
                ctx=MagicMock(),
                tracks_dataset=_dataset(),
                hotspots_dataset=_dataset("s3://bucket/hotspots.parquet"),
                min_pings=min_pings,
                entity_id_col=entity_id_col,
                time_col=time_col,
                lat_col=lat_col,
                lon_col=lon_col,
                output_title="Visits",
            )
        )
    return result, storage


def _call_extract_corridors(
    tracks_df: pd.DataFrame,
    visits_df: pd.DataFrame,
    *,
    min_entities: int = 2,
    time_col: str = "ts",
    lat_col: str = "y",
    lon_col: str = "x",
    speed_col: str = "spd",
    bearing_col: str = "brg",
    missing_context: bool = False,
    read_error: Exception | None = None,
    corridors: list[dict] | None = None,
) -> tuple[list, MagicMock, AsyncMock]:
    worker_ctx, storage = _harness(tracks_df, visits_df, read_error=read_error)
    saver = AsyncMock()
    science = (
        patch(
            "fangorn.roots.geospatial.spatial_analytics.tools.tracks.extract_corridors",
            return_value=corridors,
        )
        if corridors is not None
        else nullcontext()
    )
    with (
        _worker_context(worker_ctx, missing=missing_context),
        patch(
            "fangorn.roots.geospatial.spatial_analytics.tools.tracks.save_artifact",
            new=saver,
        ),
        science,
    ):
        result = asyncio.run(
            extract_corridors_tool(
                ctx=MagicMock(),
                tracks_dataset=_dataset(),
                visits_dataset=_dataset("s3://bucket/visits.parquet"),
                min_entities=min_entities,
                time_col=time_col,
                lat_col=lat_col,
                lon_col=lon_col,
                speed_col=speed_col,
                bearing_col=bearing_col,
                output_title="Corridors",
            )
        )
    return result, storage, saver


def _call_analyze_dwell(
    visits_df: pd.DataFrame,
    *,
    missing_context: bool = False,
    read_error: Exception | None = None,
) -> dict:
    worker_ctx, _ = _harness(visits_df, read_error=read_error)
    with _worker_context(worker_ctx, missing=missing_context):
        result = asyncio.run(
            analyze_dwell_tool(ctx=MagicMock(), visits_dataset=_dataset())
        )
    assert len(result) == 1, "AnalyzeDwell returns a single text block"
    return json.loads(result[0].text)


def _call_build_od_matrix(
    visits_df: pd.DataFrame,
    hotspots_df: pd.DataFrame,
    *,
    missing_context: bool = False,
    read_error: Exception | None = None,
) -> dict:
    worker_ctx, _ = _harness(visits_df, hotspots_df, read_error=read_error)
    with _worker_context(worker_ctx, missing=missing_context):
        result = asyncio.run(
            build_od_matrix_tool(
                ctx=MagicMock(),
                visits_dataset=_dataset(),
                hotspots_dataset=_dataset("s3://bucket/hotspots.parquet"),
            )
        )
    assert len(result) == 1, "BuildODMatrix returns a single text block"
    return json.loads(result[0].text)


class TestSegmentTracks:
    """SegmentTracks splits observations on time gaps and drops short tracks."""

    def test_gap_minutes_shorter_than_the_observed_gap_splits_each_entity(self):
        """A 6-hour threshold splits the ~11.2-hour gap: 2 entities to 4 tracks."""
        _, storage = _call_segment_tracks(_two_runs_per_entity(), gap_minutes=360.0)
        gdf = _persisted(storage)["gdf"]
        assert gdf["track_id"].nunique() == 4
        assert gdf.groupby("hull")["track_id"].nunique().to_dict() == {"v0": 2, "v1": 2}

    def test_gap_minutes_longer_than_the_observed_gap_yields_one_track_per_entity(
        self,
    ):
        """``gap_minutes`` is converted to hours: 1440 minutes spans the gap."""
        _, storage = _call_segment_tracks(_two_runs_per_entity(), gap_minutes=1440.0)
        gdf = _persisted(storage)["gdf"]
        assert gdf["track_id"].nunique() == 2

    def test_track_ids_are_dense_zero_based_codes(self):
        _, storage = _call_segment_tracks(_two_runs_per_entity(), gap_minutes=360.0)
        gdf = _persisted(storage)["gdf"]
        assert sorted(gdf["track_id"].unique()) == [0, 1, 2, 3]

    def test_the_input_dimensions_reach_the_persist_call(self):
        """Without this the output of a lat/lon track is registered flat.

        Which columns hold coordinates can only be answered by the dataset the
        result was derived from, and this tool is the one place that has it.
        Every other assertion here reads the frame, so dropping the wiring would
        leave them all green while the output silently stopped being mappable.
        Storage's own propagation is covered in ``roots/tests/common``.
        """
        dataset = _dataset()
        _, storage = _call_segment_tracks(_two_runs_per_entity(), dataset=dataset)
        assert _persisted(storage)["base_dimensions"] is dataset.dimensions

    def test_output_carries_every_input_column_plus_track_id(self):
        """The handler emits per-observation rows, not per-track summaries.

        Note the tool's own summary string advertises ``start_time``/
        ``end_time``/``n_points``/``duration_hours``, which this frame does
        not contain — see the mismatch reported alongside these tests.
        """
        _, storage = _call_segment_tracks(_two_runs_per_entity())
        gdf = _persisted(storage)["gdf"]
        assert set(gdf.columns) == {"hull", "ts", "y", "x", "spd", "brg", "track_id"}
        assert len(gdf) == 24, "all 24 observations survive a 6-point min_points"

    def test_description_reports_track_and_observation_counts(self):
        _, storage = _call_segment_tracks(_two_runs_per_entity(), gap_minutes=360.0)
        assert (
            "Segmented 4 tracks from 24 observations"
            in _persisted(storage)["description"]
        )

    def test_min_points_above_run_length_drops_every_track(self):
        """Runs of 6 pings cannot satisfy a 7-ping minimum."""
        _, storage = _call_segment_tracks(_two_runs_per_entity(6), min_points=7)
        assert _empty(storage)["summary"] == "No tracks found with current parameters."

    def test_min_points_at_run_length_keeps_every_track(self):
        _, storage = _call_segment_tracks(_two_runs_per_entity(6), min_points=6)
        assert _persisted(storage)["gdf"]["track_id"].nunique() == 4

    def test_empty_observation_frame_reports_an_empty_result(self):
        _, storage = _call_segment_tracks(_run("v0", "2024-01-01", 0))
        assert _empty(storage)["summary"] == "No tracks found with current parameters."

    def test_unknown_entity_column_raises_an_invocation_error(self):
        with pytest.raises(McpError) as exc:
            _call_segment_tracks(_two_runs_per_entity(), entity_id_col="mmsi")
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.INVOCATION_ERROR.value
        assert "Track segmentation failed" in payload["message"]
        assert "mmsi" in payload["message"], "the error must name the missing column"
        assert "hull" in payload["message"], "and list the columns available"

    def test_unknown_time_column_raises_an_invocation_error(self):
        with pytest.raises(McpError) as exc:
            _call_segment_tracks(_two_runs_per_entity(), time_col="timestamp")
        assert "timestamp" in _payload(exc.value)["message"]

    def test_entity_column_resolves_case_insensitively(self):
        """Column case differs across storage backends; the case bridge holds."""
        _, storage = _call_segment_tracks(_two_runs_per_entity(), entity_id_col="HULL")
        assert _persisted(storage)["gdf"]["track_id"].nunique() == 4

    def test_storage_read_failure_raises_a_query_error(self):
        with pytest.raises(McpError) as exc:
            _call_segment_tracks(
                _two_runs_per_entity(), read_error=RuntimeError("s3 unavailable")
            )
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.QUERY_ERROR.value
        assert "Failed to read dataset" in payload["message"]
        assert "s3 unavailable" in payload["message"]


class TestTagVisits:
    """TagVisits turns hotspot membership into one row per visit."""

    def test_each_track_yields_one_visit_per_hotspot_entered(self):
        _, storage = _call_tag_visits(_segmented_tracks(), [_HOTSPOT_A, _HOTSPOT_B])
        gdf = _persisted(storage)["gdf"]
        assert len(gdf) == 4, "2 tracks x 2 hotspots"
        assert sorted(gdf["hotspot_index"].unique()) == [0, 1]
        assert gdf.groupby("entity_id")["hotspot_index"].count().to_dict() == {
            "v0": 2,
            "v1": 2,
        }

    def test_output_columns_match_the_documented_visit_schema(self):
        _, storage = _call_tag_visits(_segmented_tracks(), [_HOTSPOT_A, _HOTSPOT_B])
        gdf = _persisted(storage)["gdf"]
        assert list(gdf.columns) == [
            "track_id",
            "entity_id",
            "hotspot_index",
            "entry_time",
            "exit_time",
            "dwell_hours",
            "n_pings",
            "visit_order",
        ]

    def test_dwell_hours_span_the_pings_inside_the_hotspot(self):
        """Four 10-minute-spaced pings inside a box is a half-hour dwell."""
        _, storage = _call_tag_visits(_segmented_tracks(), [_HOTSPOT_A, _HOTSPOT_B])
        gdf = _persisted(storage)["gdf"]
        assert gdf["dwell_hours"].tolist() == pytest.approx([0.5] * 4)
        assert gdf["n_pings"].tolist() == [4, 4, 4, 4]

    def test_visit_order_increases_along_each_track(self):
        _, storage = _call_tag_visits(_segmented_tracks(), [_HOTSPOT_A, _HOTSPOT_B])
        gdf = _persisted(storage)["gdf"]
        first = gdf[gdf["visit_order"] == 0]
        assert set(first["hotspot_index"]) == {0}, "hotspot A is entered first"
        assert set(gdf[gdf["visit_order"] == 1]["hotspot_index"]) == {1}

    def test_summary_reports_visit_and_entity_counts(self):
        _, storage = _call_tag_visits(_segmented_tracks(), [_HOTSPOT_A, _HOTSPOT_B])
        summary = _persisted(storage)["summary"]
        assert "Tagged 4 visits by 2 entities" in summary

    def test_no_hotspots_reports_an_empty_result(self):
        _, storage = _call_tag_visits(_segmented_tracks(), [])
        assert _empty(storage)["summary"] == "No visits detected."

    def test_hotspots_disjoint_from_the_tracks_report_an_empty_result(self):
        elsewhere = {
            "boundary": [(0.0, 0.0), (0.0, 0.1), (0.1, 0.1), (0.1, 0.0), (0.0, 0.0)]
        }
        _, storage = _call_tag_visits(_segmented_tracks(), [elsewhere])
        assert _empty(storage)["summary"] == "No visits detected."

    def test_unknown_latitude_column_raises_an_invocation_error(self):
        with pytest.raises(McpError) as exc:
            _call_tag_visits(
                _segmented_tracks(), [_HOTSPOT_A, _HOTSPOT_B], lat_col="latitude"
            )
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.INVOCATION_ERROR.value
        assert "Visit tagging failed" in payload["message"]
        assert "latitude" in payload["message"]

    def test_hotspot_artifact_load_failure_raises_a_query_error(self):
        with pytest.raises(McpError) as exc:
            _call_tag_visits(
                _segmented_tracks(),
                [_HOTSPOT_A],
                artifact_error=FileNotFoundError("no hotspots.pkl"),
            )
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.QUERY_ERROR.value
        assert "Failed to load inputs" in payload["message"]

    def test_tracks_read_failure_raises_a_query_error(self):
        with pytest.raises(McpError) as exc:
            _call_tag_visits(
                _segmented_tracks(),
                [_HOTSPOT_A],
                read_error=RuntimeError("s3 unavailable"),
            )
        assert "Failed to load inputs" in _payload(exc.value)["message"]


class TestExtractCorridors:
    """ExtractCorridors reduces shared legs to one route per hotspot pair."""

    def test_two_entities_on_the_same_leg_form_one_corridor(self):
        _, storage, _ = _call_extract_corridors(
            _segmented_tracks(), _visits_for_segmented_tracks(), min_entities=2
        )
        gdf = _persisted(storage)["gdf"]
        assert len(gdf) == 1
        row = gdf.iloc[0]
        assert (row["origin"], row["destination"]) == (0, 1)
        assert row["entity_count"] == 2
        assert row["trip_count"] == 2

    def test_median_transit_hours_measure_hotspot_exit_to_next_entry(self):
        """Exit A at 00:30, enter B at 02:40 — 2h10m, reported to 2 decimals."""
        _, storage, _ = _call_extract_corridors(
            _segmented_tracks(), _visits_for_segmented_tracks()
        )
        gdf = _persisted(storage)["gdf"]
        assert gdf.iloc[0]["median_transit_hours"] == pytest.approx(2.17, abs=0.01)

    def test_route_geometry_is_written_in_longitude_latitude_order(self):
        """Corridor routes arrive as (lat, lon); the handler must flip them."""
        _, storage, _ = _call_extract_corridors(
            _segmented_tracks(), _visits_for_segmented_tracks()
        )
        gdf = _persisted(storage)["gdf"]
        line = gdf.iloc[0].geometry
        assert line.geom_type == "LineString"
        lon, lat = line.coords[0]
        assert (lon, lat) == pytest.approx((11.0789, 55.0789), abs=1e-3)
        assert all(10.9 < x < 11.6 for x, _ in line.coords)
        assert all(54.9 < y < 55.6 for _, y in line.coords)

    def test_output_declares_wgs84(self):
        _, storage, _ = _call_extract_corridors(
            _segmented_tracks(), _visits_for_segmented_tracks()
        )
        persisted = _persisted(storage)
        assert persisted["crs"] == "EPSG:4326"
        assert persisted["gdf"].crs.to_string() == "EPSG:4326"

    def test_raw_corridors_are_saved_as_a_companion_artifact(self):
        """ScoreAnomaly reads the unreduced corridor dicts from this artifact."""
        _, _, saver = _call_extract_corridors(
            _segmented_tracks(), _visits_for_segmented_tracks()
        )
        assert saver.await_count == 1
        uri, saved = saver.await_args.args
        assert uri.endswith(".corridors.npz")
        # Read back through the stored format, as ScoreAnomaly does.
        corridors = decode_artifact(encode_artifact(saved))
        assert len(corridors) == 1
        assert corridors[0]["route_coords"], "route waypoints must reach the artifact"
        assert corridors[0]["transit_hours_all"] == pytest.approx(
            [2.1667] * 2, abs=1e-3
        )

    def test_corridor_with_fewer_than_two_waypoints_is_emitted_without_geometry(self):
        """A route too short to draw must still contribute its flow statistics.

        The corridor science is stubbed here: with real inputs a corridor
        always carries a full waypoint set, so this defensive branch in the
        handler is only reachable by supplying a degenerate route directly.
        """
        stub = [
            {
                "origin": 0,
                "destination": 1,
                "vessel_count": 4,
                "trip_count": 9,
                "median_transit_hours": 3.5,
                "route_coords": [[55.0, 11.0]],
            },
            {
                "origin": 1,
                "destination": 0,
                "vessel_count": 2,
                "trip_count": 2,
                "median_transit_hours": 4.0,
                "route_coords": [[55.0, 11.0], [55.5, 11.5]],
            },
        ]
        _, storage, _ = _call_extract_corridors(
            _segmented_tracks(), _visits_for_segmented_tracks(), corridors=stub
        )
        gdf = _persisted(storage)["gdf"]
        assert gdf["corridor_index"].tolist() == [0, 1]
        assert gdf.iloc[0].geometry is None
        assert gdf.iloc[0]["trip_count"] == 9
        assert gdf.iloc[1].geometry.geom_type == "LineString"

    def test_min_entities_above_the_entity_count_reports_an_empty_result(self):
        _, storage, saver = _call_extract_corridors(
            _segmented_tracks(), _visits_for_segmented_tracks(), min_entities=3
        )
        assert _empty(storage)["summary"] == "No corridors found."
        assert saver.await_count == 0, "no artifact for an empty corridor set"

    def test_visits_without_a_second_stop_report_an_empty_result(self):
        """A single visit yields no leg, so no corridor can be formed."""
        visits = _visits_for_segmented_tracks()
        single = visits[visits["visit_order"] == 0].reset_index(drop=True)
        _, storage, _ = _call_extract_corridors(_segmented_tracks(), single)
        assert _empty(storage)["summary"] == "No corridors found."

    def test_empty_visits_frame_reports_an_empty_result(self):
        _, storage, _ = _call_extract_corridors(
            _segmented_tracks(), _visits_for_segmented_tracks().iloc[0:0]
        )
        assert _empty(storage)["summary"] == "No corridors found."

    def test_unknown_time_column_raises_an_invocation_error(self):
        with pytest.raises(McpError) as exc:
            _call_extract_corridors(
                _segmented_tracks(),
                _visits_for_segmented_tracks(),
                time_col="timestamp",
            )
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.INVOCATION_ERROR.value
        assert "Corridor extraction failed" in payload["message"]
        assert "timestamp" in payload["message"]

    def test_absent_speed_column_is_tolerated(self):
        """Speed is optional — a corridor is still produced without it."""
        _, storage, _ = _call_extract_corridors(
            _segmented_tracks(), _visits_for_segmented_tracks(), speed_col="sog"
        )
        assert len(_persisted(storage)["gdf"]) == 1

    def test_read_failure_raises_a_query_error(self):
        with pytest.raises(McpError) as exc:
            _call_extract_corridors(
                _segmented_tracks(),
                _visits_for_segmented_tracks(),
                read_error=RuntimeError("s3 unavailable"),
            )
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.QUERY_ERROR.value
        assert "Failed to load inputs" in payload["message"]


class TestAnalyzeDwell:
    """AnalyzeDwell returns per-hotspot dwell statistics inline, not as a dataset."""

    def test_visit_and_entity_counts_are_reported_per_hotspot(self):
        result = _call_analyze_dwell(_dwell_visits())
        by_index = {h["hotspot_index"]: h for h in result["hotspots"]}
        assert set(by_index) == {0, 1}
        assert by_index[0]["total_visits"] == 12
        assert by_index[0]["unique_entities"] == 4
        assert by_index[0]["visits_per_entity"] == 3.0
        assert by_index[1]["total_visits"] == 3
        assert by_index[1]["visits_per_entity"] == 1.0

    def test_hotspots_are_labelled_by_index_when_no_labels_are_supplied(self):
        result = _call_analyze_dwell(_dwell_visits())
        labels = {h["hotspot_index"]: h["label"] for h in result["hotspots"]}
        assert labels == {0: "hotspot_0", 1: "hotspot_1"}

    def test_dwell_profile_reports_exactly_the_documented_statistics(self):
        """Pin the full key set, not the absence of keys that never appear.

        An earlier version asserted ``"kde_x" not in profile``, which cannot
        fail: ``dwell_profile`` returns eight keys and no KDE curve is among
        them. (The strip at ``tracks.py:378-382`` guards against curves that
        only ``spatial/kinematic.py::profile_region`` produces, so it is a no-op
        on this path.) Asserting the exact set catches both an unexpected
        addition and a silently dropped statistic.
        """
        result = _call_analyze_dwell(_dwell_visits())
        profile = next(
            h["profile"] for h in result["hotspots"] if h["hotspot_index"] == 0
        )
        assert profile is not None, "12 durations is above the profiling minimum"

        assert set(profile) == {
            "modes",
            "n_modes",
            "median_hours",
            "mean_hours",
            "p25_hours",
            "p75_hours",
            "p95_hours",
            "n_samples",
        }
        assert profile["median_hours"] == pytest.approx(6.5)
        assert profile["n_samples"] == 12
        assert profile["p25_hours"] <= profile["median_hours"] <= profile["p75_hours"]
        assert profile["p75_hours"] <= profile["p95_hours"]

    def test_hotspot_below_the_profiling_minimum_reports_a_null_profile(self):
        result = _call_analyze_dwell(_dwell_visits())
        profile = next(
            h["profile"] for h in result["hotspots"] if h["hotspot_index"] == 1
        )
        assert profile is None

    def test_empty_visits_frame_reports_no_hotspots(self):
        result = _call_analyze_dwell(_dwell_visits().iloc[0:0])
        assert result == {"hotspots": []}

    def test_visits_without_hotspot_index_raise_an_invocation_error(self):
        visits = _dwell_visits().drop(columns=["hotspot_index"])
        with pytest.raises(McpError) as exc:
            _call_analyze_dwell(visits)
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.INVOCATION_ERROR.value
        assert "Dwell analysis failed" in payload["message"]

    def test_read_failure_raises_a_query_error(self):
        with pytest.raises(McpError) as exc:
            _call_analyze_dwell(
                _dwell_visits(), read_error=RuntimeError("s3 unavailable")
            )
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.QUERY_ERROR.value
        assert "Failed to load visits" in payload["message"]


class TestBuildODMatrix:
    """BuildODMatrix counts hotspot-to-hotspot flows and derives graph metrics."""

    @staticmethod
    def _small_network() -> dict:
        return _call_build_od_matrix(
            _visit_legs([(0, [0, 1, 2]), (1, [1, 2])]), _hotspot_rows(3)
        )

    def test_consecutive_visits_become_directed_flow_counts(self):
        od = self._small_network()["od_matrix"]
        assert od["matrix"] == [[0, 1, 0], [0, 0, 2], [0, 0, 0]]

    def test_matrix_is_sized_from_the_hotspot_dataset_not_the_visits(self):
        """Hotspot 2 is the highest index visited, but 4 hotspots exist."""
        od = _call_build_od_matrix(_visit_legs([(0, [0, 1])]), _hotspot_rows(4))[
            "od_matrix"
        ]
        assert len(od["matrix"]) == 4
        assert all(len(row) == 4 for row in od["matrix"])

    def test_top_routes_are_ordered_by_descending_flow(self):
        routes = self._small_network()["od_matrix"]["top_routes"]
        assert [(r["origin"], r["destination"], r["count"]) for r in routes] == [
            (1, 2, 2),
            (0, 1, 1),
        ]

    def test_hotspot_stats_report_net_flow_as_outbound_minus_inbound(self):
        stats = {
            s["hotspot_index"]: s
            for s in self._small_network()["od_matrix"]["hotspot_stats"]
        }
        assert (stats[0]["outbound"], stats[0]["inbound"], stats[0]["net_flow"]) == (
            1,
            0,
            1,
        )
        assert stats[1]["net_flow"] == 1
        assert (stats[2]["outbound"], stats[2]["inbound"], stats[2]["net_flow"]) == (
            0,
            2,
            -2,
        )

    def test_network_metrics_describe_the_flow_graph(self):
        net = self._small_network()["network"]
        assert net["n_nodes"] == 3
        assert net["n_edges"] == 2
        assert net["total_flow"] == 3
        assert net["density"] == pytest.approx(2 / 6, abs=1e-4)
        assert net["reciprocity"] == 0.0, "neither edge has a return flow"

    def test_a_revisited_hotspot_keeps_density_within_the_unit_interval(self):
        """A track dwelling at one hotspot across consecutive visits — an
        anchorage or port call — builds a self-loop on the diagonal. Counting it
        in density's numerator but not its denominator reported 1.5 to the agent,
        outside the definition of a density (#746). Self-loops still show up in
        the flow totals; ``n_self_loops`` reconciles the two views.
        """
        result = _call_build_od_matrix(_visit_legs([(0, [0, 0, 1])]), _hotspot_rows(2))
        net = result["network"]

        assert result["od_matrix"]["matrix"] == [[1, 1], [0, 0]]
        assert 0.0 <= net["density"] <= 1.0
        assert net["n_self_loops"] == 1
        assert net["n_edges"] == 2, "the dwell is still counted as flow"
        assert net["density"] == pytest.approx(1 / 2, abs=1e-4)
        assert net["reciprocity"] == 0.0, "the one inter-node leg is one-way"

    def test_networks_above_ten_hotspots_omit_the_matrix(self):
        """A 12x12 matrix is dropped so only the ranked routes are returned."""
        legs = [(i, [i % 12, (i + 1) % 12]) for i in range(12)]
        legs += [(100 + i, [i % 12, (i + 2) % 12]) for i in range(8)]
        result = _call_build_od_matrix(_visit_legs(legs), _hotspot_rows(12))
        assert "matrix" not in result["od_matrix"]
        assert result["network"]["n_nodes"] == 12

    def test_top_routes_are_capped_at_fifteen_entries(self):
        legs = [(i, [i % 12, (i + 1) % 12]) for i in range(12)]
        legs += [(100 + i, [i % 12, (i + 2) % 12]) for i in range(8)]
        result = _call_build_od_matrix(_visit_legs(legs), _hotspot_rows(12))
        assert len(result["od_matrix"]["top_routes"]) == 15

    def test_empty_visits_frame_reports_an_empty_matrix_and_network_error(self):
        result = _call_build_od_matrix(
            _visit_legs([(0, [0, 1])]).iloc[0:0], _hotspot_rows(3)
        )
        assert result["od_matrix"]["matrix"] == []
        assert result["od_matrix"]["top_routes"] == []
        assert result["network"] == {"error": "empty matrix"}

    def test_visits_without_visit_order_raise_an_invocation_error(self):
        visits = _visit_legs([(0, [0, 1, 2])]).drop(columns=["visit_order"])
        with pytest.raises(McpError) as exc:
            _call_build_od_matrix(visits, _hotspot_rows(3))
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.INVOCATION_ERROR.value
        assert "OD matrix failed" in payload["message"]

    def test_read_failure_raises_a_query_error(self):
        with pytest.raises(McpError) as exc:
            _call_build_od_matrix(
                _visit_legs([(0, [0, 1])]),
                _hotspot_rows(3),
                read_error=RuntimeError("s3 unavailable"),
            )
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.QUERY_ERROR.value
        assert "Failed to load inputs" in payload["message"]


class TestWorkerContextRequirement:
    """Every handler refuses to run without a resolved workspace."""

    @pytest.mark.parametrize(
        "invoke",
        [
            lambda: _call_segment_tracks(_two_runs_per_entity(), missing_context=True),
            lambda: _call_tag_visits(
                _segmented_tracks(), [_HOTSPOT_A], missing_context=True
            ),
            lambda: _call_extract_corridors(
                _segmented_tracks(),
                _visits_for_segmented_tracks(),
                missing_context=True,
            ),
            lambda: _call_analyze_dwell(_dwell_visits(), missing_context=True),
            lambda: _call_build_od_matrix(
                _visit_legs([(0, [0, 1])]), _hotspot_rows(3), missing_context=True
            ),
        ],
        ids=[
            "SegmentTracks",
            "TagVisits",
            "ExtractCorridors",
            "AnalyzeDwell",
            "BuildODMatrix",
        ],
    )
    def test_missing_workspace_context_raises_an_auth_error(self, invoke):
        with pytest.raises(McpError) as exc:
            invoke()
        payload = _payload(exc.value)
        assert payload["error_code"] == ErrorCode.AUTH_REQUIRED.value
        assert "no workspace in request" in payload["message"]
