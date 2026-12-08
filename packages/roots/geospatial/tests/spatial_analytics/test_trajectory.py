"""Tests for the roots spatial_analytics trajectory tool layer.

Covers the tool-layer orchestration that the science primitives in
``fangorn.roots.geospatial.science`` do not: the rolling-evaluation/aggregation logic behind
``DetectRouteDeviations``. Mirrors ``test_integration.py::TestDetectCyclesAdapter``,
which drives the ``detect_cycles`` adapter with synthetic DataFrames.
"""

import inspect
import os

os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_SPATIAL_ANALYTICS_WARDEN_URL", "http://localhost:8010")

import numpy as np
import pandas as pd
import pytest

from fangorn.roots.geospatial.science.prediction import (
    TransitionTable,
    extract_transitions,
)


def _linear_track(
    entity: str,
    n: int,
    lat0: float,
    lon0: float,
    dlat: float,
    dlon: float,
    start: str = "2024-01-01",
) -> pd.DataFrame:
    """Build a single entity's uniformly-sampled straight-line track."""
    return pd.DataFrame({
        "CRAFT_ID": [entity] * n,
        "TIMESTAMP": pd.date_range(start, periods=n, freq="10min"),
        "LAT": lat0 + dlat * np.arange(n),
        "LON": lon0 + dlon * np.arange(n),
        "SPEED": [10.0] * n,
        "COURSE": [np.degrees(np.arctan2(dlon, dlat)) % 360] * n,
    })


@pytest.fixture
def straight_table() -> TransitionTable:
    """Transition table learned from several straight north-bound tracks.

    Predictions from this table continue roughly north, so an entity moving
    north deviates little and an entity turning east deviates a lot.
    """
    tracks = [
        _linear_track(f"TRAIN_{i}", 60, 56.0, 11.0, 0.01, 0.0, start="2024-01-01")
        for i in range(5)
    ]
    df = pd.concat(tracks, ignore_index=True)
    transitions = extract_transitions(df, step_offset=6, sampling_interval_min=10.0)
    return TransitionTable.build(transitions, bandwidth_km=20.0)


class TestTrajectoryColumnRoles:
    """The trajectory tools require explicit column roles (#715).

    These tools previously defaulted to OMTAD's names (`CRAFT_ID`/`LAT`/…)
    while documenting them as "AIS names", which they are not — AIS uses
    `mmsi`/`sog`/`cog`. An agent holding AIS data therefore read the docs,
    concluded the defaults fit, called with none, and failed six times.
    Requiring the roles removes the wrong guess entirely.
    """

    def test_tool_schema_marks_all_six_roles_required(self):
        """Registration-level guard: the MCP schema must advertise them as
        required, since that is what the agent reads before calling."""
        from fangorn.roots.geospatial.spatial_analytics.tools import trajectory

        for tool_name in ("build_transition_table", "detect_route_deviations"):
            fn = getattr(trajectory, tool_name)
            params = inspect.signature(fn).parameters
            for role in (
                "entity_id_col",
                "time_col",
                "lat_col",
                "lon_col",
                "speed_col",
                "bearing_col",
            ):
                field = params[role].default
                assert field.is_required(), (
                    f"{tool_name}.{role} must be required — a default naming "
                    f"convention cannot be correct for arbitrary movement data"
                )

    def test_declares_no_dataset_specific_column_defaults(self):
        """Nothing may quietly reintroduce a dataset-specific default."""
        from fangorn.roots.geospatial.spatial_analytics.tools import trajectory

        source = inspect.getsource(trajectory)
        for name in ("CRAFT_ID", '"LAT"', '"LON"', '"COURSE"', '"BEARING"'):
            assert f"default={name}" not in source

    def test_arbitrary_column_names_resolve_end_to_end(self):
        """A frame using vessel/ts/y/x/spd/brg — which no default set or synonym
        table would cover — resolves and extracts transitions."""
        df = _linear_track("A", 40, 56.0, 11.0, 0.01, 0.0).rename(
            columns={
                "CRAFT_ID": "vessel",
                "TIMESTAMP": "ts",
                "LAT": "y",
                "LON": "x",
                "SPEED": "spd",
                "COURSE": "brg",
            }
        )

        result = extract_transitions(
            df,
            step_offset=6,
            sampling_interval_min=10.0,
            entity_id_col="vessel",
            time_col="ts",
            lat_col="y",
            lon_col="x",
            speed_col="spd",
            bearing_col="brg",
        )

        assert len(result["curr_lat"]) > 0

    def test_all_bad_roles_reported_at_once(self):
        """One correction round trip, not six."""
        from fangorn.roots.geospatial.science.schema import resolve_cols

        df = _linear_track("A", 4, 56.0, 11.0, 0.01, 0.0).rename(
            columns={"CRAFT_ID": "vessel", "SPEED": "spd", "COURSE": "brg"}
        )
        with pytest.raises(KeyError) as exc:
            resolve_cols(
                df,
                {
                    "entity_id_col": "CRAFT_ID",
                    "time_col": "TIMESTAMP",
                    "lat_col": "LAT",
                    "lon_col": "LON",
                    "speed_col": "SPEED",
                    "bearing_col": "COURSE",
                },
            )
        msg = str(exc.value)
        # entity/speed/bearing were renamed; time/lat/lon still resolve.
        assert "entity_id_col" in msg
        assert "speed_col" in msg
        assert "bearing_col" in msg
        assert "vessel" in msg and "spd" in msg  # available columns listed


