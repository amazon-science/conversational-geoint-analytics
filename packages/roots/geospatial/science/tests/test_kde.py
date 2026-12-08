"""Tests for fangorn.roots.geospatial.science.kde — kernels, the product estimator, evaluation."""

import numpy as np
import pandas as pd
import pytest

from fangorn.roots.geospatial.science import (
    CyclicKernel,
    GaussianKernel,
    ProductKDE,
    SpatialKernel,
    VonMisesKernel,
)


class TestSpatialKernel:
    def test_fit_and_query(self):
        lats = np.linspace(55.0, 55.5, 100)
        lons = np.linspace(11.0, 11.5, 100)
        sk = SpatialKernel(bandwidth_km=20.0, adaptive=True)
        sk.fit(lats, lons)
        w, idx = sk.weights((55.25, 11.25), None)
        assert len(w) > 0
        assert np.all(w > 0)

    def test_no_neighbors_far_away(self):
        lats = np.array([55.0, 55.1])
        lons = np.array([11.0, 11.1])
        sk = SpatialKernel(bandwidth_km=1.0, adaptive=False)
        sk.fit(lats, lons)
        w, idx = sk.weights((60.0, 20.0), None)
        assert len(w) == 0


class TestCyclicKernel:
    def test_vonmises_composition(self):
        periods = pd.DataFrame({"period_hours": [24.0], "power_fraction": [1.0]})
        ck = CyclicKernel(periods=periods, dampening=0.5, composition="vonmises")
        # Same phase (Δt=24h) should have high weight
        obs = np.array([0.0, 24.0, 48.0, 12.0])
        w = ck.weights(0.0, obs)
        assert w[0] > 0  # Δt=0 → perfect phase
        assert w[1] > w[3]  # Δt=24 (same phase) > Δt=12 (opposite phase)

    def test_vonmises_composition_mean_approx_one(self):
        """Division by I₀(κ) keeps mean ≈ 1 (not 1/(2π)^n)."""
        periods = pd.DataFrame({"period_hours": [24.0], "power_fraction": [1.0]})
        ck = CyclicKernel(periods=periods, dampening=0.5, composition="vonmises")
        # Sample uniformly over one full period
        obs = np.linspace(0, 24, 1000, endpoint=False)
        w = ck.weights(0.0, obs)
        # Mean should be ≈ 1 (I₀ normalization), not ≈ 1/(2π) ≈ 0.159
        assert 0.8 < w.mean() < 1.2

    def test_multiplicative_composition(self):
        periods = pd.DataFrame({"period_hours": [24.0], "power_fraction": [1.0]})
        ck = CyclicKernel(periods=periods, dampening=0.5, composition="multiplicative")
        obs = np.array([0.0, 24.0, 12.0])
        w = ck.weights(0.0, obs)
        assert w[1] > w[2]  # Same phase > opposite phase

    def test_no_periods_returns_ones(self):
        ck = CyclicKernel(periods=None, dampening=0.5)
        obs = np.array([0.0, 100.0, 500.0])
        w = ck.weights(0.0, obs)
        np.testing.assert_array_equal(w, np.ones(3))


