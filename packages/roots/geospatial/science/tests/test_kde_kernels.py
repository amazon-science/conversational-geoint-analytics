"""Unit tests for the kernel classes in fangorn.roots.geospatial.science.kde.kernels.

Every kernel has a closed form, so the assertions here pin exact analytic
values (peak height, half-life decay, phase zeros, harmonic periodicity) plus
the structural invariants each class documents.
"""

import numpy as np
import pandas as pd
import pytest
from scipy.special import i0

from fangorn.roots.geospatial.science.kde.kernels import (
    EARTH_RADIUS_KM,
    CompositeCyclicDecayKernel,
    CyclicGaussianKernel,
    CyclicKernel,
    DecayKernel,
    Kernel,
    SpatialKernel,
    _to_hours,
    _to_hours_vec,
    _vonmises_weight,
)

SHAPE_KERNELS = ["quartic", "epanechnikov", "triweight"]


def shape_profile(name: str, u: np.ndarray) -> np.ndarray:
    """Evaluate the unnormalized shape function of a compact spatial kernel.

    Args:
        name: One of "quartic", "epanechnikov", "triweight".
        u: Scaled distances (distance / bandwidth).

    Returns:
        Shape values, zero outside the unit support.
    """
    exponent = {"epanechnikov": 1, "quartic": 2, "triweight": 3}[name]
    return np.where(u <= 1, (1 - u**2) ** exponent, 0.0)


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in kilometres between two degree coordinates.

    Args:
        lat1: Latitude of the first point in degrees.
        lon1: Longitude of the first point in degrees.
        lat2: Latitude of the second point in degrees.
        lon2: Longitude of the second point in degrees.

    Returns:
        Distance in kilometres on a sphere of radius EARTH_RADIUS_KM.
    """
    p1, p2 = np.deg2rad([lat1, lat2])
    dlat = p2 - p1
    dlon = np.deg2rad(lon2 - lon1)
    a = np.sin(dlat / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dlon / 2) ** 2
    return float(2 * EARTH_RADIUS_KM * np.arcsin(np.sqrt(a)))


def single_period_frame(
    period_hours: float = 24.0, power_fraction: float = 1.0
) -> pd.DataFrame:
    """Build a one-row period table for CyclicKernel.

    Args:
        period_hours: The period in hours.
        power_fraction: Unnormalized power weight for the period.

    Returns:
        DataFrame with columns ``period_hours`` and ``power_fraction``.
    """
    return pd.DataFrame({
        "period_hours": [period_hours],
        "power_fraction": [power_fraction],
    })


def two_period_frame() -> pd.DataFrame:
    """Build a two-row daily/weekly period table with equal power.

    Returns:
        DataFrame with columns ``period_hours`` and ``power_fraction``.
    """
    return pd.DataFrame({
        "period_hours": [24.0, 168.0],
        "power_fraction": [0.5, 0.5],
    })


class TestEarthRadiusConstant:
    """The Earth radius must be pinned against an external reference.

    Every distance assertion elsewhere in this file builds its expectation with
    the same ``EARTH_RADIUS_KM`` the kernels use, so those tests are
    self-consistent by construction and cannot detect a wrong value. This test
    exists to supply the missing external oracle.

    The tolerance admits any defensible spherical radius (the IUGG mean of
    6371.0088 km and the common 6371.0 rounding differ by 1.4e-6 relative) while
    rejecting a substantively wrong figure such as the equatorial radius.
    """

    def test_matches_the_iugg_mean_earth_radius(self):
        iugg_mean_km = 6371.0088
        assert EARTH_RADIUS_KM == pytest.approx(iugg_mean_km, rel=1e-4)

    def test_is_not_the_equatorial_or_polar_radius(self):
        """Those differ from the mean by ~0.3%, well outside the tolerance."""
        assert EARTH_RADIUS_KM != pytest.approx(6378.137, rel=1e-4)  # equatorial
        assert EARTH_RADIUS_KM != pytest.approx(6356.752, rel=1e-4)  # polar


class TestKernelBaseClass:
    def test_instantiating_the_abstract_base_raises_type_error(self):
        with pytest.raises(TypeError, match="abstract"):
            Kernel()

    def test_all_concrete_kernels_subclass_the_base(self):
        concrete = [
            SpatialKernel,
            CyclicKernel,
            DecayKernel,
            CyclicGaussianKernel,
            CompositeCyclicDecayKernel,
        ]

        assert all(issubclass(cls, Kernel) for cls in concrete)


class TestVonMisesPrimitive:
    def test_peak_at_zero_offset_equals_exp_kappa(self):
        np.testing.assert_allclose(
            _vonmises_weight(np.array([0.0]), 3.0), np.exp(3.0), rtol=1e-12
        )

    def test_weight_is_symmetric_in_the_sign_of_the_offset(self):
        delta = np.array([0.1, 0.7, 2.0, 3.0])

        np.testing.assert_allclose(
            _vonmises_weight(delta, 2.5),
            _vonmises_weight(-delta, 2.5),
            rtol=1e-12,
        )

    def test_normalization_divides_by_two_pi_times_bessel_i0(self):
        delta = np.array([0.0, 0.5, 1.5])
        kappa = 2.0

        normalized = _vonmises_weight(delta, kappa, normalized=True)
        raw = _vonmises_weight(delta, kappa)

        np.testing.assert_allclose(
            normalized, raw / (2 * np.pi * i0(kappa)), rtol=1e-12
        )

    def test_per_observation_kappa_array_broadcasts_elementwise(self):
        delta = np.zeros(3)
        kappas = np.array([0.5, 1.0, 2.0])

        np.testing.assert_allclose(
            _vonmises_weight(delta, kappas), np.exp(kappas), rtol=1e-12
        )


class TestSpatialKernelShapeFunctions:
    @pytest.mark.parametrize("shape", SHAPE_KERNELS)
    def test_peak_weight_equals_inverse_squared_bandwidth(self, shape):
        kernel = SpatialKernel(bandwidth_km=100.0, adaptive=False, kernel=shape).fit(
            np.array([55.0]), np.array([11.0])
        )

        weights, idx = kernel.weights((55.0, 11.0))

        np.testing.assert_allclose(weights, [1.0 / 100.0**2], rtol=1e-12)
        assert idx.tolist() == [0]

    @pytest.mark.parametrize("shape", SHAPE_KERNELS)
    def test_weight_matches_closed_form_shape_over_squared_bandwidth(self, shape):
        lats = np.array([55.0, 55.0])
        lons = np.array([11.0, 11.5])
        bandwidth = 100.0
        kernel = SpatialKernel(
            bandwidth_km=bandwidth, adaptive=False, kernel=shape
        ).fit(lats, lons)

        weights, idx = kernel.weights((55.0, 11.0))

        distances = np.array([haversine_km(55.0, 11.0, lats[i], lons[i]) for i in idx])
        expected = shape_profile(shape, distances / bandwidth) / bandwidth**2
        np.testing.assert_allclose(weights, expected, rtol=1e-9)

    def test_shape_ordering_is_epanechnikov_above_quartic_above_triweight(self):
        """Inside the support (1-u^2) > (1-u^2)^2 > (1-u^2)^3 for 0 < u < 1."""
        lats = np.array([55.0, 55.0])
        lons = np.array([11.0, 11.5])
        weights = {}
        for shape in SHAPE_KERNELS:
            kernel = SpatialKernel(
                bandwidth_km=100.0, adaptive=False, kernel=shape
            ).fit(lats, lons)
            weights[shape] = kernel.weights((55.0, 11.0))[0][1]

        assert weights["epanechnikov"] > weights["quartic"]
        assert weights["quartic"] > weights["triweight"]

    def test_unknown_kernel_name_falls_back_to_quartic(self):
        lats = np.array([55.0, 55.0])
        lons = np.array([11.0, 11.5])
        unknown = SpatialKernel(
            bandwidth_km=100.0, adaptive=False, kernel="not-a-kernel"
        ).fit(lats, lons)
        quartic = SpatialKernel(
            bandwidth_km=100.0, adaptive=False, kernel="quartic"
        ).fit(lats, lons)

        np.testing.assert_allclose(
            unknown.weights((55.0, 11.0))[0],
            quartic.weights((55.0, 11.0))[0],
            rtol=1e-12,
        )

    @pytest.mark.parametrize("shape", SHAPE_KERNELS)
    def test_weights_decrease_monotonically_with_distance(self, shape):
        lats = np.full(5, 55.0)
        lons = 11.0 + np.array([0.0, 0.1, 0.2, 0.3, 0.4])
        kernel = SpatialKernel(bandwidth_km=100.0, adaptive=False, kernel=shape).fit(
            lats, lons
        )

        weights, idx = kernel.weights((55.0, 11.0))
        ordered = weights[np.argsort(idx)]

        assert np.all(np.diff(ordered) < 0)


class TestSpatialKernelBatchWeights:
    @pytest.mark.parametrize("shape", SHAPE_KERNELS)
    def test_batch_results_match_sequential_calls(self, shape):
        rng = np.random.default_rng(2)
        lats = rng.normal(55.0, 0.3, 60)
        lons = rng.normal(11.0, 0.3, 60)
        kernel = SpatialKernel(bandwidth_km=30.0, adaptive=False, kernel=shape).fit(
            lats, lons
        )
        queries = np.array([[55.0, 11.0], [55.2, 11.1], [54.8, 10.9]])

        batched = kernel.batch_weights(queries)

        assert len(batched) == len(queries)
        for (bw, bidx), query in zip(batched, queries):
            sw, sidx = kernel.weights(tuple(query))
            np.testing.assert_allclose(bw, sw, rtol=1e-12)
            np.testing.assert_array_equal(bidx, sidx)

    def test_empty_query_array_returns_empty_list(self):
        kernel = SpatialKernel(bandwidth_km=30.0, adaptive=False).fit(
            np.array([55.0]), np.array([11.0])
        )

        assert kernel.batch_weights(np.empty((0, 2))) == []

    def test_queries_beyond_every_bandwidth_return_empty_weight_arrays(self):
        kernel = SpatialKernel(bandwidth_km=10.0, adaptive=False).fit(
            np.array([55.0, 55.1]), np.array([11.0, 11.1])
        )

        results = kernel.batch_weights(np.array([[0.0, 0.0], [-30.0, 40.0]]))

        assert len(results) == 2
        for weights, idx in results:
            assert weights.size == 0
            assert idx.size == 0

    def test_mixed_batch_keeps_empty_and_populated_queries_aligned(self):
        kernel = SpatialKernel(bandwidth_km=20.0, adaptive=False).fit(
            np.array([55.0, 55.05]), np.array([11.0, 11.05])
        )

        results = kernel.batch_weights(np.array([[55.0, 11.0], [0.0, 0.0]]))

        assert results[0][0].size > 0
        assert results[1][0].size == 0


class TestSpatialKernelAdaptiveBandwidth:
    def test_geometric_mean_of_adaptive_bandwidths_equals_reference(self):
        """Abramson's law is multiplicative about the pilot bandwidth."""
        rng = np.random.default_rng(8)
        lats = rng.normal(55.0, 0.05, 200)
        lons = rng.normal(11.0, 0.05, 200)
        kernel = SpatialKernel(
            bandwidth_km=50.0, adaptive=True, clamp_factor=100.0
        ).fit(lats, lons)

        geometric_mean = float(np.exp(np.mean(np.log(kernel._bw))))

        np.testing.assert_allclose(geometric_mean, 50.0, rtol=1e-9)

    def test_dense_neighbourhoods_receive_smaller_bandwidths(self):
        rng = np.random.default_rng(9)
        dense_lats = rng.normal(55.0, 0.02, 100)
        dense_lons = rng.normal(11.0, 0.02, 100)
        sparse_lats = np.array([57.0, 57.5])
        sparse_lons = np.array([14.0, 14.5])
        kernel = SpatialKernel(bandwidth_km=50.0, adaptive=True).fit(
            np.concatenate([dense_lats, sparse_lats]),
            np.concatenate([dense_lons, sparse_lons]),
        )

        assert kernel._bw[:100].max() < kernel._bw[100:].min()

    def test_adaptive_bandwidths_stay_inside_the_clamp_window(self):
        rng = np.random.default_rng(10)
        lats = np.concatenate([rng.normal(55.0, 0.01, 150), np.array([60.0, 61.0])])
        lons = np.concatenate([rng.normal(11.0, 0.01, 150), np.array([20.0, 21.0])])
        kernel = SpatialKernel(bandwidth_km=40.0, adaptive=True, clamp_factor=2.0).fit(
            lats, lons
        )

        assert kernel._bw.min() >= 40.0 / 2.0 - 1e-12
        assert kernel._bw.max() <= 40.0 * 2.0 + 1e-12
        np.testing.assert_allclose(kernel._max_bw, kernel._bw.max(), rtol=1e-12)

    def test_disabling_adaptation_gives_one_shared_bandwidth(self):
        rng = np.random.default_rng(12)
        kernel = SpatialKernel(bandwidth_km=25.0, adaptive=False).fit(
            rng.normal(55.0, 0.1, 50), rng.normal(11.0, 0.1, 50)
        )

        np.testing.assert_allclose(kernel._bw, np.full(50, 25.0), rtol=1e-12)
        assert kernel._max_bw == 25.0

    def test_single_observation_uses_the_reference_bandwidth(self):
        kernel = SpatialKernel(bandwidth_km=33.0, adaptive=True).fit(
            np.array([55.0]), np.array([11.0])
        )

        np.testing.assert_allclose(kernel._bw, [33.0], rtol=1e-12)
        assert kernel._max_bw == 33.0

    def test_adaptive_search_radius_covers_the_largest_bandwidth(self):
        """A point just inside max_bw of a wide-bandwidth observation is found."""
        rng = np.random.default_rng(14)
        lats = np.concatenate([rng.normal(55.0, 0.01, 120), np.array([58.0])])
        lons = np.concatenate([rng.normal(11.0, 0.01, 120), np.array([16.0])])
        kernel = SpatialKernel(bandwidth_km=60.0, adaptive=True, clamp_factor=4.0).fit(
            lats, lons
        )

        weights, idx = kernel.weights((58.0, 16.0))

        assert 120 in idx.tolist()
        assert np.all(weights > 0)