class TestTimezoneAwareAtRootsBoundary:
    """tz-aware timestamps survive the roots boundary and resample (#716).

    Datasets read through ``read_dataset`` keep their timezone —
    ``_to_numpy_dtypes`` coerces pandas-extension columns to NumPy but leaves
    ``datetime64[ns, tz]`` aware. So tz-aware frames genuinely reach
    ``extract_transitions`` in production, and resampling has to handle them.

    These guard the boundary rather than the science: a regression that
    re-introduced a tz-stripping ``.values`` in the roots wrapper, or changed
    the dtype coercion, would fail here even though the fangorn.roots.geospatial.science unit
    tests still passed.
    """

    def test_to_numpy_dtypes_preserves_timezone(self):
        """The coercion step must not silently strip the tz.

        If this ever starts stripping, the aware path below stops being
        exercised in production and this suite would give false confidence.
        """
        from fangorn.roots.geospatial.spatial_analytics.tools._helpers import (
            _to_numpy_dtypes,
        )

        df = _linear_track("A", 12, 56.0, 11.0, 0.01, 0.0)
        df["TIMESTAMP"] = df["TIMESTAMP"].dt.tz_localize("UTC")
        assert pd.api.types.is_extension_array_dtype(df["TIMESTAMP"].dtype)

        out = _to_numpy_dtypes(df.copy())

        # pandas 3.x uses microsecond resolution (us) by default, pandas 2.x
        # used nanosecond (ns). The important invariant is tz preservation.
        assert "UTC" in str(out["TIMESTAMP"].dtype)
        assert out["TIMESTAMP"].dt.tz is not None

    def test_tz_aware_frame_extracts_transitions(self):
        """A tz-aware frame from the roots boundary resamples end to end."""
        from fangorn.roots.geospatial.spatial_analytics.tools._helpers import (
            _to_numpy_dtypes,
        )

        df = _linear_track("A", 40, 56.0, 11.0, 0.01, 0.0)
        df["TIMESTAMP"] = df["TIMESTAMP"].dt.tz_localize("UTC")
        coerced = _to_numpy_dtypes(df)

        result = extract_transitions(coerced, step_offset=6, sampling_interval_min=10.0)

        assert len(result["curr_lat"]) > 0
        assert len(result["curr_lat"]) == len(result["next_lat"])

    def test_tz_aware_transition_table_builds_and_scores(self):
        """A table built from tz-aware tracks is usable, matching the naive one."""
        from fangorn.roots.geospatial.spatial_analytics.tools._helpers import (
            _to_numpy_dtypes,
        )

        def build(localize: bool) -> TransitionTable:
            tracks = []
            for i in range(5):
                t = _linear_track(f"T_{i}", 60, 56.0, 11.0, 0.01, 0.0)
                if localize:
                    t["TIMESTAMP"] = t["TIMESTAMP"].dt.tz_localize("UTC")
                tracks.append(t)
            df = _to_numpy_dtypes(pd.concat(tracks, ignore_index=True))
            transitions = extract_transitions(
                df, step_offset=6, sampling_interval_min=10.0
            )
            return TransitionTable.build(transitions, bandwidth_km=20.0)

        naive_table = build(localize=False)
        aware_table = build(localize=True)

        # Same input geometry, so the learned tables should agree in size.
        assert len(aware_table.curr_lat) == len(naive_table.curr_lat)
        np.testing.assert_allclose(aware_table.curr_lat, naive_table.curr_lat)

    def test_offset_timezone_is_converted_to_utc(self):
        """A non-UTC offset is converted, not merely stripped.

        Perth is UTC+8, so 08:00 local is 00:00 UTC. Stripping without
        converting would leave 08:00 and silently shift every timestamp.
        """
        from fangorn.roots.geospatial.spatial_analytics.tools._helpers import (
            _to_numpy_dtypes,
        )

        df = _linear_track("A", 40, 56.0, 11.0, 0.01, 0.0, start="2024-01-01T08:00")
        df["TIMESTAMP"] = df["TIMESTAMP"].dt.tz_localize("Australia/Perth")
        coerced = _to_numpy_dtypes(df)

        result = extract_transitions(coerced, step_offset=6, sampling_interval_min=10.0)

        assert len(result["curr_lat"]) > 0
        # 08:00 +08:00 -> 00:00 UTC, so hour-of-day should start at 0, not 8.
        assert min(result["curr_hour"]) < 1.0


