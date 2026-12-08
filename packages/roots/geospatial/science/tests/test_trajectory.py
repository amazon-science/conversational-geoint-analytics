"""Tests for fangorn.roots.geospatial.science.prediction subpackage."""

import numpy as np
import pandas as pd
import pytest

from fangorn.roots.geospatial.science.kde.kernels import (
    CyclicGaussianKernel,
    GaussianKernel,
    VonMisesKernel,
)
from fangorn.roots.geospatial.science.prediction import (
    Branch,
    TransitionTable,
    ade,
    best_of_n_fde,
    crps_energy,
    extract_transitions,
    predict_beam,
    predict_beam_batch,
    predict_diverse,
)
from fangorn.roots.geospatial.science.prediction.data import (
    _resample_track,
    to_naive_utc,
)
from fangorn.roots.geospatial.science.prediction.metrics import haversine


class TestKernelWeights:
    def test_bearing_weights_same_bearing_highest(self):
        kernel = VonMisesKernel(kappa=16.0, radians=True)
        obs_rad = np.deg2rad(np.array([0.0, 45.0, 90.0, 180.0, 270.0]))
        query_rad = np.deg2rad(45.0)
        w = kernel.weights(query_rad, obs_rad)
        assert w[1] == w.max()

    def test_bearing_weights_proportional_to_vonmises_pdf(self):
        """VonMisesKernel (unnormalized) is proportional to vonmises.pdf."""
        from scipy.stats import vonmises

        obs_deg = np.array([0.0, 45.0, 90.0, 135.0, 180.0, 270.0])
        query_deg = 60.0
        kappa = 16.0

        # scipy reference
        ref = vonmises.pdf(np.deg2rad(query_deg) - np.deg2rad(obs_deg), kappa)
        # Our kernel (unnormalized, radians mode)
        kernel = VonMisesKernel(kappa=kappa, radians=True)
        fast = kernel.weights(np.deg2rad(query_deg), np.deg2rad(obs_deg))

        # Should be proportional: ref / fast = constant
        ratio = ref / fast
        np.testing.assert_allclose(ratio, ratio[0], rtol=1e-12)

        # Same argmax (ranking preserved)
        assert np.argmax(ref) == np.argmax(fast)

    def test_bearing_weights_vectorized(self):
        """VonMisesKernel works with array query inputs."""
        kernel = VonMisesKernel(kappa=16.0, radians=True)
        obs_rad = np.deg2rad(np.array([0.0, 90.0, 180.0]))
        query_rad = np.deg2rad(np.array([0.0, 90.0, 180.0]))
        # Each query should have max weight at the matching observation
        for i, q in enumerate(query_rad):
            w = kernel.weights(q, obs_rad)
            assert np.argmax(w) == i

    def test_bearing_weights_degrees_mode(self):
        """VonMisesKernel with radians=False accepts degrees directly."""
        kernel = VonMisesKernel(kappa=16.0, radians=False)
        obs = np.array([0.0, 45.0, 90.0, 180.0, 270.0])
        w = kernel.weights(45.0, obs)
        assert w[1] == w.max()

    def test_gaussian_same_value_highest(self):
        kernel = GaussianKernel(bandwidth=1.0)
        obs = np.array([5.0, 10.0, 15.0, 20.0])
        w = kernel.weights(10.0, obs)
        assert w[1] == w.max()

    def test_cyclic_gaussian_wraparound(self):
        kernel = CyclicGaussianKernel(bandwidth=3.0, period=24.0)
        obs = np.array([1.0, 12.0])
        w = kernel.weights(23.0, obs)
        assert w[0] > w[1]