class TestCyclicKernelComposition:
    def test_multiplicative_peak_equals_product_of_one_plus_weight_over_beta(self):
        kernel = CyclicKernel(
            periods=two_period_frame(),
            dampening=0.5,
            composition="multiplicative",
        )

        weights = kernel.weights(0.0, np.array([0.0]))

        np.testing.assert_allclose(weights, [(1 + 0.5 / 0.5) ** 2], rtol=1e-12)

    def test_additive_peak_equals_one_over_beta_plus_one(self):
        kernel = CyclicKernel(
            periods=two_period_frame(), dampening=0.5, composition="additive"
        )

        weights = kernel.weights(0.0, np.array([0.0]))

        np.testing.assert_allclose(weights, [1 / 0.5 + 1], rtol=1e-12)

    def test_multiplicative_weight_clips_to_zero_in_antiphase(self):
        kernel = CyclicKernel(
            periods=single_period_frame(24.0),
            dampening=0.5,
            composition="multiplicative",
        )

        weights = kernel.weights(0.0, np.array([12.0]))

        np.testing.assert_allclose(weights, [0.0], atol=0)

    def test_additive_weight_clips_to_zero_in_antiphase(self):
        kernel = CyclicKernel(
            periods=single_period_frame(24.0),
            dampening=0.5,
            composition="additive",
        )

        weights = kernel.weights(0.0, np.array([12.0]))

        np.testing.assert_allclose(weights, [0.0], atol=0)

    def test_weights_repeat_after_a_full_period(self):
        kernel = CyclicKernel(
            periods=single_period_frame(24.0),
            dampening=0.8,
            composition="multiplicative",
        )
        offsets = np.array([0.0, 3.0, 7.0, 11.0])

        base = kernel.weights(0.0, offsets)
        shifted = kernel.weights(0.0, offsets + 24.0)

        np.testing.assert_allclose(base, shifted, rtol=1e-9)

    def test_vonmises_composition_averages_to_one_over_a_period(self):
        """exp(k*cos)/I0(k) has unit mean over a full cycle."""
        kernel = CyclicKernel(
            periods=single_period_frame(24.0),
            dampening=1.0,
            composition="vonmises",
        )
        offsets = np.linspace(0.0, 24.0, 2001)[:-1]

        weights = kernel.weights(0.0, offsets)

        np.testing.assert_allclose(weights.mean(), 1.0, rtol=1e-4)
        assert np.all(weights > 0)

    def test_period_power_fractions_are_renormalized_to_sum_to_one(self):
        unnormalized = pd.DataFrame({
            "period_hours": [24.0, 168.0],
            "power_fraction": [2.0, 2.0],
        })

        kernel = CyclicKernel(
            periods=unnormalized, dampening=0.5, composition="additive"
        )

        _, weights = kernel._period_groups[0]
        np.testing.assert_allclose(weights.sum(), 1.0, rtol=1e-12)
        np.testing.assert_allclose(
            kernel.weights(0.0, np.array([0.0])), [3.0], rtol=1e-12
        )

    def test_absent_periods_give_unit_weight_everywhere(self):
        kernel = CyclicKernel()

        weights = kernel.weights(0.0, np.array([0.0, 5.0, 100.0]))

        np.testing.assert_allclose(weights, np.ones(3), rtol=0, atol=0)

    def test_empty_period_frame_gives_unit_weight_everywhere(self):
        empty = pd.DataFrame(columns=["period_hours", "power_fraction"])

        kernel = CyclicKernel(periods=empty)

        np.testing.assert_allclose(
            kernel.weights(0.0, np.array([0.0, 5.0])), np.ones(2)
        )

    def test_modulation_without_explicit_dampening_uses_the_instance_value(self):
        kernel = CyclicKernel(
            periods=single_period_frame(24.0),
            dampening=0.5,
            composition="multiplicative",
        )
        dt = np.array([0.0, 6.0, 12.0])

        implicit = kernel._compute_modulation(dt, np.array([24.0]), np.array([1.0]))
        explicit = kernel._compute_modulation(
            dt, np.array([24.0]), np.array([1.0]), dampening=0.5
        )

        np.testing.assert_allclose(implicit, explicit, rtol=1e-12)
        np.testing.assert_allclose(implicit, [3.0, 1.0, 0.0], atol=1e-12)

    def test_obs_idx_selects_the_same_weights_as_full_evaluation(self):
        kernel = CyclicKernel(
            periods=two_period_frame(),
            dampening=0.7,
            composition="multiplicative",
        )
        observations = np.array([0.0, 6.0, 12.0, 18.0, 24.0])
        subset = np.array([1, 3])

        full = kernel.weights(0.0, observations)
        sliced = kernel.weights(0.0, observations, obs_idx=subset)

        np.testing.assert_allclose(sliced, full[subset], rtol=1e-12)