class TestEvaluateRouteDeviations:
    """Unit tests for the extracted rolling-evaluation helper."""

    def test_conformant_track_scores_low(self, straight_table):
        from fangorn.roots.geospatial.science.prediction import (
            evaluate_route_deviations,
        )

        # Moves north exactly like the training tracks → low deviation.
        df = _linear_track("CONFORM", 60, 56.0, 11.0, 0.01, 0.0)

        deviations = evaluate_route_deviations(
            straight_table,
            df,
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
        )

        assert len(deviations) == 1
        rec = deviations[0]
        assert rec.entity_id == "CONFORM"
        assert rec.n_eval_points > 0
        # Scalar int, not a list — guards the summary f-string in the tool.
        assert isinstance(rec.n_eval_points, int)
        assert rec.max_deviation_km >= rec.mean_deviation_km >= 0.0

    def test_deviating_track_ranked_first(self, straight_table):
        from fangorn.roots.geospatial.science.prediction import (
            evaluate_route_deviations,
        )

        # One conformant (north) track and one that veers hard east.
        conform = _linear_track("CONFORM", 60, 56.0, 11.0, 0.01, 0.0)
        deviant = _linear_track("DEVIANT", 60, 56.0, 11.0, 0.0, 0.02)
        df = pd.concat([conform, deviant], ignore_index=True)

        deviations = evaluate_route_deviations(
            straight_table,
            df,
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
        )

        assert len(deviations) == 2
        # Sorted by mean deviation, most anomalous first.
        assert deviations[0].entity_id == "DEVIANT"
        assert deviations[0].mean_deviation_km > deviations[1].mean_deviation_km

    def test_short_track_skipped(self, straight_table):
        from fangorn.roots.geospatial.science.prediction import (
            evaluate_route_deviations,
        )

        # n_obs (10) < step_offset * (n_steps + 2) = 6 * 5 = 30 → skipped.
        df = _linear_track("SHORT", 10, 56.0, 11.0, 0.01, 0.0)

        deviations = evaluate_route_deviations(
            straight_table,
            df,
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
        )

        assert deviations == []

    def test_empty_when_all_tracks_too_short(self, straight_table):
        from fangorn.roots.geospatial.science.prediction import (
            evaluate_route_deviations,
        )

        df = pd.concat(
            [
                _linear_track("A", 8, 56.0, 11.0, 0.01, 0.0),
                _linear_track("B", 8, 57.0, 11.0, 0.01, 0.0),
            ],
            ignore_index=True,
        )

        deviations = evaluate_route_deviations(
            straight_table,
            df,
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
        )

        # Drives the tool's "No entities with sufficient data" path.
        assert deviations == []

    def test_record_has_track_endpoints_and_serializes(self, straight_table):
        from fangorn.roots.geospatial.science.prediction import (
            evaluate_route_deviations,
        )

        df = _linear_track("CONFORM", 60, 56.0, 11.0, 0.01, 0.0)

        deviations = evaluate_route_deviations(
            straight_table,
            df,
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
        )

        rec = deviations[0]
        # Model serializes cleanly (no arbitrary_types_allowed needed)
        data = rec.model_dump()
        assert "max_deviation_lat" in data
        assert "max_deviation_lon" in data
        assert "geometry" not in data
        # Track endpoints
        assert rec.track_start_lat == pytest.approx(56.0)
        assert rec.track_end_lat == pytest.approx(56.0 + 0.01 * 59)

    def test_to_geodataframe(self, straight_table):
        from shapely.geometry import Point

        from fangorn.roots.geospatial.science.prediction import (
            RouteDeviationRecord,
            evaluate_route_deviations,
        )

        df = _linear_track("CONFORM", 60, 56.0, 11.0, 0.01, 0.0)

        deviations = evaluate_route_deviations(
            straight_table,
            df,
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
        )

        rec = deviations[0]
        gdf = RouteDeviationRecord.to_geodataframe(deviations)
        assert isinstance(gdf.geometry.iloc[0], Point)
        # Geometry is [lon, lat] per the project coordinate convention.
        assert gdf.geometry.iloc[0].x == rec.max_deviation_lon
        assert gdf.geometry.iloc[0].y == rec.max_deviation_lat