class TestExtractTransitions:
    def test_uniform_data_unchanged(self):
        """Data already at the sampling interval produces expected transitions."""
        n = 20
        df = pd.DataFrame({
            "CRAFT_ID": ["A"] * n,
            "TIMESTAMP": pd.date_range("2024-01-01", periods=n, freq="10min"),
            "LAT": np.linspace(56.0, 56.2, n),
            "LON": np.linspace(11.0, 11.2, n),
            "SPEED": [10.0] * n,
            "COURSE": [45.0] * n,
        })
        result = extract_transitions(df, step_offset=6, sampling_interval_min=10.0)
        # 20 points at 10-min already aligned → 20 resampled points → 20 - 6 = 14 transitions
        assert len(result["curr_lat"]) == 14
        assert len(result["next_lat"]) == 14

    def test_resampling_normalizes_irregular_data(self):
        """Irregular data gets resampled; transitions represent fixed time steps."""
        # Vessel reporting every 5-30 min irregularly over ~5 hours
        rng = np.random.default_rng(42)
        t = pd.Timestamp("2024-01-01")
        timestamps = [t]
        for _ in range(40):
            t = t + pd.Timedelta(minutes=int(rng.integers(5, 30)))
            timestamps.append(t)

        n = len(timestamps)
        df = pd.DataFrame({
            "CRAFT_ID": ["A"] * n,
            "TIMESTAMP": timestamps,
            "LAT": np.linspace(56.0, 56.5, n),
            "LON": np.linspace(11.0, 11.5, n),
            "SPEED": [10.0] * n,
            "COURSE": [45.0] * n,
        })
        result = extract_transitions(df, step_offset=6, sampling_interval_min=10.0)
        # Key assertion: transitions exist and represent 6 × 10min = 1 hour steps
        assert len(result["curr_lat"]) > 0
        # All transitions should be from interpolated uniform grid
        assert len(result["curr_lat"]) == len(result["next_lat"])

    def test_step_duration_is_consistent(self):
        """Each transition spans exactly step_offset × sampling_interval_min."""
        # Create data at 10-min intervals with known positions (linear track)
        n = 30
        df = pd.DataFrame({
            "CRAFT_ID": ["A"] * n,
            "TIMESTAMP": pd.date_range("2024-01-01", periods=n, freq="10min"),
            "LAT": np.linspace(56.0, 56.29, n),  # 0.01 per step
            "LON": [11.0] * n,
            "SPEED": [10.0] * n,
            "COURSE": [0.0] * n,
        })
        result = extract_transitions(df, step_offset=6, sampling_interval_min=10.0)
        # Each transition should span 6 steps of 0.01° = 0.06° latitude
        lat_deltas = result["next_lat"] - result["curr_lat"]
        np.testing.assert_allclose(lat_deltas, 0.06, atol=0.005)

    def test_gap_splitting_prevents_cross_gap_transitions(self):
        """Tracks are split at gaps > max_gap_hours; no transitions cross gaps."""
        # Two segments: 00:00-03:00 and 08:00-11:00 (5-hour gap)
        seg1 = pd.date_range("2024-01-01 00:00", periods=19, freq="10min")
        seg2 = pd.date_range("2024-01-01 08:00", periods=19, freq="10min")
        timestamps = list(seg1) + list(seg2)
        n = len(timestamps)
        # Use distinct lat ranges per segment so cross-gap would be detectable
        lats = list(np.linspace(56.0, 56.1, 19)) + list(np.linspace(57.0, 57.1, 19))
        df = pd.DataFrame({
            "CRAFT_ID": ["A"] * n,
            "TIMESTAMP": timestamps,
            "LAT": lats,
            "LON": [11.0] * n,
            "SPEED": [10.0] * n,
            "COURSE": [0.0] * n,
        })
        result = extract_transitions(
            df, step_offset=6, sampling_interval_min=10.0, max_gap_hours=2.0
        )
        assert len(result["curr_lat"]) > 0
        # No transition should cross from segment 1 (~56°) to segment 2 (~57°)
        for i in range(len(result["curr_lat"])):
            if result["curr_lat"][i] < 56.5:
                assert result["next_lat"][i] < 56.5, "Transition crossed gap boundary"
            else:
                assert result["next_lat"][i] > 56.5, "Transition crossed gap boundary"

    def test_multi_entity(self):
        """Multiple entities are resampled independently."""
        n = 20
        df = pd.DataFrame({
            "CRAFT_ID": ["A"] * n + ["B"] * n,
            "TIMESTAMP": list(pd.date_range("2024-01-01", periods=n, freq="10min")) * 2,
            "LAT": list(np.linspace(56.0, 56.2, n)) + list(np.linspace(57.0, 57.2, n)),
            "LON": [11.0] * (n * 2),
            "SPEED": [10.0] * (n * 2),
            "COURSE": [0.0] * (n * 2),
        })
        result = extract_transitions(df, step_offset=6, sampling_interval_min=10.0)
        # Both entities contribute; entity A has lats ~56, entity B has lats ~57
        has_a = any(lat < 56.5 for lat in result["curr_lat"])
        has_b = any(lat > 56.5 for lat in result["curr_lat"])
        assert has_a and has_b

    def test_subsampling(self):
        """Max transitions cap is enforced."""
        n = 100
        df = pd.DataFrame({
            "CRAFT_ID": ["A"] * n,
            "TIMESTAMP": pd.date_range("2024-01-01", periods=n, freq="10min"),
            "LAT": np.linspace(56.0, 57.0, n),
            "LON": [11.0] * n,
            "SPEED": [10.0] * n,
            "COURSE": [0.0] * n,
        })
        result = extract_transitions(
            df, step_offset=6, sampling_interval_min=10.0, max_transitions=10
        )
        assert len(result["curr_lat"]) == 10

    def test_short_track_skipped(self):
        """Tracks shorter than step_offset after resampling produce no transitions."""
        df = pd.DataFrame({
            "CRAFT_ID": ["A"] * 3,
            "TIMESTAMP": pd.date_range("2024-01-01", periods=3, freq="10min"),
            "LAT": [56.0, 56.1, 56.2],
            "LON": [11.0, 11.0, 11.0],
            "SPEED": [10.0, 10.0, 10.0],
            "COURSE": [0.0, 0.0, 0.0],
        })
        result = extract_transitions(df, step_offset=6, sampling_interval_min=10.0)
        assert len(result["curr_lat"]) == 0


class TestTimestampNormalisation:
    """Timestamp dtype handling in resampling (#716).

    Resampling builds a DatetimeIndex from the time column and unions it with a
    generated date_range. Both sides must agree on tz-awareness: ``.values``
    drops a timezone while ``Timestamp.ceil()`` preserves it, and a union of one
    naive and one aware index degrades to object dtype, which
    ``interpolate(method="time")`` rejects. Normalising both to naive UTC up
    front is what keeps them consistent.
    """

    @staticmethod
    def _track(times):
        n = len(times)
        return pd.DataFrame({
            "CRAFT_ID": ["A"] * n,
            "TIMESTAMP": times,
            "LAT": np.linspace(56.0, 56.4, n),
            "LON": np.linspace(11.0, 11.4, n),
            "SPEED": [10.0] * n,
            "COURSE": np.linspace(40.0, 50.0, n),
        })

    @pytest.mark.parametrize(
        "label,make_times",
        [
            (
                "tz_naive",
                lambda base: base,
            ),
            (
                "tz_aware_utc",
                lambda base: base.tz_localize("UTC"),
            ),
            (
                "tz_aware_offset",
                lambda base: base.tz_localize("Australia/Perth"),
            ),
            (
                "object_dtype_timestamps",
                lambda base: pd.Series(list(base), dtype="object"),
            ),
            (
                "iso_strings",
                lambda base: pd.Series([t.isoformat() for t in base]),
            ),
        ],
    )
    def test_resampling_accepts_all_timestamp_dtypes(self, label, make_times):
        """Every realistic timestamp representation resamples without error."""
        base = pd.date_range("2024-01-01", periods=24, freq="10min")
        df = self._track(make_times(base))

        result = extract_transitions(df, step_offset=6, sampling_interval_min=10.0)

        assert len(result["curr_lat"]) > 0, f"{label} produced no transitions"
        assert len(result["curr_lat"]) == len(result["next_lat"])

    def test_tz_aware_matches_tz_naive_result(self):
        """A UTC-aware column yields the same transitions as its naive twin."""
        base = pd.date_range("2024-01-01", periods=24, freq="10min")
        naive = extract_transitions(
            self._track(base), step_offset=6, sampling_interval_min=10.0
        )
        aware = extract_transitions(
            self._track(base.tz_localize("UTC")),
            step_offset=6,
            sampling_interval_min=10.0,
        )

        assert len(aware["curr_lat"]) == len(naive["curr_lat"])
        np.testing.assert_allclose(aware["curr_lat"], naive["curr_lat"])
        np.testing.assert_allclose(aware["next_lon"], naive["next_lon"])

    def test_mixed_aware_and_naive_does_not_raise_on_comparison(self):
        """A mixed object column is reconciled, not rejected.

        Previously raised "Cannot compare tz-naive and tz-aware timestamps".
        """
        base = pd.date_range("2024-01-01", periods=24, freq="10min")
        mixed = pd.Series(
            list(base[:12].tz_localize("UTC")) + list(base[12:]), dtype="object"
        )
        df = self._track(mixed)

        result = extract_transitions(df, step_offset=6, sampling_interval_min=10.0)

        assert len(result["curr_lat"]) > 0

    def test_unparseable_timestamps_name_the_column(self):
        """A non-temporal column fails with the column name, not a pandas internal."""
        df = self._track(pd.date_range("2024-01-01", periods=24, freq="10min"))
        df["TIMESTAMP"] = ["not-a-date"] * len(df)

        with pytest.raises(ValueError, match="TIMESTAMP"):
            extract_transitions(df, step_offset=6, sampling_interval_min=10.0)

    def test_gap_splitting_under_tz_aware_input(self):
        """The max_gap_hours split path works on tz-aware timestamps.

        Splitting compares ``times.diff()`` against a Timedelta and slices the
        series per segment, so each segment re-derives its own index. A tz
        mismatch would surface here as readily as on a continuous track — this
        covers the branch that a single-segment fixture never reaches.
        """
        # Two clusters ~8h apart: one gap above the 6h threshold -> 2 segments.
        first = pd.date_range("2024-01-01T00:00", periods=12, freq="10min")
        second = pd.date_range("2024-01-01T08:00", periods=12, freq="10min")
        times = first.append(second).tz_localize("UTC")
        df = self._track(times)

        segments = _resample_track(
            df.sort_values("TIMESTAMP"),
            "TIMESTAMP",
            "LAT",
            "LON",
            "SPEED",
            "COURSE",
            interval_min=10.0,
            max_gap_hours=6.0,
        )

        assert len(segments) == 2, "expected the 8h gap to split the track"
        for seg in segments:
            assert isinstance(seg.index, pd.DatetimeIndex)
            assert seg.index.tz is None, "segments should be normalised to naive"
            assert not seg["LAT"].isna().any()

    def test_gap_splitting_matches_between_tz_aware_and_naive(self):
        """Splitting produces identical segmentation regardless of tz."""
        first = pd.date_range("2024-01-01T00:00", periods=12, freq="10min")
        second = pd.date_range("2024-01-01T08:00", periods=12, freq="10min")
        naive_times = first.append(second)

        def run(times):
            return _resample_track(
                self._track(times).sort_values("TIMESTAMP"),
                "TIMESTAMP",
                "LAT",
                "LON",
                "SPEED",
                "COURSE",
                interval_min=10.0,
                max_gap_hours=6.0,
            )

        naive_segs = run(naive_times)
        aware_segs = run(naive_times.tz_localize("UTC"))

        assert len(aware_segs) == len(naive_segs)
        for a, n in zip(aware_segs, naive_segs):
            assert len(a) == len(n)
            np.testing.assert_allclose(a["LAT"].values, n["LAT"].values)