class TestCyclicKernelAdaptiveDampening:
    def test_additive_peak_scales_inversely_with_per_observation_dampening(self):
        dampening = np.array([0.5, 1.0, 2.0])
        kernel = CyclicKernel(
            periods=single_period_frame(24.0),
            composition="additive",
            adaptive_dampening=dampening,
        )

        weights = kernel.weights(0.0, np.zeros(3))

        np.testing.assert_allclose(weights, 1.0 / dampening + 1, rtol=1e-12)

    def test_multiplicative_peak_scales_inversely_with_per_observation_dampening(
        self,
    ):
        dampening = np.array([0.5, 1.0, 2.0])
        kernel = CyclicKernel(
            periods=single_period_frame(24.0),
            composition="multiplicative",
            adaptive_dampening=dampening,
        )

        weights = kernel.weights(0.0, np.zeros(3))

        np.testing.assert_allclose(weights, 1.0 + 1.0 / dampening, rtol=1e-12)

    def test_adaptive_dampening_is_sliced_by_obs_idx(self):
        dampening = np.array([0.5, 1.0, 2.0])
        kernel = CyclicKernel(
            periods=single_period_frame(24.0),
            composition="additive",
            adaptive_dampening=dampening,
        )

        sliced = kernel.weights(0.0, np.zeros(3), obs_idx=np.array([2]))

        np.testing.assert_allclose(sliced, [1.0 / 2.0 + 1], rtol=1e-12)

    def test_uniform_adaptive_dampening_matches_the_scalar_setting(self):
        periods = two_period_frame()
        observations = np.array([0.0, 5.0, 13.0, 40.0])
        scalar = CyclicKernel(periods=periods, dampening=0.6)
        per_obs = CyclicKernel(periods=periods, adaptive_dampening=np.full(4, 0.6))

        np.testing.assert_allclose(
            per_obs.weights(0.0, observations),
            scalar.weights(0.0, observations),
            rtol=1e-12,
        )