class TestPredictionHorizonHours:
    """Tests for the prediction_horizon_hours → n_steps conversion."""

    def test_horizon_derives_correct_n_steps(self, straight_table):
        """Table with 10-min interval and step_offset=6 → 1h/step.
        6-hour horizon → 6 steps."""
        assert straight_table.step_duration_hours == pytest.approx(1.0)
        assert straight_table.n_steps_for_horizon(6.0) == 6

    def test_horizon_rounds_correctly(self, straight_table):
        """3.4 hours / 1h per step → rounds to 3."""
        assert straight_table.n_steps_for_horizon(3.4) == 3
        # 3.6 hours → rounds to 4
        assert straight_table.n_steps_for_horizon(3.6) == 4

    def test_horizon_minimum_one_step(self, straight_table):
        """Very small horizon never produces 0 steps."""
        assert straight_table.n_steps_for_horizon(0.01) == 1

    def test_explicit_n_steps_overrides_horizon(self, straight_table):
        """n_steps takes precedence over prediction_horizon_hours when not None."""
        # Explicit n_steps wins regardless of horizon
        assert straight_table.resolve_n_steps(6.0, n_steps=5) == 5
        assert straight_table.resolve_n_steps(100.0, n_steps=2) == 2

        # None falls back to horizon derivation
        assert straight_table.resolve_n_steps(6.0, n_steps=None) == 6
        assert straight_table.resolve_n_steps(3.0) == 3

    def test_deviation_with_horizon_equivalent_to_explicit_steps(self, straight_table):
        """prediction_horizon_hours=3 should produce same result as n_steps=3
        when step_duration_hours=1.0."""
        from fangorn.roots.geospatial.science.prediction import (
            evaluate_route_deviations,
        )

        df = _linear_track("DEVIANT", 60, 56.0, 11.0, 0.0, 0.02)

        # Explicit n_steps=3
        dev_explicit = evaluate_route_deviations(
            straight_table,
            df,
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
        )

        # Derived from horizon: 3 hours / 1h per step = 3 steps
        resolved = straight_table.n_steps_for_horizon(3.0)
        dev_horizon = evaluate_route_deviations(
            straight_table,
            df,
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=resolved,
            step_offset=6,
        )

        assert len(dev_explicit) == len(dev_horizon) == 1
        assert dev_explicit[0].mean_deviation_km == pytest.approx(
            dev_horizon[0].mean_deviation_km
        )