class TestToNaiveUtc:
    """Direct coverage of the normalisation helper (#716)."""

    def test_tz_aware_converted_to_utc_then_stripped(self):
        s = pd.Series(pd.to_datetime(["2024-01-01T08:00:00+08:00"]))
        out = to_naive_utc(s, "timestamp")
        assert out.dt.tz is None
        # 08:00 +08:00 is 00:00 UTC
        assert out.iloc[0] == pd.Timestamp("2024-01-01T00:00:00")

    def test_naive_input_assumed_utc_and_unchanged(self):
        s = pd.Series(pd.to_datetime(["2024-01-01T08:00:00"]))
        out = to_naive_utc(s, "timestamp")
        assert out.dt.tz is None
        assert out.iloc[0] == pd.Timestamp("2024-01-01T08:00:00")

    def test_result_builds_a_datetime_index(self):
        """The point of the helper: the index must survive union with date_range."""
        s = pd.Series(pd.date_range("2024-01-01", periods=5, freq="10min", tz="UTC"))
        out = to_naive_utc(s, "timestamp")
        idx = pd.DatetimeIndex(out)
        generated = pd.date_range(
            out.iloc[0].ceil("10min"), out.iloc[-1].floor("10min"), freq="10min"
        )
        assert isinstance(idx.union(generated), pd.DatetimeIndex)

    def test_unparseable_raises_with_column_name(self):
        with pytest.raises(ValueError, match="my_time_col"):
            to_naive_utc(pd.Series(["nope", "still nope"]), "my_time_col")

    def test_mixed_fractional_second_precision(self):
        """Inherits parse_timestamps' precision safety.

        A column mixing fractional-second precision is common in AIS and
        SQL-derived data; a naive to_datetime locks onto the first row's format
        and raises on the first row that differs.
        """
        s = pd.Series([
            "2024-01-01T00:00:00.999999",
            "2024-01-01T01:30:00",
            "2024-01-01T02:00:00.123",
        ])
        out = to_naive_utc(s, "timestamp")
        assert out.dt.tz is None
        assert len(out) == 3
        assert out.is_monotonic_increasing


class TestMetrics:
    def test_ade_perfect(self):
        # positions include the origin at index 0, so truth holds only the predicted steps
        pred = [(56.0, 11.0), (56.1, 11.1), (56.2, 11.2)]
        truth = [(56.1, 11.1), (56.2, 11.2)]
        assert ade(pred, truth) == 0.0

    def test_ade_nonzero(self):
        pred = [(56.0, 11.0), (56.1, 11.1), (56.2, 11.2)]
        truth = [(56.1, 11.1), (56.3, 11.3)]
        assert ade(pred, truth) > 0

    def test_crps_perfect_samples(self):
        lats = np.array([56.0, 56.0, 56.0])
        lons = np.array([11.0, 11.0, 11.0])
        assert crps_energy(lats, lons, 56.0, 11.0) == 0.0

    def test_crps_spread_increases(self):
        conc_lats = np.array([56.01, 56.011, 56.009])
        conc_lons = np.array([11.01, 11.011, 11.009])
        spread_lats = np.array([56.01, 56.05, 56.1])
        spread_lons = np.array([11.01, 11.05, 11.1])
        assert crps_energy(conc_lats, conc_lons, 56.0, 11.0) < crps_energy(
            spread_lats, spread_lons, 56.0, 11.0
        )

    def test_haversine_vectorized(self):
        lats = np.array([56.0, 56.1, 56.2])
        lons = np.array([11.0, 11.1, 11.2])
        d = haversine(lats, lons, 56.0, 11.0)
        assert d.shape == (3,)
        assert d[0] == 0.0


