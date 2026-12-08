"""Tests for signal analysis, entity scoring, dwell, and region profiling."""

import numpy as np
import pandas as pd
import pytest

from fangorn.roots.geospatial.science.density.region import profile_region
from fangorn.roots.geospatial.science.movement.dwell import dwell_analysis
from fangorn.roots.geospatial.science.scoring.entity import (
    profile_entity,
    score_entity_population,
)
from fangorn.roots.geospatial.science.signal import (
    analyze_circular,
    analyze_distribution,
    analyze_periodicity,
    analyze_spatial,
    analyze_trend,
    classify_period_relationships,
    estimate_bandwidth,
)


class TestSignalAnalysis:
    def test_analyze_periodicity_detects_daily(self):
        # Synthetic signal with 24h period at 3h stride
        rng = np.random.default_rng(42)
        hours = np.arange(0, 720, 3.0)  # 30 days at 3h stride
        signal = np.sin(2 * np.pi * hours / 24.0) + rng.normal(0, 0.3, len(hours))
        result = analyze_periodicity(signal, stride_hours=3.0)
        assert result["n_periods"] > 0
        # Should detect ~24h period
        top = result["dominant_period"]
        assert 20 < top["period_hours"] < 28

    def test_analyze_periodicity_no_signal(self):
        rng = np.random.default_rng(42)
        noise = rng.normal(0, 1, 100)
        result = analyze_periodicity(noise, stride_hours=1.0)
        # Noise should produce few/no significant periods
        if result["n_periods"] > 0:
            assert result["periods"].iloc[0]["pvalue"] > 0.01

    def test_analyze_periodicity_short_series(self):
        result = analyze_periodicity(np.array([1.0, 2.0, 3.0]))
        assert result["n_periods"] == 0

    def test_analyze_spatial_basic(self):
        rng = np.random.default_rng(42)
        lats = rng.normal(55.0, 0.1, 200)
        lons = rng.normal(11.0, 0.1, 200)
        result = analyze_spatial(lats, lons)
        assert result["bandwidth_km"] > 0
        assert "adaptive" in result
        assert "kernel_params" in result

    def test_analyze_distribution_normal(self):
        rng = np.random.default_rng(42)
        vals = rng.normal(10, 2, 200)
        result = analyze_distribution(vals)
        assert not result["log_transform"]  # Normal data shouldn't need log
        assert result["bandwidth"] > 0

    def test_analyze_distribution_skewed(self):
        rng = np.random.default_rng(42)
        vals = rng.lognormal(2, 1, 200)
        result = analyze_distribution(vals)
        assert result["log_transform"]  # Log-normal should trigger log

    def test_analyze_circular_concentrated(self):
        rng = np.random.default_rng(42)
        angles = rng.normal(90, 10, 100) % 360  # Concentrated around 90°
        result = analyze_circular(angles)
        assert result["R1"] > 0.8
        assert 80 < result["circular_mean"] < 100
        assert result["kappa"] > 2.0

    def test_analyze_circular_uniform(self):
        angles = np.linspace(0, 360, 100, endpoint=False)
        result = analyze_circular(angles)
        assert result["R1"] < 0.1
        assert result["kappa"] < 1.0

    def test_analyze_trend_increasing(self):
        vals = np.linspace(1, 100, 200) + np.random.default_rng(42).normal(0, 5, 200)
        result = analyze_trend(vals, stride_hours=1.0)
        assert result["slope_pct_month"] > 0
        assert "kernel_params" in result

    def test_estimate_bandwidth(self):
        rng = np.random.default_rng(42)
        vals = rng.normal(0, 5, 200)
        result = estimate_bandwidth(vals)
        assert 1.0 < result["bandwidth"] < 3.0  # Scott's rule: σ * n^(-1/5)

    def test_classify_period_relationships_harmonics(self):
        result = classify_period_relationships([24.0, 12.0, 8.0])
        assert result["all_harmonics"]
        assert result["composition"] == "additive"

    def test_classify_period_relationships_independent(self):
        result = classify_period_relationships([24.0, 168.0])  # daily + weekly
        assert not result["all_harmonics"]
        assert result["composition"] == "multiplicative"


