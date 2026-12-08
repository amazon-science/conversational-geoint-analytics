"""Tests for great-circle interpolation.

The function exists because interpolating latitude and longitude linearly is not
interpolating along the earth's surface, and every ADE figure depends on the difference:
our predictor emits one position per hour, and scoring it against a baseline that emits
one every ten minutes requires filling in the intermediate positions. A linear fill would
put them slightly off the route and charge the difference to the predictor.

So these tests pin three things: the endpoints are untouched (which is what leaves FDE
unchanged by densification), the parameter is arc length rather than degrees, and the path
bulges poleward of the linear one by the amount actually measured on this data.
"""

from __future__ import annotations

import pytest

from fangorn.roots.geospatial.science.spatial.geo import (
    haversine,
    interpolate_great_circle,
)

DMA_LAT = 56.0
"""Latitude of the Danish straits, where the divergence from linear matters in practice."""


def linear_midpoint(
    a: tuple[float, float], b: tuple[float, float]
) -> tuple[float, float]:
    """What interpolating the coordinates instead of the arc would give."""
    return ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)


class TestEndpoints:
    """Densification must leave the predictor's own waypoints alone."""

    def test_fraction_zero_returns_the_start_exactly(self):
        assert interpolate_great_circle(56.0, 11.0, 57.0, 12.0, 0.0) == (56.0, 11.0)

    def test_fraction_one_returns_the_end_exactly(self):
        assert interpolate_great_circle(56.0, 11.0, 57.0, 12.0, 1.0) == (57.0, 12.0)

    def test_endpoints_are_exact_not_merely_close(self):
        """Exact equality, because FDE is read at a waypoint: a rounded endpoint would
        change the reported error even though nothing about the prediction changed."""
        a, b = (55.123456789, 10.987654321), (57.987654321, 12.123456789)
        assert interpolate_great_circle(*a, *b, 0.0) == pytest.approx(a, abs=0.0)
        assert interpolate_great_circle(*a, *b, 1.0) == pytest.approx(b, abs=0.0)

    def test_identical_points_return_that_point(self):
        """Zero separation would divide by sin(0); a stationary vessel must not crash it."""
        assert interpolate_great_circle(56.0, 11.0, 56.0, 11.0, 0.5) == (56.0, 11.0)


class TestArcLengthParameterisation:
    """`fraction` must mean a share of the arc, not a share of the coordinate difference."""

    @pytest.mark.parametrize("fraction", [0.1, 0.25, 0.5, 0.75, 0.9])
    def test_distance_from_the_start_is_proportional_to_the_fraction(self, fraction):
        a, b = (56.0, 11.0), (56.5, 12.0)
        total = haversine(*a, *b)
        got = haversine(*a, *interpolate_great_circle(*a, *b, fraction))
        assert got / total == pytest.approx(fraction, abs=1e-9)

    def test_equal_steps_cover_equal_ground(self):
        """The property that makes a densified path scoreable step by step: six equal
        fractions of an hourly step are six equal ten-minute advances."""
        a, b = (56.0, 11.0), (56.4, 11.9)
        points = [interpolate_great_circle(*a, *b, j / 6) for j in range(7)]
        legs = [haversine(*points[i], *points[i + 1]) for i in range(6)]
        assert max(legs) - min(legs) < 1e-9

    def test_a_linear_fill_would_not_be_evenly_spaced(self):
        """Contrast: interpolating the coordinates gives legs of unequal length, so the
        distinction this function draws is not cosmetic."""
        a, b = (70.0, 0.0), (70.0, 26.0)
        pts = [
            (a[0] + (b[0] - a[0]) * j / 6, a[1] + (b[1] - a[1]) * j / 6)
            for j in range(7)
        ]
        legs = [haversine(*pts[i], *pts[i + 1]) for i in range(6)]
        gc = [interpolate_great_circle(*a, *b, j / 6) for j in range(7)]
        gc_legs = [haversine(*gc[i], *gc[i + 1]) for i in range(6)]
        assert max(legs) - min(legs) > max(gc_legs) - min(gc_legs)


