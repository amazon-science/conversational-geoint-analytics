"""FindHotspots at harbour scale (#761).

Two defects made the density pipeline unusable at the scale most
spatial-analytics questions are asked at, and with stock parameters
``find_hotspots`` returned zero hotspots on a scene with three obvious clusters:

1. ``min_distance_km`` was converted to cells and handed to
   ``peak_local_max`` as ``min_distance``, and skimage defaults
   ``exclude_border`` to the same number — so one knob set both "how far apart
   must peaks be" and "how wide a border cannot hold a peak". Asking for
   stricter separation progressively blinded more of the map.
2. The 30 km default was 170 cells on a 110-cell harbour grid, wider than the
   grid, leaving nothing to search.

No test covered ``find_hotspots`` below regional scale, which is why both
survived. These fixtures are harbour-shaped: clusters a few km apart in a scene
tens of km across, with one at the corner of the data's own bounding box.
"""

import numpy as np
import pandas as pd
import pytest

from fangorn.roots.geospatial.science.density import (
    build_grid,
    evaluate_density_grid,
    find_hotspots,
)
from fangorn.roots.geospatial.science.density.grid import kde_grid_bounds
from fangorn.roots.geospatial.science.kde import ProductKDE, SpatialKernel

# A harbour: two terminals ~5 km apart plus one at the corner of the data extent.
HARBOUR_CENTRES = [(33.70, -118.30), (33.74, -118.24), (33.7005, -118.3395)]
EDGE_CLUSTER = HARBOUR_CENTRES[2]
# A coastline: clusters ~200 km apart, the scale the old 30 km default suited.
REGIONAL_CENTRES = [(33.0, -118.0), (35.0, -119.5), (31.2, -116.6)]


def scene(
    centres: list[tuple[float, float]],
    spread_deg: float,
    bandwidth_km: float,
    n: int = 800,
    grid_res: int = 110,
    seed: int = 0,
):
    """Fit a KDE over clustered observations and evaluate it on a padded grid.

    Mirrors the production path: ``kde_grid_bounds`` pads the data extent, so the
    grid is slightly larger than the observations, and ``build_grid`` /
    ``evaluate_density_grid`` produce the surface ``find_hotspots`` segments.
    """
    rng = np.random.default_rng(seed)
    lats, lons = [], []
    for lat, lon in centres:
        lats.append(rng.normal(lat, spread_deg, n))
        lons.append(rng.normal(lon, spread_deg, n))
    lats, lons = np.concatenate(lats), np.concatenate(lons)

    bounds = kde_grid_bounds(lats, lons)
    grid = build_grid(
        (bounds.min_lat, bounds.min_lon, bounds.max_lat, bounds.max_lon),
        grid_res=grid_res,
    )
    kernel = SpatialKernel(bandwidth_km=bandwidth_km, adaptive=False).fit(lats, lons)
    density = evaluate_density_grid(
        ProductKDE(kernels={"space": kernel}, data={}), grid, {}
    )
    frame = pd.DataFrame({"LAT": lats, "LON": lons})
    return grid, density, frame


def harbour():
    return scene(HARBOUR_CENTRES, spread_deg=0.0035, bandwidth_km=0.6)


def regional():
    return scene(REGIONAL_CENTRES, spread_deg=0.08, bandwidth_km=25.0)


def found_near(hotspots: list[dict], centre: tuple[float, float]) -> bool:
    lat, lon = centre
    return any(
        abs(h["peak_latlon"][0] - lat) < 0.02 and abs(h["peak_latlon"][1] - lon) < 0.02
        for h in hotspots
    )


class TestStockDefaultsAtHarbourScale:
    def test_the_obvious_clusters_are_found_with_no_tuning(self):
        """The headline symptom: zero hotspots on a scene with three clusters."""
        grid, density, frame = harbour()

        hotspots = find_hotspots(
            density, grid["grid_lats"], grid["grid_lons"], df=frame
        )

        assert len(hotspots) == 3, [h["peak_latlon"] for h in hotspots]

    def test_the_default_separation_is_derived_from_the_grid_not_fixed_in_km(self):
        """30 km was 170 cells on this 110-cell grid — wider than the grid itself,
        so the peak set was empty and there was nothing to build a boundary from.
        """
        grid, density, frame = harbour()

        derived = find_hotspots(density, grid["grid_lats"], grid["grid_lons"], df=frame)
        old_default = find_hotspots(
            density,
            grid["grid_lats"],
            grid["grid_lons"],
            df=frame,
            min_distance_km=30.0,
        )

        assert len(derived) > len(old_default)

    def test_each_hotspot_has_a_usable_boundary_and_observations(self):
        """#682 saw "1 degenerate blob (obs=0, no usable boundary)", which was
        this defect upstream: no peaks means no basin to contour."""
        grid, density, frame = harbour()

        hotspots = find_hotspots(
            density, grid["grid_lats"], grid["grid_lons"], df=frame
        )

        for hotspot in hotspots:
            assert len(hotspot["boundary"]) >= 3, hotspot["label"]
            assert hotspot["total_obs"] > 0, hotspot["label"]

    def test_the_observations_are_attributed_not_lost(self):
        grid, density, frame = harbour()

        hotspots = find_hotspots(
            density, grid["grid_lats"], grid["grid_lons"], df=frame
        )

        attributed = sum(h["total_obs"] for h in hotspots)
        assert attributed > 0.5 * len(frame), attributed


