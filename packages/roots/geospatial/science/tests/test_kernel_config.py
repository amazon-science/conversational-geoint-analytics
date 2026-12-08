"""Tests for KernelConfig — conditioning kernels as model state.

The published spatial-only ablation previously required a copy of the whole inference loop
with the product kernel bypassed, so any difference it measured was partly the
reimplementation. These tests pin the alternative: the ablation is a configuration carried by
the fitted table, and the model and the ablation differ in nothing else.
"""

from __future__ import annotations

import numpy as np
import pytest

from fangorn.roots.geospatial.science.prediction import KernelConfig, TransitionTable


@pytest.fixture
def transitions() -> dict[str, np.ndarray]:
    """Two populations at the same place heading opposite ways.

    Northbound transitions continue north; southbound continue south. Bearing conditioning
    is what tells them apart, so disabling it is observable.
    """
    n = 60
    lat = np.full(n, 56.0)
    lon = np.full(n, 11.0)
    north = np.arange(n) < n // 2
    return {
        "curr_lat": lat,
        "curr_lon": lon,
        "curr_sog": np.where(north, 10.0, 3.0),
        "curr_cog": np.where(north, 0.0, 180.0),
        "curr_hour": np.where(north, 6.0, 18.0),
        "curr_dow": np.where(north, 1.0, 5.0),
        "next_lat": np.where(north, 56.2, 55.8),
        "next_lon": lon,
    }


@pytest.fixture
def table(transitions) -> TransitionTable:
    return TransitionTable.build(transitions, bandwidth_km=25.0)


class TestDefaults:
    def test_table_carries_the_published_configuration(self, table):
        assert table.kernels == KernelConfig(
            bearing_kappa=16.0, speed_sigma=1.0, hour_sigma=6.0, dow_sigma=2.0
        )

    def test_all_terms_active_by_default(self, table):
        assert table.kernels.active_terms == ("bearing", "speed", "hour", "dow")

    def test_build_accepts_an_explicit_configuration(self, transitions):
        built = TransitionTable.build(
            transitions, kernels=KernelConfig(bearing_kappa=4.0, speed_sigma=None)
        )
        assert built.kernels.bearing_kappa == 4.0
        assert built.kernels.speed_sigma is None


class TestSpatialOnly:
    def test_disables_every_conditioning_term(self):
        assert KernelConfig.spatial_only().active_terms == ()

    def test_weights_reduce_to_the_spatial_kernel(self, table):
        """With no conditioning, both populations are weighted purely by proximity."""
        ablation = table.with_kernels(KernelConfig.spatial_only())
        weights, obs_idx = ablation.lookup(56.0, 11.0, 10.0, 0.0, hour=6.0, dow=1.0)
        # All neighbours sit at the same point, so proximity cannot separate them.
        assert np.allclose(weights, weights[0])

    def test_bearing_conditioning_separates_the_populations(self, table):
        """The control for the test above: with bearing on, the wrong-way group is suppressed."""
        weights, obs_idx = table.lookup(56.0, 11.0, 10.0, 0.0, hour=6.0, dow=1.0)
        northbound = table.curr_cog[obs_idx] == 0.0
        assert weights[northbound].sum() > 100 * weights[~northbound].sum()

    def test_ablation_predicts_routes_the_model_rules_out(self, table):
        """The behavioural consequence: without bearing, the wrong-way route reappears.

        Asserted over the branch set rather than the top branch, which can coincide by
        chance when the populations are balanced.
        """
        from fangorn.roots.geospatial.science.prediction import predict_diverse

        def endpoints(t):
            branches = predict_diverse(
                t,
                56.0,
                11.0,
                10.0,
                0.0,
                n_steps=1,
                n_branches=12,
                # Diversity off: the repulsion penalty can zero the weights and fall back
                # to a uniform draw, which would admit the wrong-way route regardless of
                # the kernel configuration and mask the effect under test.
                hour=6.0,
                dow=1.0,
                seed=1,
                diversity_km=0.0,
            )
            return {round(b.positions[1][0], 3) for b in branches}

        full = endpoints(table)
        ablated = endpoints(table.with_kernels(KernelConfig.spatial_only()))
        # The query heads north at 10 kt in the morning; southbound transitions are a
        # different population on every conditioning dimension.
        assert all(lat > 56.0 for lat in full)
        assert any(lat < 56.0 for lat in ablated)