class TestGreatCircleGeometry:
    def test_east_west_path_bulges_poleward_of_the_linear_path(self):
        """The signature of a great circle: the shortest route between two points at the
        same latitude passes closer to the pole than the parallel does."""
        a, b = (70.0, 0.0), (70.0, 26.0)
        lat, _ = interpolate_great_circle(*a, *b, 0.5)
        assert lat > 70.0

    @pytest.mark.parametrize(
        "lon_delta, floor_m, ceiling_m",
        [
            (0.30, 5.0, 30.0),  # about one hour at DMA speeds
            (0.90, 50.0, 200.0),  # about three hours
        ],
    )
    def test_divergence_from_linear_at_dma_scale(self, lon_delta, floor_m, ceiling_m):
        """Bracket the error a linear fill would introduce on this data.

        Measured rather than asserted from theory: roughly 10 m over an hourly step and 90 m
        over a three-hour one. Small beside a best-of-16 ADE near 860 m, but it is a
        systematic bias towards the equator, and it costs nothing to avoid.
        """
        a = (DMA_LAT, 11.0)
        b = (DMA_LAT, 11.0 + lon_delta)
        gc = interpolate_great_circle(*a, *b, 0.5)
        gap_m = haversine(*gc, *linear_midpoint(a, b)) * 1000
        assert floor_m < gap_m < ceiling_m

    def test_path_along_a_meridian_keeps_its_longitude(self):
        for f in (0.25, 0.5, 0.75):
            lat, lon = interpolate_great_circle(55.0, 11.0, 58.0, 11.0, f)
            assert lon == pytest.approx(11.0, abs=1e-9)
            assert 55.0 < lat < 58.0

    def test_path_along_the_equator_stays_on_the_equator(self):
        for f in (0.25, 0.5, 0.75):
            lat, _ = interpolate_great_circle(0.0, 10.0, 0.0, 20.0, f)
            assert lat == pytest.approx(0.0, abs=1e-9)

    def test_crossing_the_antimeridian_does_not_go_the_long_way(self):
        """A naive average of 179 and -179 is 0, which is a quarter of the world away."""
        lat, lon = interpolate_great_circle(10.0, 179.0, 10.0, -179.0, 0.5)
        assert abs(lon) == pytest.approx(180.0, abs=1e-6)
        assert lat == pytest.approx(10.0, abs=0.01)
        a, b = (10.0, 179.0), (10.0, -179.0)
        assert haversine(*a, lat, lon) == pytest.approx(haversine(*a, *b) / 2, rel=1e-6)


class TestSymmetryAndExtrapolation:
    def test_reversing_the_endpoints_mirrors_the_fraction(self):
        forward = interpolate_great_circle(56.0, 11.0, 57.5, 12.5, 0.3)
        backward = interpolate_great_circle(57.5, 12.5, 56.0, 11.0, 0.7)
        assert forward == pytest.approx(backward, abs=1e-12)

    @pytest.mark.parametrize("fraction", [-0.5, 1.5, 2.0])
    def test_fractions_outside_the_unit_interval_stay_on_the_great_circle(
        self, fraction
    ):
        """Documented behaviour: values outside [0, 1] extrapolate along the same circle.

        Checked by bearing rather than position: an extrapolated point must be collinear
        with the original pair on the sphere, which for a meridian means the longitude is
        unchanged.
        """
        _, lon = interpolate_great_circle(50.0, 11.0, 55.0, 11.0, fraction)
        assert lon == pytest.approx(11.0, abs=1e-9)

    def test_extrapolation_distance_scales_with_the_fraction(self):
        a, b = (56.0, 11.0), (56.0, 11.5)
        step = haversine(*a, *b)
        beyond = interpolate_great_circle(*a, *b, 2.0)
        assert haversine(*a, *beyond) == pytest.approx(2 * step, rel=1e-6)
