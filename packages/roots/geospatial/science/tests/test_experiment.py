"""Tests for fangorn.roots.geospatial.science._experiment subpackage."""

import json

import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science._experiment.tracking import (
    Checkpoint,
    TrialTracker,
)


class TestCheckpoint:
    def test_save_and_resume(self, tmp_path):
        path = tmp_path / "ckpt.jsonl"
        cp = Checkpoint(path, save_every=2)
        cp.save_trial(0, {"metric": 1.0})
        cp.save_trial(1, {"metric": 2.0})
        # save_every=2 triggers flush
        assert path.exists()

        # Resume
        cp2 = Checkpoint(path, save_every=10)
        assert cp2.n_completed == 2
        assert cp2.is_done(0)
        assert cp2.is_done(1)
        assert not cp2.is_done(2)

    def test_flush_writes_all(self, tmp_path):
        path = tmp_path / "ckpt.jsonl"
        cp = Checkpoint(path, save_every=100)
        cp.save_trial(0, {"x": 1})
        cp.flush()
        lines = path.read_text().strip().split("\n")
        assert len(lines) == 1
        assert json.loads(lines[0])["trial_id"] == 0

    def test_results_property(self, tmp_path):
        cp = Checkpoint(tmp_path / "ckpt.jsonl", save_every=100)
        cp.save_trial(5, {"val": "a"})
        assert len(cp.results) == 1
        assert cp.results[0]["trial_id"] == 5


class TestTrialTracker:
    def test_success_counting(self):
        tracker = TrialTracker()
        tracker.record_success()
        tracker.record_success()
        assert tracker.n_success == 2
        assert tracker.error_rate == 0.0

    def test_error_recording(self):
        tracker = TrialTracker()
        tracker.record_success()
        try:
            raise ValueError("bad value")
        except Exception as e:
            tracker.record_error(trial_id=1, exception=e, track_id="t1", foo="bar")
        assert len(tracker.errors) == 1
        assert tracker.errors[0].error_type == "ValueError"
        assert tracker.errors[0].context == {"foo": "bar"}
        assert tracker.error_rate == 0.5

    def test_summary(self):
        tracker = TrialTracker()
        tracker.record_success()
        tracker.record_skip()
        try:
            raise TypeError("oops")
        except Exception as e:
            tracker.record_error(trial_id=0, exception=e)
        s = tracker.summary()
        assert s["n_success"] == 1
        assert s["n_errors"] == 1
        assert s["n_skipped"] == 1
        assert s["error_types"] == {"TypeError": 1}