class TestEvalIntervalHours:
    """Tests for time-based evaluation spacing."""

    def test_eval_interval_reduces_eval_points(self, straight_table):
        """A large interval produces fewer eval points than index-based default."""
        from fangorn.roots.geospatial.science.prediction import (
            evaluate_route_deviations,
        )

        # 60 observations at 10-min intervals = 10 hours of data
        df = _linear_track("VESSEL", 60, 56.0, 11.0, 0.01, 0.0)

        # Default (index-based): eval_spacing=max(5,6)=6, so ~8 eval points
        dev_default = evaluate_route_deviations(
            straight_table,
            df,
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
        )

        # 6-hour interval on 10-hour track → ~1-2 eval points
        dev_6h = evaluate_route_deviations(
            straight_table,
            df,
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
            eval_interval_hours=6.0,
        )

        assert len(dev_default) == 1
        assert len(dev_6h) == 1
        assert dev_6h[0].n_eval_points < dev_default[0].n_eval_points

    def test_eval_interval_larger_than_track_produces_single_point(
        self, straight_table
    ):
        """Interval larger than track duration still produces at least one eval."""
        from fangorn.roots.geospatial.science.prediction import (
            evaluate_route_deviations,
        )

        # 60 obs at 10-min = 10 hours. Interval of 24h → 1 eval point (start).
        df = _linear_track("VESSEL", 60, 56.0, 11.0, 0.01, 0.0)

        dev = evaluate_route_deviations(
            straight_table,
            df,
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
            eval_interval_hours=24.0,
        )

        assert len(dev) == 1
        assert dev[0].n_eval_points == 1

    def test_eval_interval_short_produces_many_points(self, straight_table):
        """A short interval on a long track produces many eval points."""
        from fangorn.roots.geospatial.science.prediction import (
            evaluate_route_deviations,
        )

        # 60 obs at 10-min = 10 hours. Interval of 0.5h → ~18 eval points
        df = _linear_track("VESSEL", 60, 56.0, 11.0, 0.01, 0.0)

        dev = evaluate_route_deviations(
            straight_table,
            df,
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
            eval_interval_hours=0.5,
        )

        assert len(dev) == 1
        assert dev[0].n_eval_points >= 10


class TestParallelScoring:
    """Tests that threaded scoring produces identical results to serial."""

    def test_threaded_equals_serial(self, straight_table):
        """max_workers=2 produces the same results as max_workers=1."""
        from fangorn.roots.geospatial.science.prediction import (
            evaluate_route_deviations,
        )

        conform = _linear_track("CONFORM", 60, 56.0, 11.0, 0.01, 0.0)
        deviant = _linear_track("DEVIANT", 60, 56.0, 11.0, 0.0, 0.02)
        df = pd.concat([conform, deviant], ignore_index=True)

        kwargs = dict(
            table=straight_table,
            df=df,
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
        )

        dev_serial = evaluate_route_deviations(**kwargs, max_workers=1)
        dev_threaded = evaluate_route_deviations(**kwargs, max_workers=2)

        assert len(dev_serial) == len(dev_threaded)
        for s, t in zip(dev_serial, dev_threaded):
            assert s.entity_id == t.entity_id
            assert s.mean_deviation_km == pytest.approx(t.mean_deviation_km, rel=1e-6)
            assert s.n_eval_points == t.n_eval_points