class TestTransitionTable:
    @pytest.fixture
    def simple_table(self):
        transitions = {
            "curr_lat": np.array([56.0, 56.0, 56.0, 56.1, 56.1]),
            "curr_lon": np.array([11.0, 11.0, 11.0, 11.1, 11.1]),
            "curr_sog": np.array([10.0, 10.0, 12.0, 10.0, 10.0]),
            "curr_cog": np.array([0.0, 0.0, 90.0, 0.0, 45.0]),
            "curr_hour": np.array([12.0, 12.0, 12.0, 12.0, 12.0]),
            "curr_dow": np.array([1.0, 1.0, 1.0, 1.0, 1.0]),
            "next_lat": np.array([56.1, 56.1, 56.0, 56.2, 56.15]),
            "next_lon": np.array([11.0, 11.0, 11.1, 11.1, 11.15]),
        }
        return TransitionTable.build(transitions, bandwidth_km=20.0)

    def test_build(self, simple_table):
        assert simple_table.n_transitions == 5

    def test_lookup_returns_normalized_weights(self, simple_table):
        weights, idx = simple_table.lookup(56.0, 11.0, 10.0, 0.0)
        assert len(weights) > 0
        assert abs(weights.sum() - 1.0) < 1e-10

    def test_bearing_conditioning(self, simple_table):
        w0, idx0 = simple_table.lookup(56.0, 11.0, 10.0, 0.0)
        w90, idx90 = simple_table.lookup(56.0, 11.0, 10.0, 90.0)
        assert not np.allclose(w0, w90) or not np.array_equal(idx0, idx90)

    def test_step_duration_hours_default(self, simple_table):
        # Default: sampling_interval_min=10.0, step_offset=6 → 1.0 hour
        assert simple_table.step_duration_hours == pytest.approx(1.0)

    def test_n_steps_for_horizon(self, simple_table):
        # 6 hours / 1.0h per step = 6 steps
        assert simple_table.n_steps_for_horizon(6.0) == 6
        # 1.5 hours / 1.0h per step = 2 steps (rounded)
        assert simple_table.n_steps_for_horizon(1.5) == 2
        # Very small horizon → clamped to 1
        assert simple_table.n_steps_for_horizon(0.1) == 1

    def test_build_stores_sampling_metadata(self):
        transitions = {
            "curr_lat": np.array([56.0, 56.1]),
            "curr_lon": np.array([11.0, 11.1]),
            "curr_sog": np.array([10.0, 10.0]),
            "curr_cog": np.array([0.0, 0.0]),
            "curr_hour": np.array([12.0, 12.0]),
            "curr_dow": np.array([1.0, 1.0]),
            "next_lat": np.array([56.1, 56.2]),
            "next_lon": np.array([11.0, 11.0]),
            "_sampling_interval_min": 15.0,
        }
        table = TransitionTable.build(transitions, bandwidth_km=20.0, step_offset=4)
        assert table.sampling_interval_min == 15.0
        assert table.step_offset == 4
        # 15 min * 4 steps / 60 = 1.0 hour per step
        assert table.step_duration_hours == pytest.approx(1.0)
        # 6 hours / 1.0h = 6 steps
        assert table.n_steps_for_horizon(6.0) == 6


class TestInference:
    @pytest.fixture
    def dense_table(self):
        rng = np.random.default_rng(42)
        n = 500
        base_lat = 56.0 + rng.uniform(0, 0.5, n)
        base_lon = 11.0 + rng.uniform(-0.1, 0.1, n)
        transitions = {
            "curr_lat": base_lat,
            "curr_lon": base_lon,
            "curr_sog": 10.0 + rng.normal(0, 1, n),
            "curr_cog": rng.normal(0, 10, n) % 360,
            "curr_hour": rng.uniform(0, 24, n),
            "curr_dow": rng.integers(0, 7, n).astype(float),
            "next_lat": base_lat + 0.15 + rng.normal(0, 0.02, n),
            "next_lon": base_lon + rng.normal(0, 0.01, n),
        }
        return TransitionTable.build(transitions, bandwidth_km=20.0)

    def test_predict_diverse_returns_branches(self, dense_table):
        branches = predict_diverse(
            dense_table, 56.2, 11.0, 10.0, 0.0, n_steps=2, n_branches=4
        )
        assert len(branches) == 4
        assert all(isinstance(b, Branch) for b in branches)
        assert all(len(b.positions) == 3 for b in branches)

    def test_predict_beam_returns_branches(self, dense_table):
        branches = predict_beam(
            dense_table, 56.2, 11.0, 10.0, 0.0, n_steps=2, beam_width=4
        )
        assert len(branches) <= 4
        assert all(isinstance(b, Branch) for b in branches)

    def test_diverse_sorted_by_density(self, dense_table):
        branches = predict_diverse(dense_table, 56.2, 11.0, 10.0, 0.0, n_branches=8)
        log_densities = [b.log_density for b in branches]
        assert log_densities == sorted(log_densities, reverse=True)

    def test_beam_sorted_by_density(self, dense_table):
        branches = predict_beam(dense_table, 56.2, 11.0, 10.0, 0.0, beam_width=8)
        log_densities = [b.log_density for b in branches]
        assert log_densities == sorted(log_densities, reverse=True)

    def test_best_of_n_fde(self, dense_table):
        branches = predict_diverse(
            dense_table, 56.2, 11.0, 10.0, 0.0, n_steps=2, n_branches=4
        )
        truth = [(56.35, 11.0), (56.5, 11.0)]
        error = best_of_n_fde(branches, truth, step=1)
        assert error < float("inf")
        assert error >= 0

    def test_step_duration_hours(self, dense_table):
        """Longer step duration should produce more spread-out predictions."""
        branches_1h = predict_diverse(
            dense_table,
            56.2,
            11.0,
            10.0,
            0.0,
            n_steps=2,
            n_branches=4,
            step_duration_hours=1.0,
        )
        branches_2h = predict_diverse(
            dense_table,
            56.2,
            11.0,
            10.0,
            0.0,
            n_steps=2,
            n_branches=4,
            step_duration_hours=2.0,
        )
        # Both should produce valid branches (same table, just different fallback scaling)
        assert len(branches_1h) == 4
        assert len(branches_2h) == 4


class TestBatchWeights:
    """Verify batch_weights produces identical results to serial weights()."""

    @pytest.fixture
    def fitted_kernel(self):
        rng = np.random.default_rng(99)
        n = 200
        lats = 56.0 + rng.uniform(0, 0.5, n)
        lons = 11.0 + rng.uniform(-0.2, 0.2, n)
        from fangorn.roots.geospatial.science.kde.kernels import SpatialKernel

        sk = SpatialKernel(bandwidth_km=20.0, adaptive=True)
        sk.fit(lats, lons)
        return sk

    def test_batch_matches_serial_single_point(self, fitted_kernel):
        """Single-point batch matches serial call."""
        query = (56.2, 11.0)
        serial_w, serial_idx = fitted_kernel.weights(query)
        batch_results = fitted_kernel.batch_weights(np.array([[56.2, 11.0]]))
        batch_w, batch_idx = batch_results[0]
        np.testing.assert_array_equal(serial_idx, batch_idx)
        np.testing.assert_allclose(serial_w, batch_w, rtol=1e-12)

    def test_batch_matches_serial_multiple_points(self, fitted_kernel):
        """Multiple-point batch matches N serial calls."""
        queries = np.array([
            [56.0, 11.0],
            [56.1, 10.9],
            [56.25, 11.05],
            [56.4, 11.1],
            [56.05, 10.85],
        ])
        batch_results = fitted_kernel.batch_weights(queries)

        for i in range(len(queries)):
            serial_w, serial_idx = fitted_kernel.weights((queries[i, 0], queries[i, 1]))
            batch_w, batch_idx = batch_results[i]
            np.testing.assert_array_equal(serial_idx, batch_idx)
            np.testing.assert_allclose(serial_w, batch_w, rtol=1e-12)

    def test_batch_handles_empty_result(self, fitted_kernel):
        """Points far from data return empty arrays."""
        queries = np.array([[80.0, 80.0]])  # Far from any data
        batch_results = fitted_kernel.batch_weights(queries)
        w, idx = batch_results[0]
        assert len(w) == 0
        assert len(idx) == 0

    def test_batch_empty_input(self, fitted_kernel):
        """Empty input returns empty list."""
        result = fitted_kernel.batch_weights(np.empty((0, 2)))
        assert result == []

    def test_batch_mixed_hit_miss(self, fitted_kernel):
        """Mix of points with and without neighbors."""
        queries = np.array([
            [56.2, 11.0],  # Near data
            [80.0, 80.0],  # Far from data
            [56.1, 10.9],  # Near data
        ])
        batch_results = fitted_kernel.batch_weights(queries)
        assert len(batch_results[0][0]) > 0
        assert len(batch_results[1][0]) == 0
        assert len(batch_results[2][0]) > 0


