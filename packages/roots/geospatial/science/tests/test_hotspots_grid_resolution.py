"""Hotspot counts must come from the data, not from the grid resolution.

A grid cannot represent structure finer than its own cell. When the KDE's
bandwidth is narrower than a cell, each observation's contribution lands in
essentially one node and the sampled value depends on where that node fell
relative to the kernel's centre — the surface is aliased and peak *heights*
become an artefact of grid alignment. ``find_hotspots`` compares peaks against
the global maximum (``min_peak_fraction``), so a real cluster whose peak node
landed off-centre is scored as near-empty and discarded.

That configuration is the common one for AIS, not a corner case: ports are a few
hundred metres across and sit hundreds of kilometres apart, so ``analyze_spatial``
derives a sub-kilometre bandwidth from ping spacing while the default 100-node
grid over that extent has multi-kilometre cells. Three seeded ports came back as
10, 1, 4 and 3 hotspots at grid resolutions of 50, 100, 150 and 200 — the count
tracked the grid — and at the default resolution two of the three were culled.
"""

import numpy as np
import pytest

from fangorn.roots.geospatial.science.density import (
    build_grid,
    find_hotspots,
    grid_resolvable_bandwidth_km,
    kde_grid_bounds,
)
from fangorn.roots.geospatial.science.kde import ProductKDE, SpatialKernel
from fangorn.roots.geospatial.science.signal import analyze_spatial

# Three ports a few hundred metres across, spread over a ~450 km extent — the
# shape of the AIS scenes this pipeline is asked about.
PORTS = [(-25.0, 113.0), (-28.0, 114.5), (-25.0, 116.0)]
PORT_SPREAD_DEG = 0.003


def scene(centres=PORTS, spread_deg=PORT_SPREAD_DEG, n=400, seed=99):
    """Observations clustered tightly around each centre."""
    rng = np.random.default_rng(seed)
    lats, lons = [], []
    for lat, lon in centres:
        lats.append(rng.normal(lat, spread_deg, n))
        lons.append(rng.normal(lon, spread_deg, n))
    return np.concatenate(lats), np.concatenate(lons)


def hotspots_at(lats, lons, grid_res, bandwidth_km=None, resolve_to_grid=True):
    """Cut hotspots from a grid, mirroring the production path.

    ``bandwidth_km`` defaults to what ``analyze_spatial`` recommends, which is
    what BuildKDE's description tells callers to use.
    """
    if bandwidth_km is None:
        bandwidth_km = analyze_spatial(lats, lons)["bandwidth_km"]
    bounds = kde_grid_bounds(lats, lons)
    grid = build_grid(bounds, grid_res=grid_res)
    effective = (
        grid_resolvable_bandwidth_km(bandwidth_km, grid["avg_cell_km"])
        if resolve_to_grid
        else bandwidth_km
    )
    kernel = SpatialKernel(bandwidth_km=effective, adaptive=False).fit(lats, lons)
    kde = ProductKDE(
        kernels={"space": kernel}, data={"space": np.column_stack([lats, lons])}
    )
    density = kde.evaluate_grid(
        kde.precompute_grid(grid["grid_lats"], grid["grid_lons"]), {}
    ).reshape(grid_res, grid_res)
    return find_hotspots(density, grid["grid_lats"], grid["grid_lons"])


class TestGridResolvableBandwidth:
    def test_a_bandwidth_the_grid_already_resolves_is_returned_unchanged(self):
        assert grid_resolvable_bandwidth_km(10.0, 1.0) == 10.0

    def test_a_bandwidth_narrower_than_two_cells_is_raised_to_two_cells(self):
        assert grid_resolvable_bandwidth_km(0.5, 4.0) == 8.0

    def test_the_bandwidth_is_never_lowered(self):
        for bandwidth, cell in [(100.0, 0.1), (5.0, 2.5), (0.01, 0.001)]:
            assert grid_resolvable_bandwidth_km(bandwidth, cell) >= bandwidth

    def test_a_degenerate_cell_size_leaves_the_bandwidth_alone(self):
        """A zero or negative cell size carries no information about resolution,
        so it must not be allowed to drive the bandwidth to zero."""
        assert grid_resolvable_bandwidth_km(3.0, 0.0) == 3.0
        assert grid_resolvable_bandwidth_km(3.0, -1.0) == 3.0

    def test_the_floor_is_exactly_two_cells_at_the_boundary(self):
        assert grid_resolvable_bandwidth_km(8.0, 4.0) == 8.0