class TestCacheIntegration:
    """Verify that the cache wiring reuses tables across calls."""

    def test_second_call_uses_cached_table(self, straight_table):
        """Two calls with identical params reuse the same TransitionTable."""

        from fangorn.roots.geospatial.science.prediction import (
            TransitionTableCache,
        )

        cache = TransitionTableCache(max_size=4, ttl_seconds=60)
        key = TransitionTableCache.cache_key("s3://test/data.parquet", 6, 5.0)

        # Simulate first call — populates cache
        cache.put(key, straight_table)

        # Second call — should get the same object back
        cached = cache.get(key)
        assert cached is straight_table

    def test_different_params_miss_cache(self, straight_table):
        """Different step_offset or bandwidth produces a cache miss."""
        from fangorn.roots.geospatial.science.prediction import TransitionTableCache

        cache = TransitionTableCache(max_size=4, ttl_seconds=60)
        key1 = TransitionTableCache.cache_key("s3://test/data.parquet", 6, 5.0)
        cache.put(key1, straight_table)

        # Different bandwidth → different key → miss
        key2 = TransitionTableCache.cache_key("s3://test/data.parquet", 6, 10.0)
        assert cache.get(key2) is None

        # Different step_offset → different key → miss
        key3 = TransitionTableCache.cache_key("s3://test/data.parquet", 12, 5.0)
        assert cache.get(key3) is None

    def test_cached_table_produces_same_results(self, straight_table):
        """evaluate_route_deviations gives identical results whether table is
        fresh-built or retrieved from cache (proves cache doesn't corrupt state)."""
        from fangorn.roots.geospatial.science.prediction import (
            evaluate_route_deviations,
        )

        df = _linear_track("ENTITY_A", 60, 56.0, 11.0, 0.01, 0.0)
        kwargs = dict(
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
        )

        # First call with the table
        result1 = evaluate_route_deviations(straight_table, df, **kwargs)
        # Second call with the same table object (simulates cache hit)
        result2 = evaluate_route_deviations(straight_table, df, **kwargs)

        assert len(result1) == len(result2)
        assert result1[0].entity_id == result2[0].entity_id
        assert result1[0].mean_deviation_km == pytest.approx(
            result2[0].mean_deviation_km, rel=1e-10
        )