class TestEntityScoring:
    @pytest.fixture
    def visits_df(self):
        rng = np.random.default_rng(42)
        n = 30
        times = pd.date_range("2024-01-01", periods=n, freq="6h")
        return pd.DataFrame({
            "track_id": list(range(n)),
            "entity_id": rng.choice(["A", "B", "C"], n),
            "hotspot_index": rng.choice([0, 1, 2], n),
            "entry_time": times,
            "exit_time": times + pd.Timedelta(hours=2),
            "dwell_hours": rng.uniform(0.5, 4.0, n),
            "n_pings": rng.integers(3, 20, n),
            "visit_order": [0] * n,
        })

    def test_profile_entity(self, visits_df):
        result = profile_entity(visits_df, entity_id="A")
        assert result["entity_id"] == "A"
        assert result["n_visits"] > 0
        assert "dwell" in result
        assert "hotspot_visits" in result

    def test_profile_entity_not_found(self, visits_df):
        result = profile_entity(visits_df, entity_id="NONEXISTENT")
        assert "error" in result

    def test_score_entity_population(self, visits_df):
        result = score_entity_population(visits_df, min_visits=3)
        assert len(result) > 0
        assert "composite_score" in result.columns

    def test_profile_entity_with_named_columns_and_tracks(self, visits_df):
        """``*_col`` overrides resolve non-default column names in tracks_df."""
        rng = np.random.default_rng(99)
        # Build tracks_df with non-default column names
        track_ids = visits_df[visits_df["entity_id"] == "A"]["track_id"].values
        n_rows = len(track_ids) * 10
        tracks_df = pd.DataFrame({
            "vessel_id": ["A"] * n_rows,
            "track_id": np.repeat(track_ids, 10),
            "knots": rng.uniform(5.0, 15.0, n_rows),
        })

        result = profile_entity(
            visits_df,
            entity_id="A",
            tracks_df=tracks_df,
            entity_id_col="vessel_id",
            speed_col="knots",
        )

        assert "speed" in result
        assert result["speed"]["median"] > 0
        assert 5.0 <= result["speed"]["median"] <= 15.0

    def test_score_entity_population_with_named_speed_column(self, visits_df):
        """``speed_col`` resolves the speed column in population scoring."""
        rng = np.random.default_rng(99)
        # Build tracks with non-default speed column
        all_track_ids = visits_df["track_id"].unique()
        n_rows = len(all_track_ids) * 5
        tracks_df = pd.DataFrame({
            "track_id": np.repeat(all_track_ids, 5),
            "sog": rng.uniform(8.0, 20.0, n_rows),
        })

        result = score_entity_population(
            visits_df, tracks_df=tracks_df, min_visits=3, speed_col="sog"
        )

        assert len(result) > 0
        assert "median_speed" in result.columns
        assert result["median_speed"].notna().any()