class TestCyclicKernelPerObservationPeriods:
    def cell_periods(self) -> dict[str, pd.DataFrame]:
        """Build a per-cell period map with one empty entry.

        Returns:
            Mapping of group key to its period table.
        """
        return {
            "a": single_period_frame(24.0),
            "b": single_period_frame(12.0),
            "empty": pd.DataFrame(columns=["period_hours", "power_fraction"]),
        }

    def test_each_group_uses_its_own_period(self):
        groups = np.array(["a", "b"])
        kernel = CyclicKernel(
            cell_periods=self.cell_periods(),
            obs_groups=groups,
            dampening=0.5,
            composition="multiplicative",
        )

        weights = kernel.weights(0.0, np.array([6.0, 6.0]))

        np.testing.assert_allclose(weights[0], 1.0, atol=1e-12)
        np.testing.assert_allclose(weights[1], 0.0, atol=1e-12)

    def test_unmapped_group_key_receives_unit_weight(self):
        groups = np.array(["a", "unmapped"])
        kernel = CyclicKernel(
            cell_periods=self.cell_periods(),
            obs_groups=groups,
            dampening=0.5,
        )

        weights = kernel.weights(0.0, np.array([12.0, 12.0]))

        np.testing.assert_allclose(weights[0], 0.0, atol=1e-12)
        assert weights[1] == 1.0

    def test_group_with_no_detected_periods_receives_unit_weight(self):
        groups = np.array(["a", "empty"])
        kernel = CyclicKernel(
            cell_periods=self.cell_periods(),
            obs_groups=groups,
            dampening=0.5,
        )

        weights = kernel.weights(0.0, np.array([12.0, 12.0]))

        assert weights[1] == 1.0

    def test_grouped_weights_are_sliced_consistently_by_obs_idx(self):
        groups = np.array(["a", "b", "unmapped", "empty"])
        kernel = CyclicKernel(
            cell_periods=self.cell_periods(),
            obs_groups=groups,
            dampening=0.5,
        )
        observations = np.array([6.0, 6.0, 6.0, 6.0])
        subset = np.array([1, 2])

        full = kernel.weights(0.0, observations)
        sliced = kernel.weights(0.0, observations, obs_idx=subset)

        np.testing.assert_allclose(sliced, full[subset], rtol=1e-12)

    def test_grouped_kernel_honours_per_observation_dampening(self):
        groups = np.array(["a", "a"])
        kernel = CyclicKernel(
            cell_periods=self.cell_periods(),
            obs_groups=groups,
            composition="additive",
            adaptive_dampening=np.array([0.5, 2.0]),
        )

        weights = kernel.weights(0.0, np.zeros(2))

        np.testing.assert_allclose(weights, [3.0, 1.5], rtol=1e-12)

    def test_group_period_weights_are_renormalized_per_group(self):
        cells = {
            "a": pd.DataFrame({
                "period_hours": [24.0, 12.0],
                "power_fraction": [3.0, 1.0],
            })
        }
        kernel = CyclicKernel(cell_periods=cells, obs_groups=np.array(["a"]))

        _, weights = kernel._period_groups[0]

        np.testing.assert_allclose(weights, [0.75, 0.25], rtol=1e-12)


