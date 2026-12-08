"""Tool-body tests for spatial_analytics — invoking the MCP handlers themselves.

Everything else in this directory tests the science functions *beneath* the
tools, or asserts signature contracts via ``inspect``. Nothing executed a tool
body, which is how ``_guess_entity_col`` survived in three code paths (#715):
the science it called was well tested, the wiring that chose its arguments was
not.

These tests close that gap for the paths where column roles are resolved. They
run in-process with a mocked storage and worker context, following the pattern
established in ``roots/tests/alerts/test_tools.py``.

Two gotchas worth knowing before adding cases here:

1. **Pass every parameter explicitly.** Calling a ``@app.tool``-decorated
   function directly from Python does not resolve its ``Field`` defaults —
   ``h3_resolution`` arrives as a ``FieldInfo`` instance rather than ``4``, and
   surfaces as a baffling ``TypeError: an integer is required`` from a
   downstream library. FastMCP resolves defaults at invocation time; direct
   calls bypass that.
2. **Patch ``get_worker_context`` where it is used** — in
   ``tools._helpers`` — not at its definition in ``fangorn.heartwood.mcp``.
"""

from __future__ import annotations

import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

import geopandas as gpd
import numpy as np
import pandas as pd
import pytest

os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_WARDEN_URL", "http://warden:8010")

from mcp.shared.exceptions import McpError  # noqa: E402

from fangorn.roots.geospatial.spatial_analytics.app import app  # noqa: E402
from fangorn.roots.geospatial.spatial_analytics.config import (  # noqa: E402
    SpatialAnalyticsWorkerConfig,
)
from fangorn.roots.geospatial.spatial_analytics.tools.density import analyze_signal  # noqa: E402
from fangorn.roots.geospatial.spatial_analytics.tools.trajectory import (  # noqa: E402
    build_transition_table,
    detect_route_deviations,
)

from ._state import restore_app_state  # noqa: F401

_PATCH_CTX = (
    "fangorn.roots.geospatial.spatial_analytics.tools._helpers.get_worker_context"
)


def _observations(n: int = 480, *, tz: str | None = None) -> pd.DataFrame:
    """Observations whose columns match no tool's default naming.

    ``hull``/``ts``/``y``/``x``/``spd``/``brg`` deliberately avoid every
    convention in the package, so a test can only pass by mapping roles.
    """
    rs = np.random.RandomState(0)
    times = pd.date_range("2024-01-01", periods=n, freq="1h")
    if tz:
        times = times.tz_localize(tz)
    return pd.DataFrame({
        "hull": [f"v{i % 6}" for i in range(n)],
        "ts": times,
        "y": -25.0 + rs.normal(0, 0.1, n),
        "x": 113.0 + rs.normal(0, 0.1, n),
        "spd": rs.uniform(2, 15, n),
        "brg": rs.uniform(0, 360, n),
    })


def _tracks(n_entities: int = 6, n: int = 60, *, tz: str | None = None) -> pd.DataFrame:
    """Straight north-bound tracks, dense enough for the trajectory minimums."""
    frames = []
    for v in range(n_entities):
        times = pd.date_range("2024-01-01", periods=n, freq="10min")
        if tz:
            times = times.tz_localize(tz)
        frames.append(
            pd.DataFrame({
                "hull": [f"v{v}"] * n,
                "ts": times,
                "y": -25.0 + 0.01 * np.arange(n),
                "x": 113.0 + np.zeros(n),
                "spd": np.full(n, 11.0),
                "brg": np.zeros(n),
            })
        )
    return pd.concat(frames, ignore_index=True)