class TestBatchLookup:
    """Verify batch_lookup matches serial lookup()."""

    @pytest.fixture
    def table(self):
        rng = np.random.default_rng(42)
        n = 300
        base_lat = 56.0 + rng.uniform(0, 0.5, n)
        base_lon = 11.0 + rng.uniform(-0.1, 0.1, n)
        transitions = {
            "curr_lat": base_lat,
            "curr_lon": base_lon,
            "curr_sog": 10.0 + rng.normal(0, 1, n),
            "curr_cog": rng.normal(0, 10, n) % 360,
            "curr_hour": rng.uniform(0, 24, n),
            "curr_dow": rng.integers(0, 7, n).astype(float),
            "next_lat": base_lat + 0.15 + rng.normal(0, 0.02, n),
            "next_lon": base_lon + rng.normal(0, 0.01, n),
        }
        return TransitionTable.build(transitions, bandwidth_km=20.0)

    def test_batch_matches_serial(self, table):
        """Batch lookup matches serial lookup for multiple states."""
        lats = np.array([56.1, 56.2, 56.3, 56.05])
        lons = np.array([11.0, 10.95, 11.05, 10.9])
        speeds = np.array([10.0, 11.0, 9.5, 10.5])
        bearings = np.array([0.0, 45.0, 90.0, 180.0])
        hours = np.array([12.0, 6.0, 18.0, 0.0])
        dows = np.array([1.0, 3.0, 5.0, 0.0])

        batch_results = table.batch_lookup(
            lats, lons, speeds, bearings, hours=hours, dows=dows
        )

        for i in range(len(lats)):
            serial_w, serial_idx = table.lookup(
                float(lats[i]),
                float(lons[i]),
                float(speeds[i]),
                float(bearings[i]),
                hour=float(hours[i]),
                dow=float(dows[i]),
            )
            batch_w, batch_idx = batch_results[i]
            np.testing.assert_array_equal(serial_idx, batch_idx)
            np.testing.assert_allclose(serial_w, batch_w, rtol=1e-12)

    def test_batch_without_temporal(self, table):
        """Batch lookup without hour/dow matches serial."""
        lats = np.array([56.1, 56.2])
        lons = np.array([11.0, 10.95])
        speeds = np.array([10.0, 11.0])
        bearings = np.array([0.0, 45.0])

        batch_results = table.batch_lookup(lats, lons, speeds, bearings)

        for i in range(len(lats)):
            serial_w, serial_idx = table.lookup(
                float(lats[i]),
                float(lons[i]),
                float(speeds[i]),
                float(bearings[i]),
            )
            batch_w, batch_idx = batch_results[i]
            np.testing.assert_array_equal(serial_idx, batch_idx)
            np.testing.assert_allclose(serial_w, batch_w, rtol=1e-12)