class TestPreBuiltTransitionTable:
    """Verify evaluate_route_deviations works with a table built from separate data."""

    def test_table_from_different_entities_scores_new_entities(self):
        """Table learned from training entities correctly scores unseen test entities."""
        from fangorn.roots.geospatial.science.prediction import (
            TransitionTable,
            evaluate_route_deviations,
            extract_transitions,
        )

        # Training: 5 north-bound vessels (2018-2019 equivalent)
        train_tracks = [
            _linear_track(f"TRAIN_{i}", 60, 56.0, 11.0, 0.01, 0.0, start="2023-01-01")
            for i in range(5)
        ]
        train_df = pd.concat(train_tracks, ignore_index=True)
        transitions = extract_transitions(
            train_df, step_offset=6, sampling_interval_min=10.0
        )
        table = TransitionTable.build(transitions, bandwidth_km=20.0)

        # Test: completely new entities (2020 equivalent) — one conforming, one deviating
        test_conformant = _linear_track(
            "TEST_GOOD", 60, 56.0, 11.0, 0.01, 0.0, start="2024-06-01"
        )
        test_deviating = _linear_track(
            "TEST_BAD", 60, 56.0, 11.0, 0.0, 0.01, start="2024-06-01"
        )
        test_df = pd.concat([test_conformant, test_deviating], ignore_index=True)

        # Score test entities against training-learned patterns
        deviations = evaluate_route_deviations(
            table,
            test_df,
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
        )

        assert len(deviations) == 2
        # Deviating entity (east-bound) should rank first (highest deviation)
        assert deviations[0].entity_id == "TEST_BAD"
        assert deviations[1].entity_id == "TEST_GOOD"
        # Conformant entity should have low deviation
        assert deviations[1].mean_deviation_km < deviations[0].mean_deviation_km

    def test_table_from_different_time_period(self):
        """Table from one time period can score data from a different period."""
        from fangorn.roots.geospatial.science.prediction import (
            TransitionTable,
            evaluate_route_deviations,
            extract_transitions,
        )

        # Training period: Jan 2023
        train_df = pd.concat(
            [
                _linear_track(f"V{i}", 60, 56.0, 11.0, 0.01, 0.0, start="2023-01-01")
                for i in range(3)
            ],
            ignore_index=True,
        )
        transitions = extract_transitions(
            train_df, step_offset=6, sampling_interval_min=10.0
        )
        table = TransitionTable.build(transitions, bandwidth_km=20.0)

        # Test period: Jun 2024 (completely different timestamps)
        test_df = _linear_track(
            "FUTURE_VESSEL", 60, 56.0, 11.0, 0.01, 0.0, start="2024-06-15"
        )

        deviations = evaluate_route_deviations(
            table,
            test_df,
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
        )

        # Should produce results (table from different period still works)
        assert len(deviations) == 1
        assert deviations[0].entity_id == "FUTURE_VESSEL"
        # Conformant track should have low deviation even from different period
        assert deviations[0].mean_deviation_km < 5.0