def _harness(df: pd.DataFrame) -> tuple[MagicMock, MagicMock]:
    """Wire app.state.storage to serve ``df``; return (worker_ctx, dataset)."""
    worker_ctx = MagicMock()
    worker_ctx.workspace_id = "ws-test"
    worker_ctx.log_context.return_value = {}

    storage = MagicMock()
    storage.read_dataset = AsyncMock(return_value=gpd.GeoDataFrame(df))
    storage.persist_and_respond = AsyncMock(return_value=["persisted"])
    storage.get_output_location = MagicMock(return_value="s3://bucket/out.parquet")
    storage.workspace_prefix = MagicMock(return_value="s3://bucket/")
    app.state.storage = storage

    # Use the real settings object rather than a mock: these tools read
    # deviation_max_workers and the cache sizing off it, and the genuine
    # defaults are what production uses.
    app.state.config = SpatialAnalyticsWorkerConfig(
        s3_bucket="test-bucket", warden_url="http://warden:8010"
    )

    dataset = MagicMock()
    dataset.location = "s3://bucket/input.parquet"
    return worker_ctx, dataset


def _call_analyze_signal(
    df: pd.DataFrame,
    dimension: str,
    entity_id_col: str | None,
    *,
    stride_hours: float = 3.0,
):
    worker_ctx, dataset = _harness(df)
    with patch(_PATCH_CTX, return_value=worker_ctx):
        return asyncio.run(
            analyze_signal(
                ctx=MagicMock(),
                dataset=dataset,
                dimension=dimension,
                lat_col="y",
                lon_col="x",
                time_col="ts",
                speed_col="spd",
                bearing_col="brg",
                entity_id_col=entity_id_col,
                stride_hours=stride_hours,
                h3_resolution=4,
            )
        )


def _call_trajectory(tool, df: pd.DataFrame, **overrides):
    worker_ctx, dataset = _harness(df)
    kwargs: dict = dict(
        ctx=MagicMock(),
        dataset=dataset,
        output_title="out",
        entity_id_col="hull",
        time_col="ts",
        lat_col="y",
        lon_col="x",
        speed_col="spd",
        bearing_col="brg",
    )
    if tool is build_transition_table:
        kwargs.update(
            sampling_interval_min=10.0,
            step_offset=6,
            bandwidth_km=5.0,
            max_transitions=150_000,
        )
    else:
        kwargs.update(
            n_anomalies=3,
            prediction_horizon_hours=1.0,
            n_steps=None,
            step_offset=6,
            bandwidth_km=5.0,
            eval_interval_hours=2.0,
            transition_table_dataset=None,
        )
    kwargs.update(overrides)
    with (
        patch(_PATCH_CTX, return_value=worker_ctx),
        patch(
            "fangorn.roots.geospatial.spatial_analytics.tools.trajectory.save_artifact",
            new=AsyncMock(),
        ),
    ):
        return asyncio.run(tool(**kwargs))


class TestTransitionTableRequiresAPopulation:
    """A transition table must be learned from many entities, not one (#758).

    The table's purpose is to say what movement is *normal*, which only means
    something relative to other entities. Built from the single entity being
    asked about, it learns that entity's own path and then predicts the entity
    will follow its own path.

    This is not a theoretical concern. Observed live: a table built from one
    vessel's 28 AIS positions produced a 12-hour prediction implying 26.1 knots
    for a vessel moving at 16.1 — faster than anything in its training data —
    and the tool reported success. The entity count was already in the returned
    summary at the time, and the agent still narrated the result as an
    improvement, which is why this is a hard rejection rather than a warning.
    """

    def test_single_entity_build_is_rejected(self):
        df = _tracks(n_entities=1)
        assert df["hull"].nunique() == 1

        with pytest.raises(McpError) as exc:
            _call_trajectory(build_transition_table, df)

        msg = str(exc.value)
        assert "hull" in msg, "the error should name the column it counted"
        assert "1" in msg, "and report how many entities it found"
        assert "PredictTrajectory" in msg, "and point at the correct workflow"

    def test_the_rejection_names_the_area_filter_remedy(self):
        """The fix is to widen the filter, which the message must say.

        An agent that reads only "needs multiple entities" may retry with a
        different single entity. The remedy is to filter the *area*, not the
        entity.
        """
        with pytest.raises(McpError) as exc:
            _call_trajectory(build_transition_table, _tracks(n_entities=1))
        msg = str(exc.value).lower()
        assert "area" in msg
        assert "not down to one entity" in msg

    @pytest.mark.parametrize("n_entities", [2, 6])
    def test_a_population_builds_normally(self, n_entities):
        """The threshold must not obstruct the legitimate case."""
        assert _call_trajectory(build_transition_table, _tracks(n_entities=n_entities))

    def test_deviation_scoring_rejects_a_lone_entity_when_it_must_learn(self):
        """DetectRouteDeviations learns its own baseline when none is supplied.

        Same defect, same reason: with no `transition_table_dataset` it builds a
        table from the input, so a single-entity input measures that entity's
        deviation from its own path.
        """
        with pytest.raises(McpError) as exc:
            _call_trajectory(detect_route_deviations, _tracks(n_entities=1))

        msg = str(exc.value)
        assert "transition_table_dataset" in msg, (
            "the message should offer the pre-built-table route as the alternative"
        )

    def test_the_entity_count_reaches_the_caller(self):
        """The count must be visible, not only enforced.

        Two entities passes the threshold but is still a thin population. The
        caller can only judge that if the number is in the response.
        """
        call = _call_trajectory(build_transition_table, _tracks(n_entities=2))
        assert call

        storage = app.state.storage
        summary = storage.persist_and_respond.await_args.kwargs["summary"]
        assert "2 entities" in summary, f"entity count missing from summary: {summary}"