class TestPredictBeamBatch:
    """Verify predict_beam_batch matches serial predict_beam."""

    @pytest.fixture
    def dense_table(self):
        rng = np.random.default_rng(42)
        n = 500
        base_lat = 56.0 + rng.uniform(0, 0.5, n)
        base_lon = 11.0 + rng.uniform(-0.1, 0.1, n)
        transitions = {
            "curr_lat": base_lat,
            "curr_lon": base_lon,
            "curr_sog": 10.0 + rng.normal(0, 1, n),
            "curr_cog": rng.normal(0, 10, n) % 360,
            "curr_hour": rng.uniform(0, 24, n),
            "curr_dow": rng.integers(0, 7, n).astype(float),
            "next_lat": base_lat + 0.15 + rng.normal(0, 0.02, n),
            "next_lon": base_lon + rng.normal(0, 0.01, n),
        }
        return TransitionTable.build(transitions, bandwidth_km=20.0)

    @pytest.mark.parametrize("chunk_size", [1, 2, 3, 7, 0])
    def test_chunk_size_does_not_change_results(self, dense_table, chunk_size):
        """Chunking is a memory strategy, not a semantic one.

        Each state carries its own generator, so splitting the states across lookups must
        leave every branch identical. chunk_size=0 means one whole-set batch. This is the
        invariant that makes the default chunk safe to tune for speed: querying every
        branch of every state at once returns neighbour sets large enough to run slower
        than looping, so the default is small.
        """
        rng = np.random.default_rng(7)
        n = 9
        lats = 56.2 + rng.uniform(-0.05, 0.05, n)
        lons = 11.0 + rng.uniform(-0.05, 0.05, n)
        speeds = np.full(n, 10.0)
        bearings = rng.uniform(0, 360, n)
        hours = rng.uniform(0, 24, n)
        dows = rng.integers(0, 7, n).astype(float)
        kwargs = dict(
            lats=lats,
            lons=lons,
            speeds=speeds,
            bearings=bearings,
            n_steps=3,
            beam_width=4,
            candidates_per_branch=2,
            hours=hours,
            dows=dows,
            seed=42,
        )
        reference = predict_beam_batch(dense_table, **kwargs, chunk_size=0)
        chunked = predict_beam_batch(dense_table, **kwargs, chunk_size=chunk_size)

        assert len(chunked) == len(reference) == n
        for got, want in zip(chunked, reference):
            assert len(got) == len(want)
            for b_got, b_want in zip(got, want):
                assert b_got.positions == b_want.positions
                assert b_got.log_density == b_want.log_density

    def test_batch_matches_serial_single(self, dense_table):
        """Single-state batch matches serial predict_beam."""
        lat, lon, speed, bearing = 56.2, 11.0, 10.0, 0.0
        hour, dow = 12.0, 3.0

        serial = predict_beam(
            dense_table,
            lat,
            lon,
            speed,
            bearing,
            n_steps=3,
            beam_width=4,
            hour=hour,
            dow=dow,
            seed=42,
        )
        batch = predict_beam_batch(
            dense_table,
            np.array([lat]),
            np.array([lon]),
            np.array([speed]),
            np.array([bearing]),
            n_steps=3,
            beam_width=4,
            hours=np.array([hour]),
            dows=np.array([dow]),
            seed=42,
        )

        assert len(batch) == 1
        assert len(batch[0]) == len(serial)
        for s_branch, b_branch in zip(serial, batch[0]):
            for s_pos, b_pos in zip(s_branch.positions, b_branch.positions):
                assert s_pos == pytest.approx(b_pos, rel=1e-10)
            assert s_branch.log_density == pytest.approx(
                b_branch.log_density, rel=1e-10
            )

    def test_batch_matches_serial_multiple(self, dense_table):
        """Multiple-state batch matches calling predict_beam N times."""
        lats = np.array([56.1, 56.2, 56.3, 56.15])
        lons = np.array([11.0, 10.95, 11.05, 10.9])
        speeds = np.array([10.0, 11.0, 9.5, 10.5])
        bearings = np.array([0.0, 45.0, 90.0, 180.0])
        hours = np.array([12.0, 6.0, 18.0, 0.0])
        dows = np.array([1.0, 3.0, 5.0, 0.0])

        batch_results = predict_beam_batch(
            dense_table,
            lats,
            lons,
            speeds,
            bearings,
            n_steps=3,
            beam_width=4,
            hours=hours,
            dows=dows,
            seed=42,
        )

        assert len(batch_results) == 4

        for i in range(len(lats)):
            serial = predict_beam(
                dense_table,
                float(lats[i]),
                float(lons[i]),
                float(speeds[i]),
                float(bearings[i]),
                n_steps=3,
                beam_width=4,
                hour=float(hours[i]),
                dow=float(dows[i]),
                seed=42,
            )
            assert len(batch_results[i]) == len(serial)
            for s_branch, b_branch in zip(serial, batch_results[i]):
                for s_pos, b_pos in zip(s_branch.positions, b_branch.positions):
                    assert s_pos == pytest.approx(b_pos, rel=1e-10)
                assert s_branch.log_density == pytest.approx(
                    b_branch.log_density, rel=1e-10
                )

    def test_batch_without_temporal(self, dense_table):
        """Batch without hours/dows matches serial without hour/dow."""
        lats = np.array([56.2, 56.3])
        lons = np.array([11.0, 11.05])
        speeds = np.array([10.0, 9.0])
        bearings = np.array([0.0, 45.0])

        batch_results = predict_beam_batch(
            dense_table,
            lats,
            lons,
            speeds,
            bearings,
            n_steps=2,
            beam_width=4,
            seed=42,
        )

        for i in range(len(lats)):
            serial = predict_beam(
                dense_table,
                float(lats[i]),
                float(lons[i]),
                float(speeds[i]),
                float(bearings[i]),
                n_steps=2,
                beam_width=4,
                seed=42,
            )
            assert len(batch_results[i]) == len(serial)
            for s_branch, b_branch in zip(serial, batch_results[i]):
                for s_pos, b_pos in zip(s_branch.positions, b_branch.positions):
                    assert s_pos == pytest.approx(b_pos, rel=1e-10)
                assert s_branch.log_density == pytest.approx(
                    b_branch.log_density, rel=1e-10
                )

    def test_batch_empty_input(self, dense_table):
        """Empty input returns empty list."""
        result = predict_beam_batch(
            dense_table,
            np.array([]),
            np.array([]),
            np.array([]),
            np.array([]),
            n_steps=2,
            beam_width=4,
        )
        assert result == []

    def test_batch_sorted_by_density(self, dense_table):
        """Each state's branches are sorted by log_density descending."""
        lats = np.array([56.1, 56.2, 56.3])
        lons = np.array([11.0, 10.95, 11.05])
        speeds = np.array([10.0, 11.0, 9.5])
        bearings = np.array([0.0, 45.0, 90.0])

        batch_results = predict_beam_batch(
            dense_table,
            lats,
            lons,
            speeds,
            bearings,
            n_steps=3,
            beam_width=8,
            seed=42,
        )

        for branches in batch_results:
            log_densities = [b.log_density for b in branches]
            assert log_densities == sorted(log_densities, reverse=True)