class TestDecayKernel:
    def test_zero_lag_weight_is_one(self):
        kernel = DecayKernel(halflife_hours=24.0)

        np.testing.assert_allclose(kernel.weights(0.0, np.array([0.0])), [1.0])

    def test_weight_halves_at_each_halflife(self):
        kernel = DecayKernel(halflife_hours=24.0)

        weights = kernel.weights(0.0, np.array([0.0, 24.0, 48.0, 72.0]))

        np.testing.assert_allclose(weights, [1.0, 0.5, 0.25, 0.125], rtol=1e-12)

    def test_tau_is_halflife_over_natural_log_two(self):
        kernel = DecayKernel(halflife_hours=168.0)

        np.testing.assert_allclose(kernel._tau, 168.0 / np.log(2), rtol=1e-12)

    def test_weight_is_symmetric_for_past_and_future_lags(self):
        kernel = DecayKernel(halflife_hours=10.0)

        np.testing.assert_allclose(
            kernel.weights(100.0, np.array([90.0])),
            kernel.weights(100.0, np.array([110.0])),
            rtol=1e-12,
        )

    def test_weights_decrease_strictly_with_lag(self):
        kernel = DecayKernel(halflife_hours=12.0)

        weights = kernel.weights(0.0, np.arange(0.0, 100.0, 5.0))

        assert np.all(np.diff(weights) < 0)
        assert np.all((weights > 0) & (weights <= 1.0))

    def test_timestamp_inputs_decay_on_the_same_hour_scale(self):
        kernel = DecayKernel(halflife_hours=24.0)
        observations = pd.to_datetime(["2024-01-02", "2024-01-01"])

        weights = kernel.weights(pd.Timestamp("2024-01-02"), observations)

        np.testing.assert_allclose(weights, [1.0, 0.5], rtol=1e-12)

    def test_obs_idx_selects_the_same_weights_as_full_evaluation(self):
        kernel = DecayKernel(halflife_hours=24.0)
        observations = np.array([0.0, 24.0, 48.0])

        sliced = kernel.weights(0.0, observations, obs_idx=np.array([1, 2]))

        np.testing.assert_allclose(sliced, [0.5, 0.25], rtol=1e-12)