class TestProfileEntityTracksColumn:
    """``entity_id_col`` is optional because ``track_id`` can carry the join.

    SegmentTracks emits one row per input observation with ``track_id``
    appended; every other column keeps the source data's own name. So a tracks
    frame's entity column is whatever the observations called it (``mmsi``,
    ``hull``, ``vessel``…) and ``profile_entity`` must work without being told.
    When the name is omitted it matches an entity's tracks through the
    ``track_id`` values on that entity's visits instead.

    Lives here because this is a property of ``profile_entity``. The roots
    package asserts the tool parameter's *declaration* separately
    (``test_entity_column_required.py``) and the same invariant through the MCP
    handler (``test_tool_invocation.py``); before #742 it also carried a
    duplicate of these two tests with copy-pasted fixtures.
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
        """What SegmentTracks emits: source columns plus track_id.

        ``hull`` is the entity column and no default would guess it. Speeds
        differ per entity so a join on the wrong entity is visible in the
        result rather than coincidentally equal.
        """
        return pd.DataFrame({
            "hull": ["A", "B"],
            "ts": pd.to_datetime(["2024-01-01", "2024-01-03"]),
            "y": [55.0, 56.0],
            "x": [11.0, 12.0],
            "speed": [9.0, 10.0],
            "track_id": [0, 1],
        })

    def test_omitted_entity_column_profiles_through_the_track_id_join(self):
        result = profile_entity(
            self._visits(),
            "A",
            tracks_df=self._segment_tracks_output(),
            entity_id_col=None,
        )
        assert "speed" in result, "the track_id fallback must still yield kinematics"

    def test_supplied_entity_column_profiles_the_same_entity(self):
        """Naming the real column and relying on the fallback must agree."""
        visits, tracks = self._visits(), self._segment_tracks_output()
        named = profile_entity(visits, "A", tracks_df=tracks, entity_id_col="hull")
        fallback = profile_entity(visits, "A", tracks_df=tracks, entity_id_col=None)
        assert named["speed"] == fallback["speed"]

    def test_the_join_selects_the_requested_entity_not_every_track(self):
        """Both routes must isolate A's speed (9.0), not pool A and B.

        Without this, the two tests above would still pass if the join silently
        matched every track — they would simply agree on the same wrong answer.
        """
        visits, tracks = self._visits(), self._segment_tracks_output()
        for entity_id_col in (None, "hull"):
            result = profile_entity(
                visits, "A", tracks_df=tracks, entity_id_col=entity_id_col
            )
            assert result["speed"]["median"] == 9.0, (
                f"entity_id_col={entity_id_col!r} pooled B's tracks into A"
            )


class TestDwellAnalysis:
    def test_dwell_analysis_per_hotspot(self):
        rng = np.random.default_rng(42)
        visits = pd.DataFrame({
            "hotspot_index": [0] * 15 + [1] * 10,
            "entity_id": rng.choice(["A", "B", "C"], 25),
            "dwell_hours": rng.lognormal(0.5, 0.5, 25),
        })
        result = dwell_analysis(visits)
        assert len(result) == 2
        assert result[0]["hotspot_index"] == 0
        assert result[0]["total_visits"] == 15
        assert result[0]["profile"] is not None  # Enough data for KDE

    def test_dwell_analysis_empty(self):
        visits = pd.DataFrame(columns=["hotspot_index", "entity_id", "dwell_hours"])
        result = dwell_analysis(visits)
        assert result == []


class TestKinematicProfiling:
    def test_profile_region_basic(self):
        rng = np.random.default_rng(42)
        n = 50
        df = pd.DataFrame({
            "SPEED": rng.normal(12, 3, n),
            "COURSE": rng.normal(90, 30, n) % 360,
            "LAT": rng.normal(55.0, 0.01, n),
            "LON": rng.normal(11.0, 0.01, n),
        })
        result = profile_region(df)
        assert result["n_obs"] == 50
        assert result["speed_profile"] is not None
        assert result["bearing_profile"] is not None
        assert result["speed_profile"]["n_modes"] >= 1

    def test_profile_region_insufficient_data(self):
        df = pd.DataFrame({
            "SPEED": [10.0, 11.0],
            "COURSE": [90.0, 91.0],
            "LAT": [55.0, 55.1],
            "LON": [11.0, 11.1],
        })
        result = profile_region(df)
        assert result["speed_profile"] is None  # < 20 obs


class TestTopLevelReExports:
    """Verify the fangorn.roots.geospatial.science top-level re-exports work."""

    def test_core_classes(self):
        from fangorn.roots.geospatial.science import (
            Kernel,
            ProductKDE,
            SpatialKernel,
        )

        assert ProductKDE is not None
        assert issubclass(SpatialKernel, Kernel)

    def test_density_functions(self):
        from fangorn.roots.geospatial.science import find_hotspots

        assert callable(find_hotspots)

    def test_movement_functions(self):
        from fangorn.roots.geospatial.science import (
            segment_tracks,
        )

        assert callable(segment_tracks)

    def test_scoring_functions(self):
        from fangorn.roots.geospatial.science import score_presence

        assert callable(score_presence)

    def test_spatial_functions(self):
        from fangorn.roots.geospatial.science import (
            haversine,
        )

        assert callable(haversine)

    def test_network_functions(self):
        from fangorn.roots.geospatial.science import od_matrix

        assert callable(od_matrix)

    def test_metrics(self):
        from fangorn.roots.geospatial.science import pai

        assert callable(pai)
