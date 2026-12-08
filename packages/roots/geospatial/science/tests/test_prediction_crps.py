"""Tests for the energy-score form of CRPS.

The score is a proper scoring rule, so the tests that matter are the propriety ones:
it is minimised by the truth-centred ensemble, it rewards spread that matches the
error, and it is not gamed by duplicating a sample.
"""

from __future__ import annotations

import numpy as np
import pytest

from fangorn.roots.geospatial.science.prediction import crps_energy
from fangorn.roots.geospatial.science.spatial.geo import haversine

TRUTH = (56.0, 11.0)


def ring(n: int, radius_deg: float, centre: tuple[float, float] = TRUTH) -> tuple:
    """n samples evenly spaced on a circle, so the mean is the centre exactly."""
    a = np.linspace(0, 2 * np.pi, n, endpoint=False)
    return centre[0] + radius_deg * np.sin(a), centre[1] + radius_deg * np.cos(a)


class TestDegenerateCases:
    def test_empty_ensemble_is_nan(self):
        assert np.isnan(crps_energy(np.array([]), np.array([]), *TRUTH))

    def test_single_sample_is_the_distance_to_truth(self):
        # With one sample there is no spread term, so the score is just the error.
        d = haversine(56.1, 11.0, *TRUTH)
        assert crps_energy(np.array([56.1]), np.array([11.0]), *TRUTH) == pytest.approx(
            d
        )

    def test_all_samples_on_truth_is_zero(self):
        lats, lons = np.full(8, 56.0), np.full(8, 11.0)
        assert crps_energy(lats, lons, *TRUTH) == pytest.approx(0.0)

    def test_identical_samples_off_truth_is_the_offset(self):
        # No spread, so the score is the common distance regardless of ensemble size.
        d = haversine(56.2, 11.0, *TRUTH)
        for n in (2, 5, 16):
            lats, lons = np.full(n, 56.2), np.full(n, 11.0)
            assert crps_energy(lats, lons, *TRUTH) == pytest.approx(d)


class TestPropriety:
    def test_concentrated_beats_spread_when_both_centred(self):
        tight = crps_energy(*ring(16, 0.01), *TRUTH)
        loose = crps_energy(*ring(16, 0.20), *TRUTH)
        assert tight < loose

    def test_centred_beats_displaced_at_equal_spread(self):
        centred = crps_energy(*ring(16, 0.05), *TRUTH)
        displaced = crps_energy(*ring(16, 0.05, (56.3, 11.3)), *TRUTH)
        assert centred < displaced

    def test_spread_is_rewarded_when_the_truth_is_offset(self):
        # A point mass at the wrong place scores worse than an ensemble that admits
        # uncertainty covering the truth. This is the behaviour that makes the score
        # proper rather than a pure accuracy measure.
        lats, lons = np.full(16, 56.0), np.full(16, 11.0)
        point_mass = crps_energy(lats, lons, 56.15, 11.0)
        hedged = crps_energy(*ring(16, 0.15), 56.15, 11.0)
        assert hedged < point_mass

    def test_duplicating_samples_does_not_improve_the_score(self):
        # Padding an ensemble with copies cannot buy a better score. The unbiased pair
        # estimator counts the zero-distance duplicate pairs, so the spread term falls
        # and the score gets slightly worse -- repeated draws read as concentration.
        lats, lons = ring(8, 0.05)
        once = crps_energy(lats, lons, *TRUTH)
        twice = crps_energy(np.tile(lats, 2), np.tile(lons, 2), *TRUTH)
        assert twice > once