class TestEvaluateHuProtocol:
    def test_basic_protocol(self):
        from fangorn.roots.geospatial.science import ProductKDE, SpatialKernel
        from fangorn.roots.geospatial.science._experiment.eval_hu import (
            evaluate_hu_protocol,
            generate_test_weeks,
        )

        # Synthetic data: events clustered around (55, 11)
        rng = np.random.default_rng(42)
        n = 200
        timestamps = pd.date_range("2024-01-01", periods=n, freq="6h")
        df = pd.DataFrame({
            "lat": rng.normal(55.0, 0.05, n),
            "lon": rng.normal(11.0, 0.05, n),
            "time_hours": np.arange(n) * 6.0,
            "timestamp": timestamps,
        })

        test_weeks = generate_test_weeks("2024-02-05", n_weeks=2)

        grid_lats = np.linspace(54.8, 55.2, 5)
        grid_lons = np.linspace(10.8, 11.2, 5)

        def builder(train_df):
            sk = SpatialKernel(bandwidth_km=10.0, adaptive=True)
            sk.fit(train_df["lat"].values, train_df["lon"].values)
            kde = ProductKDE(kernels={"space": sk}, data={})
            return kde, False

        result = evaluate_hu_protocol(df, builder, test_weeks, grid_lats, grid_lons)
        assert "summary" in result
        assert result["summary"]["n_weeks"] >= 1
        assert "mean_fpi_5pct" in result["summary"]

    def _protocol_inputs(self, seed: int = 42, n: int = 200):
        """Clustered events plus the grid and week list the protocol needs."""
        rng = np.random.default_rng(seed)
        timestamps = pd.date_range("2024-01-01", periods=n, freq="6h")
        df = pd.DataFrame({
            "lat": rng.normal(55.0, 0.05, n),
            "lon": rng.normal(11.0, 0.05, n),
            "time_hours": np.arange(n) * 6.0,
            "timestamp": timestamps,
        })
        return df, np.linspace(54.8, 55.2, 5), np.linspace(10.8, 11.2, 5)

    @staticmethod
    def _builder(bandwidth_km: float = 10.0):
        from fangorn.roots.geospatial.science import ProductKDE, SpatialKernel

        def build(train_df):
            sk = SpatialKernel(bandwidth_km=bandwidth_km, adaptive=True)
            sk.fit(train_df["lat"].values, train_df["lon"].values)
            return ProductKDE(kernels={"space": sk}, data={}), False

        return build

    def test_summary_reports_pei_alongside_fpi(self):
        """PEI replaced FAI (#745), and the harness must report the replacement.

        FPI is unbounded and inflates at small coverage; PEI says how much headroom
        is left. They are only informative read together, so both belong in the
        summary.
        """
        from fangorn.roots.geospatial.science._experiment.eval_hu import (
            evaluate_hu_protocol,
            generate_test_weeks,
        )

        df, grid_lats, grid_lons = self._protocol_inputs()
        result = evaluate_hu_protocol(
            df,
            self._builder(),
            generate_test_weeks("2024-02-05", n_weeks=2),
            grid_lats,
            grid_lons,
        )

        summary = result["summary"]
        for pct in (5, 10, 15, 20):
            assert f"mean_pei_{pct}pct" in summary
            assert f"std_pei_{pct}pct" in summary
            assert 0.0 <= summary[f"mean_pei_{pct}pct"] <= 1.0
        assert "fai" not in str(summary), "FAI was removed, not renamed"

    def test_weekly_rows_carry_pei_and_hit_rate_per_coverage(self):
        from fangorn.roots.geospatial.science._experiment.eval_hu import (
            evaluate_hu_protocol,
            generate_test_weeks,
        )

        df, grid_lats, grid_lons = self._protocol_inputs()
        result = evaluate_hu_protocol(
            df,
            self._builder(),
            generate_test_weeks("2024-02-05", n_weeks=2),
            grid_lats,
            grid_lons,
        )

        for week in result["weekly"]:
            assert "week_start" in week and "n_test" in week
            for pct in (5, 10, 15, 20):
                assert 0.0 <= week[f"pei_{pct}pct"] <= 1.0
                assert 0.0 <= week[f"hit_rate_{pct}pct"] <= 1.0
                assert week[f"fpi_{pct}pct"] >= 0.0

    def test_fpi_divides_by_the_coverage_the_selection_realised(self):
        """FPI is PAI's construct, so it inherited PAI's denominator defect (#728).

        The grid here is 5x5, so 5% coverage cannot buy a whole cell and the floor
        takes one — 4% of the area. Dividing by the requested 0.05 rather than the
        realised 0.04 would understate FPI, and the harness must agree with the
        library rather than recomputing the ratio its own way.
        """
        from fangorn.roots.geospatial.science._experiment.eval_hu import (
            evaluate_hu_protocol,
            generate_test_weeks,
        )

        df, grid_lats, grid_lons = self._protocol_inputs()
        result = evaluate_hu_protocol(
            df,
            self._builder(),
            generate_test_weeks("2024-02-05", n_weeks=2),
            grid_lats,
            grid_lons,
        )

        n_cells = len(grid_lats) * len(grid_lons)
        for week in result["weekly"]:
            for pct in (5, 10, 15, 20):
                n_top = max(1, int(n_cells * pct / 100))
                realised = n_top / n_cells
                expected = week[f"hit_rate_{pct}pct"] / realised
                np.testing.assert_allclose(week[f"fpi_{pct}pct"], expected, rtol=1e-9)

    def test_weeks_whose_density_is_non_finite_are_screened_and_counted(self):
        """A NaN density cannot be ranked — a descending sort puts it first, so the
        week would score near zero for an accurate model (#727). Screening it out
        is right, but the count has to be reported or the summary silently
        describes fewer weeks than the caller asked for.

        Only the first week is poisoned, so the summary survives and the count is
        observable — screening every week returns the error shape instead, which is
        covered separately.
        """
        from fangorn.roots.geospatial.science import ProductKDE, SpatialKernel
        from fangorn.roots.geospatial.science._experiment.eval_hu import (
            evaluate_hu_protocol,
            generate_test_weeks,
        )

        df, grid_lats, grid_lons = self._protocol_inputs(n=400)

        class NanKDE(ProductKDE):
            def evaluate(self, query):  # noqa: D102 - test double
                return float("nan")

        calls = {"n": 0}

        def sometimes_nan_builder(train_df):
            sk = SpatialKernel(bandwidth_km=10.0, adaptive=True)
            sk.fit(train_df["lat"].values, train_df["lon"].values)
            calls["n"] += 1
            kind = NanKDE if calls["n"] == 1 else ProductKDE
            return kind(kernels={"space": sk}, data={}), False

        result = evaluate_hu_protocol(
            df,
            sometimes_nan_builder,
            generate_test_weeks("2024-02-05", n_weeks=3),
            grid_lats,
            grid_lons,
        )

        assert calls["n"] > 1, "more than one week must have been built"
        assert result["summary"]["n_weeks_non_finite_density"] == 1
        assert result["summary"]["n_weeks"] == calls["n"] - 1
        # The surviving weeks are scored normally.
        assert result["summary"]["mean_pei_5pct"] >= 0.0

    def test_every_week_screened_returns_the_error_shape(self):
        """With no week left there is nothing to summarise, so the caller gets the
        documented failure return rather than an empty summary."""
        from fangorn.roots.geospatial.science import ProductKDE, SpatialKernel
        from fangorn.roots.geospatial.science._experiment.eval_hu import (
            evaluate_hu_protocol,
            generate_test_weeks,
        )

        df, grid_lats, grid_lons = self._protocol_inputs()

        class NanKDE(ProductKDE):
            def evaluate(self, query):  # noqa: D102 - test double
                return float("nan")

        def nan_builder(train_df):
            sk = SpatialKernel(bandwidth_km=10.0, adaptive=True)
            sk.fit(train_df["lat"].values, train_df["lon"].values)
            return NanKDE(kernels={"space": sk}, data={}), False

        result = evaluate_hu_protocol(
            df,
            nan_builder,
            generate_test_weeks("2024-02-05", n_weeks=2),
            grid_lats,
            grid_lons,
        )

        assert result == {"error": "no valid weeks"}

    def test_a_finite_run_reports_zero_screened_weeks(self):
        from fangorn.roots.geospatial.science._experiment.eval_hu import (
            evaluate_hu_protocol,
            generate_test_weeks,
        )

        df, grid_lats, grid_lons = self._protocol_inputs()
        result = evaluate_hu_protocol(
            df,
            self._builder(),
            generate_test_weeks("2024-02-05", n_weeks=2),
            grid_lats,
            grid_lons,
        )

        assert result["summary"]["n_weeks_non_finite_density"] == 0

    def test_no_test_week_with_data_returns_the_error_shape(self):
        """The documented failure return, which a caller must check for before
        reading any metric."""
        from fangorn.roots.geospatial.science._experiment.eval_hu import (
            evaluate_hu_protocol,
            generate_test_weeks,
        )

        df, grid_lats, grid_lons = self._protocol_inputs()
        # Weeks long after the data ends: no test events, so no week survives.
        result = evaluate_hu_protocol(
            df,
            self._builder(),
            generate_test_weeks("2030-01-07", n_weeks=2),
            grid_lats,
            grid_lons,
        )

        assert result == {"error": "no valid weeks"}
        assert "summary" not in result

    def test_generate_test_weeks(self):
        from fangorn.roots.geospatial.science._experiment.eval_hu import (
            generate_test_weeks,
        )

        weeks = generate_test_weeks("2024-01-01", n_weeks=3)
        assert len(weeks) == 3
        for start, end in weeks:
            assert (end - start).days == 7