class TestCompositeCyclicDecayKernel:
    def test_weight_is_the_product_of_its_two_factors(self):
        cyclic = CyclicKernel(
            periods=single_period_frame(24.0),
            dampening=0.5,
            composition="multiplicative",
        )
        decay = DecayKernel(halflife_hours=24.0)
        composite = CompositeCyclicDecayKernel(cyclic, decay)
        observations = np.array([0.0, 6.0, 12.0, 24.0, 48.0])

        weights = composite.weights(0.0, observations)

        expected = cyclic.weights(0.0, observations) * decay.weights(0.0, observations)
        np.testing.assert_allclose(weights, expected, rtol=1e-12)
        np.testing.assert_allclose(weights[0], 3.0, rtol=1e-12)
        np.testing.assert_allclose(weights[3], 1.5, rtol=1e-12)

    def test_cyclic_zero_forces_the_composite_to_zero(self):
        cyclic = CyclicKernel(
            periods=single_period_frame(24.0),
            dampening=0.5,
            composition="multiplicative",
        )
        composite = CompositeCyclicDecayKernel(
            cyclic, DecayKernel(halflife_hours=1000.0)
        )

        np.testing.assert_allclose(
            composite.weights(0.0, np.array([12.0])), [0.0], atol=1e-12
        )

    def test_obs_idx_propagates_to_both_factors(self):
        cyclic = CyclicKernel(periods=single_period_frame(24.0), dampening=0.5)
        composite = CompositeCyclicDecayKernel(cyclic, DecayKernel(halflife_hours=24.0))
        observations = np.array([0.0, 24.0, 48.0])
        subset = np.array([1, 2])

        full = composite.weights(0.0, observations)
        sliced = composite.weights(0.0, observations, obs_idx=subset)

        np.testing.assert_allclose(sliced, full[subset], rtol=1e-12)