class TestProductKDE:
    @pytest.fixture
    def spatial_kde(self):
        rng = np.random.default_rng(42)
        lats = rng.normal(55.0, 0.1, 200)
        lons = rng.normal(11.0, 0.1, 200)
        sk = SpatialKernel(bandwidth_km=10.0, adaptive=True)
        sk.fit(lats, lons)
        return ProductKDE(kernels={"space": sk}, data={})

    def test_spatial_only(self, spatial_kde):
        """Spatial-only KDE should work without any other kernels."""
        d = spatial_kde.evaluate({"space": (55.0, 11.0)})
        assert d > 0
        # Far away should be zero
        d_far = spatial_kde.evaluate({"space": (60.0, 20.0)})
        assert d_far == 0.0

    def test_spatial_plus_temporal(self):
        """Composing spatial + temporal should give different results than spatial alone."""
        rng = np.random.default_rng(42)
        n = 200
        lats = rng.normal(55.0, 0.1, n)
        lons = rng.normal(11.0, 0.1, n)
        times = rng.uniform(0, 2000, n)

        sk = SpatialKernel(bandwidth_km=10.0, adaptive=True)
        sk.fit(lats, lons)

        periods = pd.DataFrame({"period_hours": [24.0], "power_fraction": [1.0]})
        ck = CyclicKernel(periods=periods, dampening=0.5, composition="vonmises")

        kde_spatial = ProductKDE(kernels={"space": sk}, data={})
        kde_both = ProductKDE(kernels={"space": sk, "time": ck}, data={"time": times})

        d_spatial = kde_spatial.evaluate({"space": (55.0, 11.0)})
        d_both = kde_both.evaluate({"space": (55.0, 11.0), "time": 24.0})
        # Should be different (temporal modulation changes the result)
        assert d_spatial != d_both

    def test_spatial_plus_speed_plus_bearing(self):
        """Full multi-dimensional product KDE."""
        rng = np.random.default_rng(42)
        n = 200
        lats = rng.normal(55.0, 0.1, n)
        lons = rng.normal(11.0, 0.1, n)
        speeds = rng.normal(12.0, 2.0, n)
        bearings = rng.normal(90.0, 20.0, n) % 360

        sk = SpatialKernel(bandwidth_km=10.0, adaptive=True)
        sk.fit(lats, lons)

        kde = ProductKDE(
            kernels={
                "space": sk,
                "speed": GaussianKernel(bandwidth=2.0),
                "bearing": VonMisesKernel(kappa=4.0),
            },
            data={"speed": speeds, "bearing": bearings},
        )

        # Query matching the data distribution center
        d = kde.evaluate({"space": (55.0, 11.0), "speed": 12.0, "bearing": 90.0})
        assert d > 0

        # Query with wrong bearing should get lower density
        d_wrong = kde.evaluate({"space": (55.0, 11.0), "speed": 12.0, "bearing": 270.0})
        assert d > d_wrong


class TestEvaluateParticles:
    @pytest.fixture
    def kde_with_data(self):
        rng = np.random.default_rng(42)
        n = 200
        lats = rng.normal(55.0, 0.1, n)
        lons = rng.normal(11.0, 0.1, n)
        speeds = rng.normal(12.0, 2.0, n)
        bearings = rng.normal(90.0, 20.0, n) % 360
        sk = SpatialKernel(bandwidth_km=10.0, adaptive=True)
        sk.fit(lats, lons)
        return ProductKDE(
            kernels={
                "space": sk,
                "speed": GaussianKernel(bandwidth=2.0),
                "bearing": VonMisesKernel(kappa=4.0),
            },
            data={"speed": speeds, "bearing": bearings},
        )

    def test_returns_positive_near_data(self, kde_with_data):
        lats = np.array([55.0, 55.05])
        lons = np.array([11.0, 11.05])
        speeds = np.array([12.0, 12.0])
        bearings = np.array([90.0, 90.0])
        densities = kde_with_data.evaluate_particles(lats, lons, speeds, bearings)
        assert densities.shape == (2,)
        assert np.all(densities > 0)

    def test_zero_far_from_data(self, kde_with_data):
        lats = np.array([70.0])
        lons = np.array([30.0])
        densities = kde_with_data.evaluate_particles(lats, lons)
        assert densities[0] == 0.0

    def test_consistent_with_evaluate(self, kde_with_data):
        lats = np.array([55.0])
        lons = np.array([11.0])
        speeds = np.array([12.0])
        bearings = np.array([90.0])
        particle_d = kde_with_data.evaluate_particles(lats, lons, speeds, bearings)[0]
        single_d = kde_with_data.evaluate({
            "space": (55.0, 11.0),
            "speed": 12.0,
            "bearing": 90.0,
        })
        np.testing.assert_allclose(particle_d, single_d, rtol=1e-10)