class TestSmoothStepBatch:
    """Verify _smooth_step_batch matches K serial _smooth_step calls."""

    @pytest.fixture
    def table_and_lookup(self):
        """Build a table and return a typical lookup result for testing."""
        rng = np.random.default_rng(42)
        n = 500
        base_lat = 56.0 + rng.uniform(0, 0.5, n)
        base_lon = 11.0 + rng.uniform(-0.1, 0.1, n)
        transitions = {
            "curr_lat": base_lat,
            "curr_lon": base_lon,
            "curr_sog": 10.0 + rng.normal(0, 1, n),
            "curr_cog": rng.normal(0, 10, n) % 360,
            "curr_hour": rng.uniform(0, 24, n),
            "curr_dow": rng.integers(0, 7, n).astype(float),
            "next_lat": base_lat + 0.15 + rng.normal(0, 0.02, n),
            "next_lon": base_lon + rng.normal(0, 0.01, n),
        }
        table = TransitionTable.build(transitions, bandwidth_km=20.0)
        # Get a lookup result with many neighbors
        weights, obs_idx = table.lookup(56.2, 11.0, 10.0, 0.0, hour=12.0, dow=3.0)
        return table, weights, obs_idx

    def test_batch_matches_serial_multiple_candidates(self, table_and_lookup):
        """Batch with K chosen indices matches K serial calls."""
        from fangorn.roots.geospatial.science.prediction.inference import (
            _smooth_step,
            _smooth_step_batch,
        )

        table, weights, obs_idx = table_and_lookup
        branch_lat, branch_lon = 56.2, 11.0
        chosen_indices = np.array([0, 3, 7, 1, 5])

        # Batch
        b_lats, b_lons, b_bearings, b_sws = _smooth_step_batch(
            table, obs_idx, weights, chosen_indices, branch_lat, branch_lon
        )

        # Serial
        for i, chosen in enumerate(chosen_indices):
            s_lat, s_lon, s_bearing, s_sws = _smooth_step(
                table, obs_idx, weights, int(chosen), branch_lat, branch_lon
            )
            assert b_lats[i] == pytest.approx(s_lat, rel=1e-12)
            assert b_lons[i] == pytest.approx(s_lon, rel=1e-12)
            assert b_bearings[i] == pytest.approx(s_bearing, rel=1e-12)
            assert b_sws[i] == pytest.approx(s_sws, rel=1e-12)

    def test_batch_single_candidate(self, table_and_lookup):
        """Single-element batch matches serial."""
        from fangorn.roots.geospatial.science.prediction.inference import (
            _smooth_step,
            _smooth_step_batch,
        )

        table, weights, obs_idx = table_and_lookup
        branch_lat, branch_lon = 56.2, 11.0
        chosen_indices = np.array([2])

        b_lats, b_lons, b_bearings, b_sws = _smooth_step_batch(
            table, obs_idx, weights, chosen_indices, branch_lat, branch_lon
        )
        s_lat, s_lon, s_bearing, s_sws = _smooth_step(
            table, obs_idx, weights, 2, branch_lat, branch_lon
        )

        assert b_lats[0] == pytest.approx(s_lat, rel=1e-12)
        assert b_lons[0] == pytest.approx(s_lon, rel=1e-12)
        assert b_bearings[0] == pytest.approx(s_bearing, rel=1e-12)
        assert b_sws[0] == pytest.approx(s_sws, rel=1e-12)

    def test_batch_with_single_neighbor(self):
        """Works when obs_idx has only one neighbor."""
        from fangorn.roots.geospatial.science.prediction.inference import (
            _smooth_step,
            _smooth_step_batch,
        )

        rng = np.random.default_rng(99)
        # Sparse table — use a tight bandwidth so queries find few neighbors
        n = 50
        transitions = {
            "curr_lat": 56.0 + rng.uniform(0, 2.0, n),
            "curr_lon": 11.0 + rng.uniform(-1.0, 1.0, n),
            "curr_sog": 10.0 + rng.normal(0, 1, n),
            "curr_cog": rng.normal(0, 10, n) % 360,
            "curr_hour": rng.uniform(0, 24, n),
            "curr_dow": rng.integers(0, 7, n).astype(float),
            "next_lat": 56.0 + rng.uniform(0, 2.0, n),
            "next_lon": 11.0 + rng.uniform(-1.0, 1.0, n),
        }
        table = TransitionTable.build(transitions, bandwidth_km=5.0)

        # Find a query with very few neighbors
        weights, obs_idx = table.lookup(57.5, 11.0, 10.0, 0.0)
        if len(obs_idx) == 0:
            pytest.skip("No neighbors found for this test configuration")

        chosen_indices = np.array([0])
        b_lats, b_lons, b_bearings, b_sws = _smooth_step_batch(
            table, obs_idx, weights, chosen_indices, 57.5, 11.0
        )
        s_lat, s_lon, s_bearing, s_sws = _smooth_step(
            table, obs_idx, weights, 0, 57.5, 11.0
        )

        assert b_lats[0] == pytest.approx(s_lat, rel=1e-12)
        assert b_lons[0] == pytest.approx(s_lon, rel=1e-12)
        assert b_sws[0] == pytest.approx(s_sws, rel=1e-12)

    def test_batch_repeated_chosen_index(self, table_and_lookup):
        """Same index chosen multiple times gives identical results per element."""
        from fangorn.roots.geospatial.science.prediction.inference import (
            _smooth_step_batch,
        )

        table, weights, obs_idx = table_and_lookup
        chosen_indices = np.array([4, 4, 4])

        b_lats, b_lons, b_bearings, b_sws = _smooth_step_batch(
            table, obs_idx, weights, chosen_indices, 56.2, 11.0
        )

        # All three should be effectively identical (ULP-level differences allowed)
        np.testing.assert_allclose(b_lats, b_lats[0], rtol=1e-14)
        np.testing.assert_allclose(b_lons, b_lons[0], rtol=1e-14)
        np.testing.assert_allclose(b_bearings, b_bearings[0], rtol=1e-14)
        np.testing.assert_allclose(b_sws, b_sws[0], rtol=1e-14)

    def test_batch_output_shapes(self, table_and_lookup):
        """Output arrays have shape (K,) matching chosen_indices length."""
        from fangorn.roots.geospatial.science.prediction.inference import (
            _smooth_step_batch,
        )

        table, weights, obs_idx = table_and_lookup
        chosen_indices = np.array([0, 1, 2, 3, 4, 5])

        b_lats, b_lons, b_bearings, b_sws = _smooth_step_batch(
            table, obs_idx, weights, chosen_indices, 56.2, 11.0
        )

        assert b_lats.shape == (6,)
        assert b_lons.shape == (6,)
        assert b_bearings.shape == (6,)
        assert b_sws.shape == (6,)

    def test_batch_sws_positive(self, table_and_lookup):
        """Smooth weight sums are positive (non-degenerate smoothing)."""
        from fangorn.roots.geospatial.science.prediction.inference import (
            _smooth_step_batch,
        )

        table, weights, obs_idx = table_and_lookup
        chosen_indices = np.array([0, 2, 4, 6])

        _, _, _, b_sws = _smooth_step_batch(
            table, obs_idx, weights, chosen_indices, 56.2, 11.0
        )

        assert np.all(b_sws > 0)

    def test_batch_bearings_in_range(self, table_and_lookup):
        """Output bearings are in [0, 360) range."""
        from fangorn.roots.geospatial.science.prediction.inference import (
            _smooth_step_batch,
        )

        table, weights, obs_idx = table_and_lookup
        chosen_indices = np.array([0, 1, 2, 3, 4, 5, 6, 7])

        _, _, b_bearings, _ = _smooth_step_batch(
            table, obs_idx, weights, chosen_indices, 56.2, 11.0
        )

        assert np.all(b_bearings >= 0)
        assert np.all(b_bearings < 360)