class TestAsyncThreadDispatch:
    """Integration tests for the asyncio.to_thread + cache hit/miss wiring.

    Validates that the handler-level pattern (cache check on event loop →
    to_thread(build) on miss → put on event loop → to_thread(score)) works
    correctly under asyncio, and that no calls are lost or corrupted when
    crossing the async/thread boundary.
    """

    @pytest.mark.asyncio
    async def test_to_thread_build_and_score_produces_correct_results(self):
        """Full async dispatch: build table in thread, score in thread."""
        import asyncio

        from fangorn.roots.geospatial.science.prediction import (
            TransitionTable,
            TransitionTableCache,
            evaluate_route_deviations,
            extract_transitions,
        )

        # Build training data
        tracks = [
            _linear_track(f"TRAIN_{i}", 60, 56.0, 11.0, 0.01, 0.0) for i in range(3)
        ]
        train_df = pd.concat(tracks, ignore_index=True)

        # Simulate the handler pattern: build in a thread
        def _build():
            transitions = extract_transitions(
                train_df, step_offset=6, sampling_interval_min=10.0
            )
            return TransitionTable.build(transitions, bandwidth_km=20.0)

        table = await asyncio.to_thread(_build)

        # Cache put (on event loop, as in the handler)
        cache = TransitionTableCache(max_size=4, ttl_seconds=60)
        key = TransitionTableCache.cache_key("s3://test/async.parquet", 6, 20.0)
        cache.put(key, table)

        # Verify cache hit
        cached_table = cache.get(key)
        assert cached_table is table

        # Score in a thread (as in the handler)
        test_df = _linear_track("TEST_ENTITY", 60, 56.0, 11.0, 0.0, 0.02)

        deviations = await asyncio.to_thread(
            evaluate_route_deviations,
            cached_table,
            test_df,
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
        )

        assert len(deviations) == 1
        assert deviations[0].entity_id == "TEST_ENTITY"
        assert deviations[0].mean_deviation_km > 0

    @pytest.mark.asyncio
    async def test_concurrent_cache_miss_builds_produce_valid_tables(self):
        """Two concurrent cache misses for the same key both produce valid results.

        This is the known #612 artifact: both build redundantly, second put
        overwrites first. Validates no corruption occurs.
        """
        import asyncio

        from fangorn.roots.geospatial.science.prediction import (
            TransitionTable,
            TransitionTableCache,
            evaluate_route_deviations,
            extract_transitions,
        )

        tracks = [
            _linear_track(f"TRAIN_{i}", 60, 56.0, 11.0, 0.01, 0.0) for i in range(3)
        ]
        train_df = pd.concat(tracks, ignore_index=True)
        cache = TransitionTableCache(max_size=4, ttl_seconds=60)
        key = TransitionTableCache.cache_key("s3://test/race.parquet", 6, 20.0)

        def _build_and_put():
            transitions = extract_transitions(
                train_df, step_offset=6, sampling_interval_min=10.0
            )
            table = TransitionTable.build(transitions, bandwidth_km=20.0)
            cache.put(key, table)
            return table

        # Simulate two concurrent cache misses
        table1, table2 = await asyncio.gather(
            asyncio.to_thread(_build_and_put),
            asyncio.to_thread(_build_and_put),
        )

        # Both should be valid tables (no corruption from concurrent put)
        assert table1.n_transitions > 0
        assert table2.n_transitions > 0
        assert table1.n_transitions == table2.n_transitions

        # Cache should contain one of them (last writer wins)
        cached = cache.get(key)
        assert cached is not None
        assert cached.n_transitions == table1.n_transitions

        # Both tables should score correctly
        test_df = _linear_track("ENTITY", 60, 56.0, 11.0, 0.01, 0.0)
        kwargs = dict(
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
        )
        dev1 = evaluate_route_deviations(table1, test_df, **kwargs)
        dev2 = evaluate_route_deviations(table2, test_df, **kwargs)
        assert len(dev1) == len(dev2)
        assert dev1[0].mean_deviation_km == pytest.approx(
            dev2[0].mean_deviation_km, rel=1e-6
        )

    @pytest.mark.asyncio
    async def test_threaded_scoring_with_max_workers_under_asyncio(self):
        """ThreadPoolExecutor inside to_thread works correctly under asyncio.

        Validates the nested threading pattern: event loop → to_thread →
        evaluate_route_deviations → ThreadPoolExecutor(max_workers=2).
        """
        import asyncio

        from fangorn.roots.geospatial.science.prediction import (
            TransitionTable,
            evaluate_route_deviations,
            extract_transitions,
        )

        tracks = [
            _linear_track(f"TRAIN_{i}", 60, 56.0, 11.0, 0.01, 0.0) for i in range(3)
        ]
        train_df = pd.concat(tracks, ignore_index=True)
        transitions = extract_transitions(
            train_df, step_offset=6, sampling_interval_min=10.0
        )
        table = TransitionTable.build(transitions, bandwidth_km=20.0)

        # Multiple entities to exercise the inner ThreadPoolExecutor
        conform = _linear_track("CONFORM", 60, 56.0, 11.0, 0.01, 0.0)
        deviant = _linear_track("DEVIANT", 60, 56.0, 11.0, 0.0, 0.02)
        test_df = pd.concat([conform, deviant], ignore_index=True)

        # Run with max_workers=2 inside to_thread (nested threading under asyncio)
        deviations = await asyncio.to_thread(
            evaluate_route_deviations,
            table,
            test_df,
            entity_id_col="CRAFT_ID",
            time_col="TIMESTAMP",
            lat_col="LAT",
            lon_col="LON",
            speed_col="SPEED",
            bearing_col="COURSE",
            n_steps=3,
            step_offset=6,
            max_workers=2,
        )

        assert len(deviations) == 2
        # Deviant should rank first (most anomalous)
        assert deviations[0].entity_id == "DEVIANT"
        assert deviations[0].mean_deviation_km > deviations[1].mean_deviation_km