class TestSpatialGradient:
    @pytest.fixture
    def kde_with_cluster(self):
        """KDE with a clear cluster at (55.0, 11.0)."""
        rng = np.random.default_rng(42)
        n = 300
        lats = rng.normal(55.0, 0.02, n)
        lons = rng.normal(11.0, 0.02, n)
        sk = SpatialKernel(bandwidth_km=5.0, adaptive=True)
        sk.fit(lats, lons)
        return ProductKDE(kernels={"space": sk}, data={})

    def test_gradient_points_toward_cluster(self, kde_with_cluster):
        # Gradient changes sign across the cluster center (monotonic in lat)
        test_lats = np.array([54.98, 55.0, 55.02])
        test_lons = np.full(3, 11.0)
        grad_lat, _ = kde_with_cluster.spatial_gradient(test_lats, test_lons)
        # Gradient should be non-zero away from center and change monotonically
        assert grad_lat[0] != 0.0
        assert grad_lat[0] < grad_lat[1] < grad_lat[2]

    def test_gradient_zero_far_from_data(self, kde_with_cluster):
        lats = np.array([70.0])
        lons = np.array([30.0])
        grad_lat, grad_lon = kde_with_cluster.spatial_gradient(lats, lons)
        assert grad_lat[0] == 0.0
        assert grad_lon[0] == 0.0

    def test_gradient_shape(self, kde_with_cluster):
        lats = np.array([54.9, 55.0, 55.1])
        lons = np.array([11.0, 11.0, 11.0])
        grad_lat, grad_lon = kde_with_cluster.spatial_gradient(lats, lons)
        assert grad_lat.shape == (3,)
        assert grad_lon.shape == (3,)


class TestModeDetect:
    @pytest.fixture
    def bimodal_kde(self):
        """KDE with two clear speed clusters at ~5 and ~20."""
        rng = np.random.default_rng(42)
        speeds = np.concatenate([rng.normal(5.0, 0.5, 150), rng.normal(20.0, 0.5, 150)])
        lats = rng.normal(55.0, 0.1, 300)
        lons = rng.normal(11.0, 0.1, 300)
        sk = SpatialKernel(bandwidth_km=20.0, adaptive=True)
        sk.fit(lats, lons)
        return ProductKDE(
            kernels={"space": sk, "speed": GaussianKernel(bandwidth=1.0)},
            data={"speed": speeds},
        )

    def test_detects_two_modes(self, bimodal_kde):
        modes = bimodal_kde.mode_detect("speed", eval_range=(0, 25))
        assert len(modes) >= 2
        values = [m["value"] for m in modes]
        # Should find modes near 5 and 20
        assert any(3 < v < 7 for v in values)
        assert any(18 < v < 22 for v in values)

    def test_mode_structure(self, bimodal_kde):
        modes = bimodal_kde.mode_detect("speed", eval_range=(0, 25))
        for m in modes:
            assert "value" in m
            assert "density" in m
            assert "ratio_to_peak" in m
            assert 0 < m["ratio_to_peak"] <= 1.0

    def test_sorted_by_density(self, bimodal_kde):
        modes = bimodal_kde.mode_detect("speed", eval_range=(0, 25))
        densities = [m["density"] for m in modes]
        assert densities == sorted(densities, reverse=True)


class TestGaussianKernelOptions:
    """Tests for GaussianKernel normalized flag and array query support."""

    def test_unnormalized_default(self):
        """Default (normalized=False) returns exp(-0.5*u^2) without constant."""
        kernel = GaussianKernel(bandwidth=2.0)
        obs = np.array([10.0, 12.0, 14.0])
        w = kernel.weights(12.0, obs)
        # At query=obs, u=0, exp(0)=1
        assert w[1] == pytest.approx(1.0)

    def test_normalized_divides_by_bandwidth_sqrt2pi(self):
        """normalized=True divides by bandwidth * sqrt(2pi)."""
        kernel_norm = GaussianKernel(bandwidth=2.0, normalized=True)
        kernel_unnorm = GaussianKernel(bandwidth=2.0, normalized=False)
        obs = np.array([10.0, 12.0, 14.0])
        w_norm = kernel_norm.weights(12.0, obs)
        w_unnorm = kernel_unnorm.weights(12.0, obs)
        ratio = w_unnorm / w_norm
        expected_ratio = 2.0 * np.sqrt(2 * np.pi)
        np.testing.assert_allclose(ratio, expected_ratio, rtol=1e-10)

    def test_array_query(self):
        """GaussianKernel accepts array queries (for batch_lookup)."""
        kernel = GaussianKernel(bandwidth=1.0)
        obs = np.array([5.0, 10.0, 15.0])
        queries = np.array([5.0, 10.0, 15.0])
        w = kernel.weights(queries, obs)
        # Each query matches one observation exactly
        assert w[0] == pytest.approx(1.0)
        assert w[1] == pytest.approx(1.0)
        assert w[2] == pytest.approx(1.0)


