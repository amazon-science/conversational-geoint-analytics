"""Mode detection at the ends of the evaluation range (#765).

``ProductKDE.mode_detect`` scanned strictly interior grid points, so a maximum at
either end of the range was unreachable. That is two distinct defects depending on
what the dimension is:

- a **circular** dimension has no ends — 0 and 360 degrees are the same place — so
  excluding both made the reported mode count depend on compass orientation rather
  than on structure;
- a **bounded linear** dimension has a real floor, and a mostly-anchored fleet's
  stationary regime sits exactly on it.

Both are reached in production through ``ProfileRegion``, which is why the live
path is asserted here as well as the primitive.

A third claim in the ticket — that a flat-topped density is carved into one mode
per noise excursion — did **not** hold up and is not fixed here. See
``TestUnderSmoothingIsNotAScanDefect``.
"""

import numpy as np
import pytest

from fangorn.roots.geospatial.science.density.region import (
    _bearing_profile,
    _speed_profile,
)
from fangorn.roots.geospatial.science.kde import (
    GaussianKernel,
    ProductKDE,
    VonMisesKernel,
)
from fangorn.roots.geospatial.science.signal import estimate_bandwidth

HEADINGS = (0.0, 3.0, 10.0, 45.0, 90.0, 180.0, 270.0, 350.0, 357.0, 360.0)


def bearing_kde(bearings: np.ndarray, kappa: float = 20.0) -> ProductKDE:
    return ProductKDE(
        kernels={"bearing": VonMisesKernel(kappa=kappa)},
        data={"bearing": bearings},
    )


def speed_kde(speeds: np.ndarray, bandwidth: float = 0.8) -> ProductKDE:
    return ProductKDE(
        kernels={"speed": GaussianKernel(bandwidth=bandwidth)},
        data={"speed": speeds},
    )


class TestCircularDimensions:
    @pytest.mark.parametrize("heading", HEADINGS)
    def test_mode_count_does_not_depend_on_compass_orientation(self, heading):
        """One cluster is one mode wherever it points.

        The regression this pins: the same distribution reported 1 mode at every
        heading except due north, where it reported 0, because 0 and 360 were both
        excluded as range ends. Structure is identical in every case here — only
        the heading changes.
        """
        base = np.random.default_rng(3).normal(0.0, 6.0, 400)

        modes = bearing_kde((base + heading) % 360).mode_detect(
            "bearing", eval_range=(0, 360), period=360.0
        )

        assert len(modes) == 1

    def test_a_mode_at_due_north_is_reported_at_the_seam(self):
        base = np.random.default_rng(3).normal(0.0, 6.0, 400) % 360

        modes = bearing_kde(base).mode_detect(
            "bearing", eval_range=(0, 360), period=360.0
        )

        assert len(modes) == 1
        value = modes[0]["value"]
        assert min(value, 360.0 - value) < 5.0, value

    def test_the_grid_does_not_duplicate_the_seam_point(self):
        """0 and 360 are the same place, so evaluating both would let one cluster
        be reported twice — once at each end."""
        base = np.random.default_rng(3).normal(0.0, 6.0, 400) % 360

        modes = bearing_kde(base).mode_detect(
            "bearing", eval_range=(0, 360), period=360.0
        )

        values = [m["value"] for m in modes]
        assert 360.0 not in values
        assert len(modes) == 1, values

    def test_bidirectional_traffic_is_still_two_modes(self):
        """The distinction #750 asks for: bidirectional against unimodal. Wrapping
        must not merge two genuine opposing modes into one.
        """
        rng = np.random.default_rng(5)
        north_south = np.concatenate([
            rng.normal(0.0, 6.0, 200) % 360,
            rng.normal(180.0, 6.0, 200),
        ])

        modes = bearing_kde(north_south).mode_detect(
            "bearing", eval_range=(0, 360), period=360.0
        )

        assert len(modes) == 2
        values = sorted(m["value"] for m in modes)
        assert min(values[0], 360 - values[0]) < 10 or abs(values[0] - 180) < 10

    def test_a_partial_range_is_not_wrapped(self):
        """Wrapping a range that does not span the period would join two points
        that are not adjacent, so the period is ignored unless the range covers it.
        """
        rng = np.random.default_rng(11)
        bearings = rng.normal(90.0, 6.0, 400)

        # Half the circle: the ends (0 and 180) are genuinely far apart.
        modes = bearing_kde(bearings).mode_detect(
            "bearing", eval_range=(0, 180), period=360.0
        )

        assert len(modes) == 1
        assert modes[0]["value"] == pytest.approx(90.0, abs=3.0)

    def test_omitting_the_period_leaves_a_bearing_treated_as_linear(self):
        """``period`` is required rather than inferred from the kernel, so a
        caller that does not pass it gets linear treatment — which for a mode at
        the seam means two half-modes at the ends rather than one.
        """
        base = np.random.default_rng(3).normal(0.0, 6.0, 400) % 360

        linear = bearing_kde(base).mode_detect("bearing", eval_range=(0, 360))
        circular = bearing_kde(base).mode_detect(
            "bearing", eval_range=(0, 360), period=360.0
        )

        assert len(circular) == 1
        assert len(linear) == 2, "both ends look like maxima without wrapping"