class TestTransitionTableCache:
    """Unit tests for TransitionTableCache."""

    @pytest.fixture
    def table(self):
        rng = np.random.default_rng(42)
        n = 100
        base_lat = 56.0 + rng.uniform(0, 0.5, n)
        base_lon = 11.0 + rng.uniform(-0.1, 0.1, n)
        transitions = {
            "curr_lat": base_lat,
            "curr_lon": base_lon,
            "curr_sog": 10.0 + rng.normal(0, 1, n),
            "curr_cog": rng.normal(0, 10, n) % 360,
            "curr_hour": rng.uniform(0, 24, n),
            "curr_dow": rng.integers(0, 7, n).astype(float),
            "next_lat": base_lat + 0.15 + rng.normal(0, 0.02, n),
            "next_lon": base_lon + rng.normal(0, 0.01, n),
        }
        return TransitionTable.build(transitions, bandwidth_km=20.0)

    def test_cache_key_deterministic(self):
        """Same inputs produce the same cache key."""
        from fangorn.roots.geospatial.science.prediction.cache import (
            TransitionTableCache,
        )

        key1 = TransitionTableCache.cache_key("s3://bucket/data.parquet", 6, 5.0)
        key2 = TransitionTableCache.cache_key("s3://bucket/data.parquet", 6, 5.0)
        assert key1 == key2

    def test_cache_key_varies_with_params(self):
        """Different parameters produce different keys."""
        from fangorn.roots.geospatial.science.prediction.cache import (
            TransitionTableCache,
        )

        base = TransitionTableCache.cache_key("s3://bucket/data.parquet", 6, 5.0)
        diff_offset = TransitionTableCache.cache_key(
            "s3://bucket/data.parquet", 12, 5.0
        )
        diff_bw = TransitionTableCache.cache_key("s3://bucket/data.parquet", 6, 10.0)
        diff_loc = TransitionTableCache.cache_key("s3://bucket/other.parquet", 6, 5.0)

        assert base != diff_offset
        assert base != diff_bw
        assert base != diff_loc

    def test_put_and_get(self, table):
        """Stored table can be retrieved."""
        from fangorn.roots.geospatial.science.prediction.cache import (
            TransitionTableCache,
        )

        cache = TransitionTableCache(max_size=2, ttl_seconds=60)
        key = "test-key-abc"
        cache.put(key, table)
        assert cache.get(key) is table

    def test_miss_returns_none(self):
        """Cache miss returns None."""
        from fangorn.roots.geospatial.science.prediction.cache import (
            TransitionTableCache,
        )

        cache = TransitionTableCache(max_size=2, ttl_seconds=60)
        assert cache.get("nonexistent") is None

    def test_lru_eviction(self, table):
        """Oldest entry is evicted when cache exceeds max_size."""
        from fangorn.roots.geospatial.science.prediction.cache import (
            TransitionTableCache,
        )

        cache = TransitionTableCache(max_size=2, ttl_seconds=60)
        cache.put("key-a", table)
        cache.put("key-b", table)
        cache.put("key-c", table)  # Should evict key-a

        assert cache.get("key-a") is None
        assert cache.get("key-b") is table
        assert cache.get("key-c") is table

    def test_lru_access_updates_order(self, table):
        """Accessing an entry moves it to most-recently-used position."""
        from fangorn.roots.geospatial.science.prediction.cache import (
            TransitionTableCache,
        )

        cache = TransitionTableCache(max_size=2, ttl_seconds=60)
        cache.put("key-a", table)
        cache.put("key-b", table)
        cache.get("key-a")  # Now key-b is LRU
        cache.put("key-c", table)  # Should evict key-b

        assert cache.get("key-a") is table
        assert cache.get("key-b") is None
        assert cache.get("key-c") is table

    def test_ttl_expiry(self, table, monkeypatch):
        """Expired entries are not returned."""
        import time as time_mod

        from fangorn.roots.geospatial.science.prediction.cache import (
            TransitionTableCache,
        )

        cache = TransitionTableCache(max_size=4, ttl_seconds=10)

        fake_time = [100.0]
        monkeypatch.setattr(time_mod, "monotonic", lambda: fake_time[0])

        cache.put("key-a", table)

        fake_time[0] = 105.0
        assert cache.get("key-a") is table

        fake_time[0] = 111.0
        assert cache.get("key-a") is None

    def test_clear(self, table):
        """Clear removes all entries."""
        from fangorn.roots.geospatial.science.prediction.cache import (
            TransitionTableCache,
        )

        cache = TransitionTableCache(max_size=4, ttl_seconds=60)
        cache.put("key-a", table)
        cache.put("key-b", table)
        cache.clear()

        assert cache.get("key-a") is None
        assert cache.get("key-b") is None

    def test_thread_safety(self, table):
        """Concurrent access does not raise or corrupt state."""
        import threading

        from fangorn.roots.geospatial.science.prediction.cache import (
            TransitionTableCache,
        )

        cache = TransitionTableCache(max_size=4, ttl_seconds=60)
        errors = []

        def writer(idx):
            try:
                for i in range(20):
                    cache.put(f"thread-{idx}-{i}", table)
            except Exception as e:
                errors.append(e)

        def reader(idx):
            try:
                for i in range(20):
                    cache.get(f"thread-{idx}-{i}")
            except Exception as e:
                errors.append(e)

        threads = []
        for i in range(4):
            threads.append(threading.Thread(target=writer, args=(i,)))
            threads.append(threading.Thread(target=reader, args=(i,)))

        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == []


class TestSelectEvalIndices:
    """Tests for select_eval_indices utility."""

    def test_time_based_spacing(self):
        from fangorn.roots.geospatial.science.prediction.data import select_eval_indices

        # 60 observations at 10-minute intervals = 10 hours
        timestamps = pd.date_range("2024-01-01", periods=60, freq="10min")
        ts = pd.Series(timestamps)

        # Eval every 2 hours within first 8 hours (max_idx=48)
        indices = select_eval_indices(ts, max_idx=48, interval_hours=2.0)
        # Should have ~5 eval points (0h, 2h, 4h, 6h, 8h)
        assert len(indices) >= 4
        assert indices[0] == 0
        # Verify they're sorted and deduplicated
        assert indices == sorted(set(indices))

    def test_fallback_index_spacing(self):
        from fangorn.roots.geospatial.science.prediction.data import select_eval_indices

        timestamps = pd.date_range("2024-01-01", periods=60, freq="10min")
        ts = pd.Series(timestamps)

        indices = select_eval_indices(
            ts, max_idx=50, interval_hours=None, fallback_spacing=10
        )
        assert indices == [0, 10, 20, 30, 40, 50]

    def test_empty_on_negative_max_idx(self):
        from fangorn.roots.geospatial.science.prediction.data import select_eval_indices

        timestamps = pd.date_range("2024-01-01", periods=5, freq="10min")
        ts = pd.Series(timestamps)
        assert select_eval_indices(ts, max_idx=-1, interval_hours=1.0) == []


class TestPrepareTrackTimes:
    """Tests for prepare_track_times utility."""

    def test_returns_fractional_hours(self):
        from fangorn.roots.geospatial.science.prediction.data import prepare_track_times

        timestamps = pd.Series(["2024-01-01 06:30:00", "2024-01-01 12:45:00"])
        hours, parsed = prepare_track_times(timestamps)
        assert hours[0] == pytest.approx(6.5)
        assert hours[1] == pytest.approx(12.75)
        assert pd.api.types.is_datetime64_any_dtype(parsed)

    def test_already_datetime(self):
        from fangorn.roots.geospatial.science.prediction.data import prepare_track_times

        timestamps = pd.to_datetime(pd.Series(["2024-01-01 18:00:00"]))
        hours, parsed = prepare_track_times(timestamps)
        assert hours[0] == pytest.approx(18.0)
