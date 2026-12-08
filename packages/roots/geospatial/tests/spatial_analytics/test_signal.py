"""Tests for spatial analytics signal analysis."""

import numpy as np

from fangorn.roots.geospatial.science.signal import (
    analyze_circular,
    analyze_distribution,
    analyze_periodicity,
    analyze_spatial,
    analyze_trend,
    estimate_bandwidth,
)


class TestAnalyzePeriodicity:
    def test_detects_known_period(self):
        """A pure sine wave should produce a single dominant period."""
        stride = 1.0
        period = 24.0
        n = 500
        t = np.arange(n) * stride
        values = np.sin(2 * np.pi * t / period)

        result = analyze_periodicity(values, stride_hours=stride, n_permutations=0)

        assert result["n_periods"] >= 1
        dominant = result["dominant_period"]
        assert dominant is not None
        assert abs(dominant["period_hours"] - period) < 2.0

    def test_empty_input(self):
        result = analyze_periodicity(np.array([1.0, 2.0]), stride_hours=1.0)
        assert result["n_periods"] == 0

    def test_returns_kernel_params(self):
        values = np.random.default_rng(42).normal(size=200)
        result = analyze_periodicity(values, stride_hours=1.0, n_permutations=0)
        assert "kernel_params" in result
        assert "dampening" in result["kernel_params"]


class TestAnalyzeSpatial:
    def test_clustered_data(self):
        rng = np.random.default_rng(42)
        lats = np.concatenate([rng.normal(0, 0.1, 100), rng.normal(5, 0.1, 100)])
        lons = np.concatenate([rng.normal(0, 0.1, 100), rng.normal(5, 0.1, 100)])

        result = analyze_spatial(lats, lons)

        assert result["nn_median_km"] > 0
        assert result["bandwidth_km"] > 0
        assert "kernel_params" in result

    def test_single_point(self):
        result = analyze_spatial(np.array([0.0]), np.array([0.0]))
        assert result["bandwidth_km"] == 80.0


class TestAnalyzeDistribution:
    def test_normal_distribution(self):
        values = np.random.default_rng(42).normal(10, 2, 500)
        result = analyze_distribution(values)

        assert abs(result["skewness"]) < 1.0
        assert result["log_transform"] is False
        assert "kernel_params" in result

    def test_heavy_tailed(self):
        values = np.random.default_rng(42).exponential(1, 500) * 100
        result = analyze_distribution(values)

        assert result["log_transform"] is True


class TestAnalyzeCircular:
    def test_concentrated_bearings(self):
        rng = np.random.default_rng(42)
        bearings = rng.vonmises(0, 5, 200) * 180 / np.pi % 360

        result = analyze_circular(bearings)

        assert result["R1"] > 0.5
        assert result["kappa"] > 1.0
        assert "kernel_params" in result

    def test_uniform_bearings(self):
        bearings = np.linspace(0, 360, 200)
        result = analyze_circular(bearings)
        assert result["R1"] < 0.2


class TestAnalyzeTrend:
    def test_increasing_trend(self):
        values = np.arange(100, dtype=float) + np.random.default_rng(42).normal(
            0, 1, 100
        )
        result = analyze_trend(values, stride_hours=1.0)

        assert result["slope_pct_month"] > 0
        assert "kernel_params" in result

    def test_flat_series(self):
        values = np.ones(100) + np.random.default_rng(42).normal(0, 0.01, 100)
        result = analyze_trend(values, stride_hours=1.0)
        assert abs(result["slope_pct_month"]) < 5


class TestEstimateBandwidth:
    def test_returns_positive(self):
        values = np.random.default_rng(42).normal(0, 1, 100)
        result = estimate_bandwidth(values)
        assert result["bandwidth"] > 0

    def test_log_mode(self):
        values = np.random.default_rng(42).exponential(1, 100)
        result = estimate_bandwidth(values, log=True)
        assert result["bandwidth"] > 0