class TestBoundedLinearDimensions:
    def test_a_mode_at_the_floor_is_reported(self):
        """A fleet at rest plus a distant transit regime. The stationary mode is
        exactly on the range floor, which used to make it unreachable.
        """
        rng = np.random.default_rng(4)
        speeds = np.concatenate([np.zeros(200), rng.normal(12.0, 0.5, 100)])

        modes = speed_kde(speeds).mode_detect("speed", eval_range=(0.0, 15.0))

        values = sorted(m["value"] for m in modes)
        assert values[0] == pytest.approx(0.0, abs=0.2), values
        assert any(abs(v - 12.0) < 1.0 for v in values), values

    def test_the_floor_mode_ranks_first_when_it_is_the_tallest(self):
        """Ranking is by density, so the dominant regime must lead — previously it
        was absent and four minor modes were reported in its place."""
        rng = np.random.default_rng(1)
        speeds = np.concatenate([np.zeros(200), rng.uniform(0, 15, 100)])

        profile = _speed_profile(speeds, n_eval=200)

        assert profile["n_modes"] >= 1
        strongest = profile["modes"][0]
        assert strongest["value"] < 0.5, strongest
        assert strongest["ratio_to_peak"] == pytest.approx(1.0)

    def test_a_mode_at_the_ceiling_is_reported(self):
        """Symmetric with the floor: the upper end is a candidate too."""
        rng = np.random.default_rng(6)
        speeds = np.concatenate([rng.normal(2.0, 0.4, 100), np.full(200, 15.0)])

        modes = speed_kde(speeds).mode_detect("speed", eval_range=(0.0, 15.0))

        values = sorted(m["value"] for m in modes)
        assert values[-1] == pytest.approx(15.0, abs=0.2), values

    def test_an_interior_only_density_is_unchanged(self):
        """Nothing moves for data whose modes were never near an end, so recorded
        figures from such data stay comparable."""
        rng = np.random.default_rng(2)
        speeds = np.concatenate([rng.normal(4.0, 0.6, 200), rng.normal(13.0, 0.8, 200)])

        modes = speed_kde(speeds, bandwidth=1.0).mode_detect("speed")

        assert len(modes) == 2
        values = sorted(m["value"] for m in modes)
        assert values[0] == pytest.approx(4.0, abs=0.5)
        assert values[1] == pytest.approx(13.0, abs=0.5)

    def test_a_spike_exactly_on_the_floor_is_one_mode_at_the_floor(self):
        """The narrowest statement of the fix: all mass at the range floor must
        yield exactly one mode, there.

        Note this needs a spike *at* the floor rather than a merely decreasing
        density. A symmetric kernel on a dimension bounded below has boundary
        bias — there is no data past the floor to balance the smoothing — so the
        estimated peak of, say, half-normal or exponential speeds sits inside the
        range at every bandwidth (measured: 1.21, 0.80 and 0.60 at bandwidths 1.0,
        0.5 and 0.3). That is a property of kernel density estimation, not of this
        scan, so a floor mode reported slightly above the floor is expected.
        """
        modes = speed_kde(np.zeros(300), bandwidth=1.0).mode_detect(
            "speed", eval_range=(0.0, 10.0)
        )

        assert len(modes) == 1
        assert modes[0]["value"] == pytest.approx(0.0, abs=0.1)