class TestHotspotCountIsIndependentOfGridResolution:
    """The regression: the count tracked the grid rather than the data."""

    @pytest.mark.parametrize("grid_res", [50, 100, 150, 200])
    def test_three_ports_are_found_at_every_grid_resolution(self, grid_res):
        lats, lons = scene()

        found = hotspots_at(lats, lons, grid_res)

        assert len(found) == len(PORTS), (
            f"grid_res={grid_res} found {len(found)} hotspots for "
            f"{len(PORTS)} seeded ports"
        )

    def test_the_count_does_not_change_as_the_grid_is_refined(self):
        lats, lons = scene()

        counts = {gr: len(hotspots_at(lats, lons, gr)) for gr in (50, 100, 150, 200)}

        assert len(set(counts.values())) == 1, counts

    def test_each_port_is_recovered_near_its_seeded_position(self):
        lats, lons = scene()

        found = hotspots_at(lats, lons, 100)
        centroids = [h["centroid"] for h in found]

        # Matched by proximity, not by sort order: two ports share a latitude, so
        # sub-degree jitter would otherwise decide the pairing.
        for exp_lat, exp_lon in PORTS:
            nearest = min(
                centroids,
                key=lambda c: (c[0] - exp_lat) ** 2 + (c[1] - exp_lon) ** 2,
            )
            assert abs(nearest[0] - exp_lat) < 0.1, (nearest, exp_lat)
            assert abs(nearest[1] - exp_lon) < 0.1, (nearest, exp_lon)

    def test_without_the_floor_the_default_grid_loses_real_ports(self):
        """Pins the defect itself, so this cannot regress unnoticed.

        At the default resolution the recommended bandwidth is ~8x narrower than
        a cell and the aliased surface yields a single hotspot for three ports.
        """
        lats, lons = scene()

        unresolved = hotspots_at(lats, lons, 100, resolve_to_grid=False)

        assert len(unresolved) < len(PORTS)
        assert len(hotspots_at(lats, lons, 100)) == len(PORTS)

    def test_a_grid_fine_enough_to_resolve_the_kernel_needs_no_floor(self):
        """The floor is a remedy for coarseness, not a correction to the data:
        where the grid already resolves the bandwidth it changes nothing.

        Note the resolution that takes: ~2000 nodes per axis for a 450 km extent
        and a sub-kilometre bandwidth, whose product is why refining the grid is
        not the affordable fix.
        """
        lats, lons = scene()
        bandwidth = analyze_spatial(lats, lons)["bandwidth_km"]
        bounds = kde_grid_bounds(lats, lons)
        fine = build_grid(bounds, grid_res=2000)["avg_cell_km"]

        assert fine <= bandwidth / 2
        assert grid_resolvable_bandwidth_km(bandwidth, fine) == bandwidth


class TestHarbourScaleIsUnaffected:
    """#761 fixed hotspots at harbour scale; the floor must not undo that."""

    def test_three_terminals_in_a_harbour_are_still_found(self):
        lats, lons = scene(
            centres=[(33.70, -118.30), (33.74, -118.24), (33.7005, -118.3395)],
            spread_deg=0.0035,
            n=800,
            seed=0,
        )

        for grid_res in (100, 110, 150):
            assert len(hotspots_at(lats, lons, grid_res)) == 3, grid_res

    def test_a_harbour_grid_already_resolves_its_own_bandwidth(self):
        """At harbour scale the extent-to-bandwidth ratio is small enough that
        the grid resolves the kernel, so the floor never engages."""
        lats, lons = scene(
            centres=[(33.70, -118.30), (33.74, -118.24)],
            spread_deg=0.0035,
            n=800,
            seed=3,
        )
        bandwidth = analyze_spatial(lats, lons)["bandwidth_km"]
        cell = build_grid(kde_grid_bounds(lats, lons), grid_res=110)["avg_cell_km"]

        assert grid_resolvable_bandwidth_km(bandwidth, cell) > bandwidth
        assert len(hotspots_at(lats, lons, 110)) == 2