class TestAnalyzeSignalEntityRequirement:
    """Only the entity-grouping dimensions require an entity column."""

    @pytest.mark.parametrize("dimension", ["spatial", "distribution", "circular"])
    def test_non_grouping_dimensions_need_no_entity_column(self, dimension):
        """These must not be forced to supply an irrelevant parameter."""
        result = _call_analyze_signal(_observations(), dimension, None)
        assert result

    @pytest.mark.parametrize("dimension", ["trend", "periodicity"])
    def test_grouping_dimensions_raise_without_entity_column(self, dimension):
        with pytest.raises(McpError) as exc:
            _call_analyze_signal(_observations(), dimension, None)
        msg = str(exc.value)
        assert dimension in msg, "the error must name the dimension that needed it"
        assert "entity_id_col" in msg, "and the parameter to pass"

    @pytest.mark.parametrize("dimension", ["trend", "periodicity"])
    def test_grouping_dimensions_succeed_with_entity_column(self, dimension):
        result = _call_analyze_signal(_observations(), dimension, "hull")
        assert result

    def test_a_known_daily_cycle_is_reported_as_twenty_four_hours(self):
        """An absolute oracle for the time binning, not a relative one.

        ``stride_hours`` does two jobs: it sets the ``pd.Timedelta`` that bins
        observations, and it is passed to ``analyze_periodicity`` as the spacing
        of the resulting series. If the binning is altered without the label
        following, the detected period is scaled by the same factor — a real 24h
        cycle would be reported as 12h or 48h.

        Comparing two strides against each other cannot catch that, because a
        factor applied to both leaves them still unequal. Asserting the physical
        answer can.
        """
        import json

        # Activity concentrated in a 6-hour window each day for 20 days.
        rows = []
        base = pd.Timestamp("2024-01-01")
        for day in range(20):
            for hour in range(0, 24):
                # Heavier presence around midday, light overnight.
                n_entities = 4 if 9 <= hour <= 15 else 1
                for e in range(n_entities):
                    rows.append({
                        "hull": f"v{e}",
                        "ts": base + pd.Timedelta(days=day, hours=hour),
                        "y": -25.0,
                        "x": 113.0,
                        "spd": 8.0,
                        "brg": 90.0,
                    })
        df = pd.DataFrame(rows)

        payload = json.loads(
            _call_analyze_signal(df, "periodicity", "hull", stride_hours=3.0)[0].text
        )
        periods = payload.get("periods") or []
        assert periods, "a strong daily cycle must produce at least one period"

        dominant = periods[0]["period_hours"]
        assert dominant == pytest.approx(24.0, rel=0.2), (
            f"a 24h cycle should be reported near 24h, got {dominant}h — a scaled "
            f"value indicates the bin width and its label disagree"
        )

    def test_entity_column_resolves_case_insensitively(self):
        """Case differences are bridged; meanings are not inferred."""
        assert _call_analyze_signal(_observations(), "trend", "HULL")

    def test_unknown_entity_column_raises(self):
        """A name that is not in the frame must error, never fall back."""
        with pytest.raises((McpError, KeyError)):
            _call_analyze_signal(_observations(), "trend", "mmsi")