class TestVonMisesKernelOptions:
    """Tests for VonMisesKernel radians/normalized flags."""

    def test_normalized_proportional_to_scipy(self):
        """normalized=True matches scipy vonmises.pdf exactly."""
        from scipy.stats import vonmises

        kernel = VonMisesKernel(kappa=4.0, normalized=True)
        obs = np.array([0.0, 45.0, 90.0, 180.0])
        w = kernel.weights(60.0, obs)
        expected = vonmises.pdf(np.deg2rad(60.0) - np.deg2rad(obs), 4.0)
        np.testing.assert_allclose(w, expected, rtol=1e-10)

    def test_radians_mode_skips_conversion(self):
        """radians=True uses inputs directly without deg2rad."""
        kernel_deg = VonMisesKernel(kappa=8.0, radians=False)
        kernel_rad = VonMisesKernel(kappa=8.0, radians=True)
        obs_deg = np.array([0.0, 90.0, 180.0])
        obs_rad = np.deg2rad(obs_deg)
        w_deg = kernel_deg.weights(45.0, obs_deg)
        w_rad = kernel_rad.weights(np.deg2rad(45.0), obs_rad)
        np.testing.assert_allclose(w_deg, w_rad, rtol=1e-12)

    def test_obs_idx_slicing(self):
        """obs_idx parameter slices observations correctly."""
        kernel = VonMisesKernel(kappa=4.0)
        obs = np.array([0.0, 45.0, 90.0, 135.0, 180.0])
        idx = np.array([1, 3])
        w = kernel.weights(45.0, obs, obs_idx=idx)
        assert len(w) == 2
        assert w[0] > w[1]  # 45 is closer to obs[1]=45 than obs[3]=135


class TestCyclicGaussianKernel:
    """Tests for the new CyclicGaussianKernel."""

    def test_same_value_highest(self):
        from fangorn.roots.geospatial.science.kde.kernels import CyclicGaussianKernel

        kernel = CyclicGaussianKernel(bandwidth=3.0, period=24.0)
        obs = np.array([6.0, 12.0, 18.0, 23.0])
        w = kernel.weights(12.0, obs)
        assert w[1] == w.max()

    def test_wraparound(self):
        """23:00 is closer to 01:00 than to 12:00 on a 24h cycle."""
        from fangorn.roots.geospatial.science.kde.kernels import CyclicGaussianKernel

        kernel = CyclicGaussianKernel(bandwidth=3.0, period=24.0)
        obs = np.array([1.0, 12.0])
        w = kernel.weights(23.0, obs)
        assert w[0] > w[1]

    def test_day_of_week_period(self):
        """Works with period=7 for day-of-week."""
        from fangorn.roots.geospatial.science.kde.kernels import CyclicGaussianKernel

        kernel = CyclicGaussianKernel(bandwidth=2.0, period=7.0)
        # Sunday (6) is 1 day from Monday (0) via wraparound
        obs = np.array([0.0, 3.0])
        w = kernel.weights(6.0, obs)
        assert w[0] > w[1]  # Monday is closer to Sunday than Wednesday

    def test_array_query(self):
        """Accepts array queries for vectorized batch usage."""
        from fangorn.roots.geospatial.science.kde.kernels import CyclicGaussianKernel

        kernel = CyclicGaussianKernel(bandwidth=2.0, period=24.0)
        obs = np.array([6.0, 12.0, 18.0])
        queries = np.array([6.0, 12.0, 18.0])
        w = kernel.weights(queries, obs)
        # Each query matches one observation exactly → max weight
        np.testing.assert_allclose(w, 1.0)