class TestBorderEligibilityIsIndependentOfSeparation:
    @pytest.mark.parametrize("min_distance_km", [1.0, 2.0, 3.0, 5.0, 10.0, 30.0])
    def test_a_cluster_at_the_data_edge_is_found_at_every_separation(
        self, min_distance_km
    ):
        """The coupling made this impossible to express: the knob for "peaks must
        be this far apart" was also the knob for "this much of the map cannot hold
        a peak", so stricter separation blinded the edges. A terminal at a harbour
        mouth or an anchorage at the edge of the requested AOI is ordinary.
        """
        grid, density, frame = harbour()

        hotspots = find_hotspots(
            density,
            grid["grid_lats"],
            grid["grid_lons"],
            df=frame,
            min_distance_km=min_distance_km,
        )

        assert found_near(hotspots, EDGE_CLUSTER), [h["peak_latlon"] for h in hotspots]

    def test_stricter_separation_merges_peaks_rather_than_blinding_the_map(self):
        """Separation should still do its job — fewer, larger hotspots — but it
        must never drive the count to zero by making the grid ineligible.
        """
        grid, density, frame = harbour()

        counts = [
            len(
                find_hotspots(
                    density,
                    grid["grid_lats"],
                    grid["grid_lons"],
                    df=frame,
                    min_distance_km=km,
                )
            )
            for km in (1.0, 3.0, 5.0, 10.0, 30.0)
        ]

        assert counts == sorted(counts, reverse=True), counts
        assert min(counts) >= 1, counts

    def test_a_separation_wider_than_the_grid_still_returns_the_strongest_peak(self):
        """Previously this returned nothing at all."""
        grid, density, frame = harbour()

        hotspots = find_hotspots(
            density,
            grid["grid_lats"],
            grid["grid_lons"],
            df=frame,
            min_distance_km=500.0,
        )

        assert len(hotspots) == 1


class TestRegionalScaleIsUnchanged:
    def test_the_derived_default_reproduces_the_old_fixed_default(self):
        """0.05 of the grid width was chosen to land on the old 30 km at the scale
        where 30 km worked, so regional results do not move."""
        grid, density, frame = regional()

        derived = find_hotspots(density, grid["grid_lats"], grid["grid_lons"], df=frame)
        explicit = find_hotspots(
            density,
            grid["grid_lats"],
            grid["grid_lons"],
            df=frame,
            min_distance_km=30.0,
        )

        assert len(derived) == len(explicit) == 3

    def test_an_explicit_kilometre_value_is_still_honoured(self):
        """The parameter is not ignored — merging at a wide separation still
        happens, so callers who tuned it keep their behaviour."""
        grid, density, frame = regional()

        wide = find_hotspots(
            density,
            grid["grid_lats"],
            grid["grid_lons"],
            df=frame,
            min_distance_km=400.0,
        )

        assert len(wide) < 3


class TestDegenerateGrids:
    def test_an_all_zero_grid_returns_no_hotspots(self):
        grid, _, frame = harbour()

        hotspots = find_hotspots(
            np.zeros((110, 110)), grid["grid_lats"], grid["grid_lons"], df=frame
        )

        assert hotspots == []

    def test_a_single_cluster_is_one_hotspot(self):
        grid, density, frame = scene(
            [(33.70, -118.30)], spread_deg=0.0035, bandwidth_km=0.6
        )

        hotspots = find_hotspots(
            density, grid["grid_lats"], grid["grid_lons"], df=frame
        )

        assert len(hotspots) == 1
        assert hotspots[0]["total_obs"] > 0

    def test_a_cluster_in_the_extreme_corner_is_still_detectable(self):
        """The padding from ``kde_grid_bounds`` insets the data from the grid
        edge, but a peak sitting on the grid edge itself must also be reachable —
        that is what ``exclude_border=False`` guarantees.
        """
        grid, density, frame = harbour()
        # Plant a peak in the literal corner of the grid.
        density = density.copy()
        density[0, 0] = density.max() * 2

        hotspots = find_hotspots(
            density, grid["grid_lats"], grid["grid_lons"], df=frame, min_distance_km=1.0
        )

        corners = [
            h
            for h in hotspots
            if h["peak_latlon"] == (grid["grid_lats"][0], grid["grid_lons"][0])
        ]
        assert corners, [h["peak_latlon"] for h in hotspots]