class TestUnbiasedPairEstimator:
    def test_two_samples_use_the_ordered_pair_mean(self):
        lats, lons = np.array([56.0, 56.1]), np.array([11.0, 11.0])
        d_pair = haversine(56.0, 11.0, 56.1, 11.0)
        expected = 0.5 * (0.0 + d_pair) - 0.5 * d_pair
        assert crps_energy(lats, lons, *TRUTH) == pytest.approx(expected)

    def test_estimator_is_unbiased_in_ensemble_size(self):
        # Unbiasedness is a statement about the expected score, so a single draw will not
        # show it -- at n=4 the sampling noise swamps the bias. Average over replicates
        # at each n and the means line up; the biased n^2 form would instead rise with n
        # as its spread term shrank towards the unbiased one.
        rng = np.random.default_rng(7)
        means = []
        for n in (4, 16, 64):
            scores = [
                crps_energy(
                    TRUTH[0] + rng.normal(0, 0.1, n),
                    TRUTH[1] + rng.normal(0, 0.1, n),
                    *TRUTH,
                )
                for _ in range(400)
            ]
            means.append(float(np.mean(scores)))
        assert max(means) - min(means) < 0.05 * max(means), means

    def test_biased_estimator_would_drift_but_the_unbiased_one_does_not(self):
        # Pin the difference the fair correction makes: at n=2 the plug-in form divides
        # the spread term by n^2=4 instead of n(n-1)=2, so it subtracts half as much.
        lats, lons = np.array([56.0, 56.1]), np.array([11.0, 11.0])
        d = haversine(56.0, 11.0, 56.1, 11.0)
        fair = crps_energy(lats, lons, *TRUTH)
        plug_in = crps_energy(lats, lons, *TRUTH, weights=np.full(2, 0.5))
        assert plug_in - fair == pytest.approx(0.25 * d)


class TestWeighted:
    def test_uniform_weights_match_the_plug_in_form(self):
        lats, lons = ring(8, 0.05)
        w = np.full(8, 1 / 8)
        n = 8
        unweighted = crps_energy(lats, lons, *TRUTH)
        weighted = crps_energy(lats, lons, *TRUTH, weights=w)
        # The weighted path is the plug-in double sum, which divides the spread term by
        # n^2 rather than n(n-1), so it subtracts less and reads slightly higher.
        assert weighted > unweighted
        pair = haversine(lats[:, None], lons[:, None], lats[None, :], lons[None, :])
        e_xx_plug = pair.sum() / n**2
        e_xy = np.mean(haversine(lats, lons, *TRUTH))
        assert weighted == pytest.approx(e_xy - 0.5 * e_xx_plug)

    def test_weights_are_normalised(self):
        lats, lons = ring(6, 0.05)
        a = crps_energy(lats, lons, *TRUTH, weights=np.full(6, 1.0))
        b = crps_energy(lats, lons, *TRUTH, weights=np.full(6, 7.3))
        assert a == pytest.approx(b)

    def test_weight_concentrated_on_one_sample_recovers_its_distance(self):
        lats, lons = np.array([56.0, 56.5]), np.array([11.0, 11.0])
        w = np.array([1.0, 1e-12])
        assert crps_energy(lats, lons, *TRUTH, weights=w) == pytest.approx(
            0.0, abs=1e-4
        )

    def test_shifting_weight_towards_the_truth_improves_the_score(self):
        lats, lons = np.array([56.01, 56.40]), np.array([11.0, 11.0])
        near = crps_energy(lats, lons, *TRUTH, weights=np.array([0.9, 0.1]))
        far = crps_energy(lats, lons, *TRUTH, weights=np.array([0.1, 0.9]))
        assert near < far

    def test_length_mismatch_raises(self):
        lats, lons = ring(4, 0.05)
        with pytest.raises(ValueError, match="length 3 but there are 4"):
            crps_energy(lats, lons, *TRUTH, weights=np.ones(3))

    def test_negative_weights_raise(self):
        lats, lons = ring(3, 0.05)
        with pytest.raises(ValueError, match="non-negative"):
            crps_energy(lats, lons, *TRUTH, weights=np.array([1.0, -1.0, 1.0]))

    def test_zero_sum_weights_raise(self):
        lats, lons = ring(3, 0.05)
        with pytest.raises(ValueError, match="sum to zero"):
            crps_energy(lats, lons, *TRUTH, weights=np.zeros(3))


class TestVectorization:
    def test_matches_an_explicit_double_loop(self):
        rng = np.random.default_rng(0)
        lats = 56.0 + rng.normal(0, 0.1, 12)
        lons = 11.0 + rng.normal(0, 0.1, 12)
        n = 12
        e_xy = np.mean([haversine(la, lo, *TRUTH) for la, lo in zip(lats, lons)])
        acc = sum(
            haversine(lats[i], lons[i], lats[j], lons[j])
            for i in range(n)
            for j in range(i + 1, n)
        )
        expected = e_xy - 0.5 * (2 * acc / (n * (n - 1)))
        assert crps_energy(lats, lons, *TRUTH) == pytest.approx(expected)

    def test_accepts_lists(self):
        assert crps_energy([56.0, 56.1], [11.0, 11.0], *TRUTH) == pytest.approx(
            crps_energy(np.array([56.0, 56.1]), np.array([11.0, 11.0]), *TRUTH)
        )