class TestCyclicGaussianKernelWrapping:
    def test_obs_idx_selects_the_same_weights_as_full_evaluation(self):
        kernel = CyclicGaussianKernel(bandwidth=2.0, period=24.0)
        observations = np.array([0.0, 23.0, 12.0])
        subset = np.array([1, 2])

        full = kernel.weights(0.0, observations)
        sliced = kernel.weights(0.0, observations, obs_idx=subset)

        np.testing.assert_allclose(sliced, full[subset], rtol=1e-12)

    def test_wrapped_distance_is_the_shorter_way_round_the_circle(self):
        kernel = CyclicGaussianKernel(bandwidth=2.0, period=24.0)

        weights = kernel.weights(0.0, np.array([23.0, 1.0]))

        np.testing.assert_allclose(weights[0], weights[1], rtol=1e-12)
        np.testing.assert_allclose(
            weights[0], np.exp(-0.5 * (1.0 / 2.0) ** 2), rtol=1e-12
        )

    def test_half_period_offset_is_the_maximum_wrapped_distance(self):
        kernel = CyclicGaussianKernel(bandwidth=3.0, period=24.0)
        offsets = np.array([0.0, 4.0, 8.0, 12.0])

        weights = kernel.weights(0.0, offsets)

        assert np.all(np.diff(weights) < 0)
        np.testing.assert_allclose(
            weights[-1], np.exp(-0.5 * (12.0 / 3.0) ** 2), rtol=1e-12
        )


class TestHourConversionHelpers:
    def test_numeric_input_passes_through_unchanged(self):
        assert _to_hours(5.5) == 5.5
        assert _to_hours(3) == 3.0
        assert _to_hours(np.float64(2.25)) == 2.25

    def test_timestamp_is_measured_in_hours_from_the_epoch(self):
        assert _to_hours(pd.Timestamp("2000-01-02")) == 24.0
        assert _to_hours("2000-01-01 06:00") == 6.0

    def test_float_array_is_returned_without_copying(self):
        values = np.array([1.0, 2.0])

        assert _to_hours_vec(values) is values

    def test_datetime_sequence_is_converted_to_hours_from_the_epoch(self):
        hours = _to_hours_vec([
            "2000-01-01 00:00",
            "2000-01-02 00:00",
            "2000-01-01 12:00",
        ])

        np.testing.assert_allclose(hours, [0.0, 24.0, 12.0], rtol=1e-12)

    def test_integer_array_is_converted_through_the_datetime_path(self):
        """Integer dtype is not kind 'f', so it goes through pd.to_datetime."""
        hours = _to_hours_vec(np.array([0, 3600 * 10**9], dtype="int64"))

        np.testing.assert_allclose(hours, [-262968.0, -262967.0], rtol=1e-9)