class TestTrajectoryToolsEndToEnd:
    """#715 and #716 together, through the tool body.

    The trajectory path needed both fixes: column roles must resolve for the
    call to start, and tz-aware timestamps must resample for it to finish.
    """

    @pytest.mark.parametrize(
        "tool",
        [build_transition_table, detect_route_deviations],
        ids=lambda t: t.__name__,
    )
    def test_odd_column_names_with_tz_aware_timestamps(self, tool):
        df = _tracks(tz="UTC")
        assert df["ts"].dt.tz is not None
        assert _call_trajectory(tool, df)

    @pytest.mark.parametrize(
        "tool",
        [build_transition_table, detect_route_deviations],
        ids=lambda t: t.__name__,
    )
    def test_odd_column_names_with_naive_timestamps(self, tool):
        assert _call_trajectory(tool, _tracks())

    def test_non_utc_offset_converts_to_utc(self):
        """Perth is UTC+8; the resampler must convert rather than strip."""
        assert _call_trajectory(build_transition_table, _tracks(tz="Australia/Perth"))

    def test_all_unresolved_roles_reported_in_one_call(self):
        """One round trip corrects the call, rather than six."""
        with pytest.raises((McpError, KeyError)) as exc:
            _call_trajectory(
                build_transition_table,
                _tracks(),
                entity_id_col="CRAFT_ID",
                time_col="TIMESTAMP",
                lat_col="LAT",
                lon_col="LON",
                speed_col="SPEED",
                bearing_col="BEARING",
            )
        msg = str(exc.value)
        for param in (
            "entity_id_col",
            "time_col",
            "lat_col",
            "lon_col",
            "speed_col",
            "bearing_col",
        ):
            assert param in msg, f"{param} missing from the batched error"
        for col in ("hull", "ts", "y", "x", "spd", "brg"):
            assert col in msg, "available columns must be listed"

    def test_partially_wrong_roles_report_only_the_failures(self):
        with pytest.raises((McpError, KeyError)) as exc:
            _call_trajectory(
                build_transition_table, _tracks(), speed_col="SOG", bearing_col="COG"
            )
        msg = str(exc.value)
        assert "speed_col" in msg and "bearing_col" in msg
        assert "lat_col" not in msg, "roles that resolved must not be reported"


class TestEntityScoping:
    """`entity_ids` narrows scoring without narrowing the baseline.

    Observed live: asked whether one named vessel had deviated, the agent had no
    way to scope the call, so it asked for the top 20 and then the top 100. The
    vessel appeared in neither and it concluded the vessel had not deviated —
    when in fact a coarse eval stride meant the question had never been asked.
    An absent entity and an unremarkable one were indistinguishable.

    The property that matters is the split: the transition table must still be
    learned from every entity, because a baseline built from only the scored
    entities compares them against their own behaviour and can never find them
    unusual. That is the same circularity the population guard prevents.
    """

    @staticmethod
    def _scored_entities() -> set[str]:
        gdf = app.state.storage.persist_and_respond.await_args.kwargs["gdf"]
        return {str(v) for v in gdf["entity_id"]}

    def test_scopes_scoring_to_the_named_entities(self):
        assert _call_trajectory(
            detect_route_deviations, _tracks(n_entities=6), entity_ids=["v0", "v2"]
        )
        assert self._scored_entities() == {"v0", "v2"}

    def test_omitting_it_scores_every_entity(self):
        assert _call_trajectory(
            detect_route_deviations, _tracks(n_entities=6), n_anomalies=10
        )
        assert self._scored_entities() == {f"v{i}" for i in range(6)}

    def test_a_single_entity_is_allowed_because_the_baseline_is_the_population(self):
        """The population guard must read the dataset, not the scored subset.

        Scoring one entity is the story this exists for. It must not trip the
        multi-entity requirement, which is about where the baseline comes from.
        """
        assert _call_trajectory(
            detect_route_deviations, _tracks(n_entities=6), entity_ids=["v3"]
        )
        assert self._scored_entities() == {"v3"}

    def test_unknown_entities_fail_loudly(self):
        """Silently scoring nothing would read as 'this entity is normal'."""
        with pytest.raises(McpError) as exc:
            _call_trajectory(
                detect_route_deviations, _tracks(), entity_ids=["not-a-vessel"]
            )
        assert "not-a-vessel" in str(exc.value)

    def test_partially_unknown_entities_still_score_the_known_ones(self):
        assert _call_trajectory(
            detect_route_deviations, _tracks(), entity_ids=["v1", "not-a-vessel"]
        )
        assert self._scored_entities() == {"v1"}