class TestSelectiveDisabling:
    def test_disabling_bearing_admits_the_wrong_way_population(self, table):
        no_bearing = table.with_kernels(KernelConfig(bearing_kappa=None))
        weights, obs_idx = no_bearing.lookup(56.0, 11.0, 10.0, 0.0, hour=6.0, dow=1.0)
        southbound = table.curr_cog[obs_idx] == 180.0
        assert weights[southbound].sum() > 0

    def test_disabling_speed_admits_the_other_speed_population(self, table):
        no_speed = table.with_kernels(
            KernelConfig(speed_sigma=None, bearing_kappa=None)
        )
        weights, obs_idx = no_speed.lookup(56.0, 11.0, 10.0, 0.0)
        slow = table.curr_sog[obs_idx] == 3.0
        assert weights[slow].sum() > 0

    def test_disabling_hour_ignores_a_supplied_hour(self, table):
        """A disabled term must not be applied even when the query provides the value."""
        no_hour = table.with_kernels(KernelConfig(hour_sigma=None))
        with_hour = no_hour.lookup(56.0, 11.0, 10.0, 0.0, hour=6.0, dow=1.0)[0]
        without = no_hour.lookup(56.0, 11.0, 10.0, 0.0, dow=1.0)[0]
        assert np.allclose(with_hour, without)

    def test_active_terms_reports_what_is_enabled(self):
        cfg = KernelConfig(speed_sigma=None, dow_sigma=None)
        assert cfg.active_terms == ("bearing", "hour")


class TestWithKernels:
    def test_shares_the_fitted_index(self, table):
        """An ablation must not pay to refit, and must index identical transitions."""
        ablation = table.with_kernels(KernelConfig.spatial_only())
        assert ablation.spatial_index is table.spatial_index
        assert ablation.curr_lat is table.curr_lat

    def test_leaves_the_original_untouched(self, table):
        table.with_kernels(KernelConfig.spatial_only())
        assert table.kernels.active_terms == ("bearing", "speed", "hour", "dow")

    def test_preserves_the_step_geometry(self, table):
        ablation = table.with_kernels(KernelConfig.spatial_only())
        assert ablation.step_offset == table.step_offset
        assert ablation.step_duration_hours == table.step_duration_hours

    def test_batch_lookup_honours_the_configuration(self, table):
        """Both lookup paths read the same state, or batched runs would ablate differently."""
        ablation = table.with_kernels(KernelConfig.spatial_only())
        serial = ablation.lookup(56.0, 11.0, 10.0, 0.0, hour=6.0, dow=1.0)[0]
        batched = ablation.batch_lookup(
            np.array([56.0]),
            np.array([11.0]),
            np.array([10.0]),
            np.array([0.0]),
            hours=np.array([6.0]),
            dows=np.array([1.0]),
        )[0][0]
        assert np.allclose(serial, batched)


class TestCacheKeying:
    """The cache must not serve one kernel configuration's table under another's key.

    The key previously covered only dataset, step offset and bandwidth. Those three no
    longer determine what a lookup returns, because the conditioning kernels are part of the
    fitted model — so a differently-conditioned table was cache-key-identical.
    """

    def test_configurations_get_distinct_keys(self):
        from fangorn.roots.geospatial.science.prediction import TransitionTableCache

        default = TransitionTableCache.cache_key("s3://bucket/data", 6, 5.0)
        ablated = TransitionTableCache.cache_key(
            "s3://bucket/data", 6, 5.0, KernelConfig.spatial_only()
        )
        assert default != ablated

    def test_omitting_the_config_matches_the_default(self):
        from fangorn.roots.geospatial.science.prediction import TransitionTableCache

        assert TransitionTableCache.cache_key(
            "s3://bucket/data", 6, 5.0
        ) == TransitionTableCache.cache_key("s3://bucket/data", 6, 5.0, KernelConfig())

    def test_a_single_changed_bandwidth_changes_the_key(self):
        from fangorn.roots.geospatial.science.prediction import TransitionTableCache

        a = TransitionTableCache.cache_key("s3://b/d", 6, 5.0, KernelConfig())
        b = TransitionTableCache.cache_key(
            "s3://b/d", 6, 5.0, KernelConfig(speed_sigma=2.0)
        )
        assert a != b

    def test_the_same_configuration_is_stable(self):
        from fangorn.roots.geospatial.science.prediction import TransitionTableCache

        cfg = KernelConfig(bearing_kappa=8.0)
        assert TransitionTableCache.cache_key(
            "s3://b/d", 6, 5.0, cfg
        ) == TransitionTableCache.cache_key("s3://b/d", 6, 5.0, cfg)
