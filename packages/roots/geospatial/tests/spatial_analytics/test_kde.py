"""Tests for spatial analytics KDE and kernel modules."""

import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science.kde.estimator import ProductKDE
from fangorn.roots.geospatial.science.kde.kernels import (
    CompositeCyclicDecayKernel,
    CyclicKernel,
    DecayKernel,
    GaussianKernel,
    SpatialKernel,
    VonMisesKernel,
)


class TestSpatialKernel:
    def test_fit_and_weights(self):
        rng = np.random.default_rng(42)
        lats = rng.uniform(-1, 1, 100)
        lons = rng.uniform(-1, 1, 100)

        sk = SpatialKernel(bandwidth_km=50.0, adaptive=False)
        sk.fit(lats, lons)

        weights, idx = sk.weights((0.0, 0.0))
        assert len(weights) > 0
        assert len(idx) > 0
        assert all(w >= 0 for w in weights)

    def test_adaptive_bandwidth(self):
        rng = np.random.default_rng(42)
        lats = rng.uniform(-1, 1, 200)
        lons = rng.uniform(-1, 1, 200)

        sk = SpatialKernel(bandwidth_km=80.0, adaptive=True)
        sk.fit(lats, lons)

        assert sk._bw is not None
        assert sk._bw.std() > 0  # bandwidths should vary

    def test_far_query_returns_empty(self):
        lats = np.array([0.0, 0.1])
        lons = np.array([0.0, 0.1])

        sk = SpatialKernel(bandwidth_km=10.0, adaptive=False)
        sk.fit(lats, lons)

        weights, idx = sk.weights((50.0, 50.0))
        assert len(weights) == 0


class TestGaussianKernel:
    def test_peak_at_query(self):
        obs = np.array([5.0, 10.0, 15.0])
        gk = GaussianKernel(bandwidth=2.0)

        w_at_10 = gk.weights(10.0, obs)
        w_at_0 = gk.weights(0.0, obs)

        assert w_at_10.sum() > w_at_0.sum()

    def test_log_mode(self):
        obs = np.array([1.0, 10.0, 100.0])
        gk = GaussianKernel(bandwidth=1.0, log=True)
        w = gk.weights(10.0, obs)
        assert len(w) == 3
        assert all(np.isfinite(w))


class TestVonMisesKernel:
    def test_peak_at_query_bearing(self):
        obs = np.array([0.0, 90.0, 180.0, 270.0])
        vk = VonMisesKernel(kappa=5.0)

        w_at_0 = vk.weights(0.0, obs)
        assert w_at_0[0] > w_at_0[2]  # 0° closer to 0° than 180°


class TestDecayKernel:
    def test_recent_higher_weight(self):
        obs = np.array([0.0, 100.0, 200.0])  # hours
        dk = DecayKernel(halflife_hours=100.0)

        w = dk.weights(200.0, obs)
        assert w[2] > w[0]  # most recent has highest weight


class TestCompositeCyclicDecayKernel:
    def _make_cyclic(self):
        periods = pd.DataFrame({
            "period_hours": [24.0],
            "power_fraction": [1.0],
        })
        return CyclicKernel(periods=periods, dampening=0.5)

    def _make_decay(self):
        return DecayKernel(halflife_hours=100.0)

    def test_weights_are_product_of_components(self):
        ck = self._make_cyclic()
        dk = self._make_decay()
        composite = CompositeCyclicDecayKernel(cyclic=ck, decay=dk)

        obs = np.array([0.0, 50.0, 100.0, 150.0])
        query = 200.0

        expected = ck.weights(query, obs) * dk.weights(query, obs)
        result = composite.weights(query, obs)
        np.testing.assert_allclose(result, expected)

    def test_weights_with_obs_idx(self):
        ck = self._make_cyclic()
        dk = self._make_decay()
        composite = CompositeCyclicDecayKernel(cyclic=ck, decay=dk)

        obs = np.array([0.0, 50.0, 100.0, 150.0])
        idx = np.array([1, 3])
        query = 200.0

        expected = ck.weights(query, obs, obs_idx=idx) * dk.weights(
            query, obs, obs_idx=idx
        )
        result = composite.weights(query, obs, obs_idx=idx)
        np.testing.assert_allclose(result, expected)

    def test_in_product_kde(self):
        """Composite kernel works end-to-end inside ProductKDE."""
        rng = np.random.default_rng(42)
        n = 50
        lats = rng.uniform(-1, 1, n)
        lons = rng.uniform(-1, 1, n)
        times = np.arange(n, dtype=float) * 3.0  # hours

        sk = SpatialKernel(bandwidth_km=100.0, adaptive=False)
        sk.fit(lats, lons)

        ck = self._make_cyclic()
        dk = self._make_decay()
        composite = CompositeCyclicDecayKernel(cyclic=ck, decay=dk)

        kde = ProductKDE(
            kernels={"space": sk, "time": composite},
            data={"time": times},
        )
        density = kde.evaluate({"space": (0.0, 0.0), "time": 100.0})
        assert density > 0


class TestProductKDE:
    def test_spatial_only(self):
        rng = np.random.default_rng(42)
        lats = rng.uniform(-1, 1, 50)
        lons = rng.uniform(-1, 1, 50)

        sk = SpatialKernel(bandwidth_km=100.0, adaptive=False)
        sk.fit(lats, lons)

        kde = ProductKDE(kernels={"space": sk}, data={})
        density = kde.evaluate({"space": (0.0, 0.0)})
        assert density > 0

    def test_spatial_plus_speed(self):
        rng = np.random.default_rng(42)
        n = 50
        lats = rng.uniform(-1, 1, n)
        lons = rng.uniform(-1, 1, n)
        speeds = rng.uniform(0, 20, n)

        sk = SpatialKernel(bandwidth_km=100.0, adaptive=False)
        sk.fit(lats, lons)
        gk = GaussianKernel(bandwidth=3.0)

        kde = ProductKDE(
            kernels={"space": sk, "speed": gk},
            data={"speed": speeds},
        )
        density = kde.evaluate({"space": (0.0, 0.0), "speed": 10.0})
        assert density >= 0

    def test_precompute_grid(self):
        rng = np.random.default_rng(42)
        lats = rng.uniform(-1, 1, 30)
        lons = rng.uniform(-1, 1, 30)

        sk = SpatialKernel(bandwidth_km=100.0, adaptive=False)
        sk.fit(lats, lons)

        kde = ProductKDE(kernels={"space": sk}, data={})
        grid_lats = np.linspace(-1, 1, 5)
        grid_lons = np.linspace(-1, 1, 5)

        grid_data = kde.precompute_grid(grid_lats, grid_lons)
        result = kde.evaluate_grid(grid_data, {})

        assert len(result) == 25
        assert any(r > 0 for r in result)