class TestProfileEntityTracksColumn:
    """ProfileEntity reads upstream tool output, not raw observations.

    TagVisits normalises its entity column to ``entity_id`` and the profiler
    groups the visits frame by that literal. SegmentTracks does NOT normalise:
    its output is one row per input observation with ``track_id`` appended, so
    every other column keeps the source data's own name. ``entity_id_col``
    addresses that tracks frame, which means no fixed default can be right —
    and it is optional, because an entity's tracks are also reachable through
    ``track_id``.
    """

    @staticmethod
    def _visits() -> pd.DataFrame:
        return pd.DataFrame({
            "track_id": [0, 0, 1],
            "entity_id": ["A", "A", "B"],
            "hotspot_index": [0, 1, 0],
            "entry_time": pd.to_datetime(["2024-01-01", "2024-01-02", "2024-01-03"]),
            "exit_time": pd.to_datetime([
                "2024-01-01T06",
                "2024-01-02T06",
                "2024-01-03T06",
            ]),
            "dwell_hours": [6.0, 6.0, 6.0],
            "n_pings": [10, 10, 10],
            "visit_order": [0, 1, 0],
        })

    @staticmethod
    def _segment_tracks_output() -> pd.DataFrame:
        """What SegmentTracks emits: the source columns plus track_id."""
        return pd.DataFrame({
            "hull": ["A", "B"],
            "ts": pd.to_datetime(["2024-01-01", "2024-01-03"]),
            "y": [55.0, 56.0],
            "x": [11.0, 12.0],
            "speed": [9.0, 10.0],
            "track_id": [0, 1],
        })

    def _call(self, entity_id_col: str | None):
        from fangorn.roots.geospatial.spatial_analytics.tools.anomaly import (
            profile_entity_tool,
        )

        worker_ctx, visits_ds = _harness(self._visits())
        tracks_ds = MagicMock()
        tracks_ds.location = "s3://bucket/tracks.parquet"
        app.state.storage.read_dataset = AsyncMock(
            side_effect=[
                gpd.GeoDataFrame(self._visits()),
                gpd.GeoDataFrame(self._segment_tracks_output()),
            ]
        )
        with patch(_PATCH_CTX, return_value=worker_ctx):
            return asyncio.run(
                profile_entity_tool(
                    ctx=MagicMock(),
                    visits_dataset=visits_ds,
                    entity_id="A",
                    tracks_dataset=tracks_ds,
                    speed_col="speed",
                    entity_id_col=entity_id_col,
                )
            )

    def test_profiles_an_entity_without_an_entity_column_argument(self):
        """The track_id join covers the case where the column is not named."""
        assert self._call(None)

    def test_profiles_an_entity_when_the_tracks_column_is_named(self):
        assert self._call("hull")

    def test_naming_the_tracks_column_and_omitting_it_agree(self):
        """Both routes select the same entity, so results must match."""
        import json

        named = json.loads(self._call("hull")[0].text)
        fallback = json.loads(self._call(None)[0].text)
        assert named == fallback