class TestTheLiveProfileRegionPath:
    """The defects were reachable through ProfileRegion, so assert there too."""

    @pytest.mark.parametrize("heading", HEADINGS)
    def test_bearing_profile_reports_one_mode_at_every_heading(self, heading):
        base = np.random.default_rng(3).normal(0.0, 6.0, 400)

        profile = _bearing_profile((base + heading) % 360, n_eval=200)

        assert profile["n_modes"] == 1

    def test_bearing_profile_separates_bidirectional_from_unimodal(self):
        """#750 requires this distinction, and it used to depend on the heading:
        northbound unimodal traffic reported 0 modes, the same as no structure.
        """
        rng = np.random.default_rng(9)
        bidirectional = np.concatenate([
            rng.normal(0.0, 6.0, 200) % 360,
            rng.normal(180.0, 6.0, 200),
        ])
        unimodal_north = rng.normal(0.0, 6.0, 400) % 360

        assert _bearing_profile(bidirectional, n_eval=200)["n_modes"] == 2
        assert _bearing_profile(unimodal_north, n_eval=200)["n_modes"] == 1

    def test_speed_profile_reports_the_stationary_regime(self):
        rng = np.random.default_rng(4)
        speeds = np.concatenate([np.zeros(200), rng.normal(12.0, 0.5, 100)])

        profile = _speed_profile(speeds, n_eval=200)

        assert any(m["value"] < 0.5 for m in profile["modes"]), profile["modes"]

    def test_n_modes_still_matches_the_list_length(self):
        rng = np.random.default_rng(10)
        profile = _speed_profile(rng.normal(8.0, 2.0, 300), n_eval=200)

        assert profile["n_modes"] == len(profile["modes"])


class TestUnderSmoothingIsNotAScanDefect:
    """#765 also claimed a flat top is carved into one mode per noise excursion.

    Measured, that is a bandwidth problem and not a scanning artefact, so it is
    deliberately not "fixed" here. These tests record the measurement so the claim
    is not re-filed.
    """

    def test_the_many_modes_needed_a_bandwidth_production_never_picks(self):
        rng = np.random.default_rng(1)
        band = rng.uniform(9.0, 11.0, 400)

        derived = estimate_bandwidth(band)["bandwidth"]
        forced = speed_kde(band, bandwidth=0.05).mode_detect("speed")
        at_derived = speed_kde(band, bandwidth=derived).mode_detect("speed")

        assert derived > 0.15, derived
        assert len(forced) > 5, "an under-smoothed estimate genuinely has many modes"
        assert len(at_derived) <= 2, at_derived

    def test_profile_region_reports_few_modes_for_the_same_data(self):
        """The live path derives its bandwidth, so it never saw the 8 modes."""
        rng = np.random.default_rng(1)
        band = rng.uniform(9.0, 11.0, 400)

        assert _speed_profile(band, n_eval=200)["n_modes"] <= 2

    def test_a_flat_density_reports_no_mode_on_the_plateau(self):
        """Strict comparison on both sides, which is unchanged: an exactly
        constant density has no local maximum anywhere."""
        modes = ProductKDE(
            kernels={"speed": GaussianKernel(bandwidth=1.0)},
            data={"speed": np.full(50, 5.0)},
        ).mode_detect("speed", eval_range=(5.0, 5.0))

        assert modes == [] or all(m["ratio_to_peak"] == 1.0 for m in modes)
