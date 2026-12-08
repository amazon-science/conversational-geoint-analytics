"""Tests for fangorn.roots.geospatial.science.density subpackage."""

import pickle

import numpy as np
import pandas as pd
import pytest

from fangorn.roots.geospatial.science import ProductKDE, SpatialKernel
from fangorn.roots.geospatial.science.density import (
    KdeGridBounds,
    build_grid,
    evaluate_density_grid,
    find_hotspots,
    kde_grid_bounds,
)


class TestKdeGridBounds:
    """Tests for kde_grid_bounds (issue #475).

    Without padding, edge-cluster KDE peaks are clipped because the grid
    boundary coincides with the outermost observations — no density bleeds
    beyond the extent.  The helper must expand bounds by 10% (min 0.05°).
    """

    def test_bounds_exceed_data_extent(self):
        lats = np.array([-28.0, 0.0, 28.0])
        lons = np.array([-50.0, 0.0, 50.0])

        min_lat, min_lon, max_lat, max_lon = kde_grid_bounds(lats, lons)

        assert min_lat < lats.min()
        assert max_lat > lats.max()
        assert min_lon < lons.min()
        assert max_lon > lons.max()

    def test_padding_is_ten_percent(self):
        lats = np.array([0.0, 10.0])
        lons = np.array([0.0, 20.0])

        min_lat, min_lon, max_lat, max_lon = kde_grid_bounds(
            lats, lons, pad_fraction=0.10, min_pad_deg=0.0
        )

        assert abs(min_lat - (-1.0)) < 1e-9  # 10% of 10° = 1°
        assert abs(max_lat - 11.0) < 1e-9
        assert abs(min_lon - (-2.0)) < 1e-9  # 10% of 20° = 2°
        assert abs(max_lon - 22.0) < 1e-9

    def test_minimum_pad_applied_for_small_extents(self):
        lats = np.array([0.0, 0.001])
        lons = np.array([0.0, 0.001])

        min_lat, min_lon, max_lat, max_lon = kde_grid_bounds(lats, lons)

        assert min_lat <= -0.05
        assert max_lat >= 0.051
        assert min_lon <= -0.05
        assert max_lon >= 0.051

    def test_edge_cluster_contained_in_grid(self):
        """Edge observation must fall inside the padded grid, not on the boundary.

        Reproduces the scenario from issue #475: port clusters at the data
        extent edges were being clipped by the tight grid.
        """
        lats = np.concatenate([
            np.full(20, -28.0) + np.random.default_rng(1).uniform(-0.1, 0.1, 20),
            np.full(20, 0.0) + np.random.default_rng(2).uniform(-0.1, 0.1, 20),
            np.full(20, 28.0) + np.random.default_rng(3).uniform(-0.1, 0.1, 20),
        ])
        lons = np.concatenate([
            np.full(20, -50.0) + np.random.default_rng(4).uniform(-0.1, 0.1, 20),
            np.full(20, 0.0) + np.random.default_rng(5).uniform(-0.1, 0.1, 20),
            np.full(20, 50.0) + np.random.default_rng(6).uniform(-0.1, 0.1, 20),
        ])

        min_lat, min_lon, max_lat, max_lon = kde_grid_bounds(lats, lons)

        assert min_lat < lats.min()
        assert max_lat > lats.max()
        assert min_lon < lons.min()
        assert max_lon > lons.max()

    def test_composes_with_build_grid(self):
        """kde_grid_bounds output feeds directly into build_grid."""
        lats = np.array([-28.0, 0.0, 28.0])
        lons = np.array([-50.0, 0.0, 50.0])

        grid = build_grid(kde_grid_bounds(lats, lons), grid_res=10)

        assert grid["grid_res"] == 10
        assert grid["grid_lats"][0] < lats.min()
        assert grid["grid_lats"][-1] > lats.max()

    def test_named_fields(self):
        """KdeGridBounds fields are accessible by name, not just position."""
        lats = np.array([10.0, 20.0])
        lons = np.array([30.0, 40.0])

        b = kde_grid_bounds(lats, lons)

        assert isinstance(b, KdeGridBounds)
        assert b.min_lat < b.max_lat
        assert b.min_lon < b.max_lon

    def test_pickle_round_trip(self):
        """KdeGridBounds survives pickle — field names and values preserved.

        Guards the .bounds.npz artifact contract: build_kde stores the result
        of kde_grid_bounds; find_hotspots_tool loads it and passes it to
        build_grid.  A regression in field order or type would surface here.
        """
        lats = np.array([-28.0, 0.0, 28.0])
        lons = np.array([-50.0, 0.0, 50.0])
        original = kde_grid_bounds(lats, lons)

        restored = pickle.loads(pickle.dumps(original))

        assert isinstance(restored, KdeGridBounds)
        assert restored.min_lat == original.min_lat
        assert restored.min_lon == original.min_lon
        assert restored.max_lat == original.max_lat
        assert restored.max_lon == original.max_lon
        # Confirm it still feeds build_grid correctly after round-trip
        grid = build_grid(restored, grid_res=5)
        assert grid["grid_lats"][0] == restored.min_lat
        assert grid["grid_lats"][-1] == restored.max_lat

    def test_handles_arrow_extension_array(self):
        """kde_grid_bounds works with pyarrow-backed pandas columns.

        In production, DuckDB returns pyarrow-backed DataFrames. Calling
        df[col].values yields an ArrowExtensionArray which lacks .max()/.min().
        The function must handle this gracefully (regression test for the
        'ArrowExtensionArray has no attribute max' bug).
        """
        import pyarrow as pa

        # Simulate what pandas does with a pyarrow-backed column
        arrow_arr = pa.array([56.0, 56.5, 57.0], type=pa.float64())
        arrow_ext = arrow_arr.to_pandas().values  # This is ArrowExtensionArray

        lats = arrow_ext
        lons = pa.array([10.0, 10.5, 11.0], type=pa.float64()).to_pandas().values

        # Should not raise 'ArrowExtensionArray has no attribute max'
        bounds = kde_grid_bounds(lats, lons)
        assert bounds.min_lat < 56.0
        assert bounds.max_lat > 57.0
        assert bounds.min_lon < 10.0
        assert bounds.max_lon > 11.0


class TestGrid:
    def test_build_grid(self):
        grid = build_grid((54.5, 10.5, 55.5, 11.5), grid_res=50)
        assert grid["grid_res"] == 50
        assert len(grid["grid_lats"]) == 50
        assert len(grid["grid_lons"]) == 50
        assert grid["avg_cell_km"] > 0

    def test_evaluate_density_grid(self):
        rng = np.random.default_rng(42)
        lats = rng.normal(55.0, 0.1, 200)
        lons = rng.normal(11.0, 0.1, 200)
        sk = SpatialKernel(bandwidth_km=10.0, adaptive=True).fit(lats, lons)
        kde = ProductKDE(kernels={"space": sk}, data={})
        grid = build_grid((54.5, 10.5, 55.5, 11.5), grid_res=20)
        density = evaluate_density_grid(kde, grid, {})
        assert density.shape == (20, 20)
        assert density.max() > 0


class TestHotspots:
    @pytest.fixture
    def two_cluster_data(self):
        rng = np.random.default_rng(42)
        lats = np.concatenate([
            rng.normal(55.0, 0.05, 150),
            rng.normal(55.5, 0.05, 150),
        ])
        lons = np.concatenate([
            rng.normal(11.0, 0.05, 150),
            rng.normal(11.5, 0.05, 150),
        ])
        return lats, lons

    def test_find_hotspots_detects_clusters(self, two_cluster_data):
        lats, lons = two_cluster_data
        sk = SpatialKernel(bandwidth_km=10.0, adaptive=True).fit(lats, lons)
        kde = ProductKDE(kernels={"space": sk}, data={})
        grid = build_grid((54.5, 10.5, 56.0, 12.0), grid_res=50)
        density = evaluate_density_grid(kde, grid, {})

        hotspots = find_hotspots(
            density,
            grid["grid_lats"],
            grid["grid_lons"],
            min_distance_km=20.0,
            min_prominence=0.05,
        )
        assert len(hotspots) >= 2
        assert hotspots[0]["peak_density"] > 0
        assert hotspots[0]["boundary"]  # Has polygon boundary
        assert "label" in hotspots[0]

    def test_find_hotspots_with_obs_counting(self, two_cluster_data):
        lats, lons = two_cluster_data
        df = pd.DataFrame({"LAT": lats, "LON": lons})
        sk = SpatialKernel(bandwidth_km=10.0, adaptive=True).fit(lats, lons)
        kde = ProductKDE(kernels={"space": sk}, data={})
        grid = build_grid((54.5, 10.5, 56.0, 12.0), grid_res=50)
        density = evaluate_density_grid(kde, grid, {})

        hotspots = find_hotspots(
            density,
            grid["grid_lats"],
            grid["grid_lons"],
            df=df,
            min_distance_km=20.0,
            min_prominence=0.05,
        )
        assert any(hs["total_obs"] > 0 for hs in hotspots)

    def test_find_hotspots_empty_grid(self):
        density = np.zeros((20, 20))
        grid_lats = np.linspace(54, 56, 20)
        grid_lons = np.linspace(10, 12, 20)
        hotspots = find_hotspots(density, grid_lats, grid_lons)
        assert hotspots == []

    def test_peak_fraction_floor_rejects_faint_waypoint_peaks(self):
        """Near-zero density peaks (route waypoints) must not become hotspots.

        Regression for the 3-clusters-become-7-hotspots corridor bug: transiting
        vessels lingering at a route waypoint create a faint density bump between
        two real clusters. Because the prominence gate scales with peak density
        (min_prominence * peak_val collapses toward 0 for a near-zero peak), the
        bump survives as a spurious hotspot. The absolute peak-fraction floor
        rejects it.
        """
        # Two strong clusters plus one very faint bump midway between them.
        grid_res = 60
        grid = build_grid((54.5, 10.5, 56.0, 12.0), grid_res=grid_res)
        lat_grid, lon_grid = np.meshgrid(grid["grid_lons"], grid["grid_lats"])

        def blob(clat, clon, amp, sigma=0.08):
            return amp * np.exp(
                -(
                    ((grid["grid_lats"][:, None] - clat) ** 2)
                    + ((grid["grid_lons"][None, :] - clon) ** 2)
                )
                / (2 * sigma**2)
            )

        density = (
            blob(54.75, 10.75, 1.0)  # real cluster A
            + blob(55.75, 11.75, 0.8)  # real cluster B
            + blob(55.25, 11.25, 0.002, sigma=0.05)  # faint waypoint bump (~0.2%)
        )

        # Without the floor the faint bump is detected as a third hotspot.
        without_floor = find_hotspots(
            density,
            grid["grid_lats"],
            grid["grid_lons"],
            min_distance_km=15.0,
            min_prominence=0.1,
            min_peak_fraction=0.0,
        )
        assert len(without_floor) == 3

        # With the default floor only the two real clusters survive.
        with_floor = find_hotspots(
            density,
            grid["grid_lats"],
            grid["grid_lons"],
            min_distance_km=15.0,
            min_prominence=0.1,
            min_peak_fraction=0.05,
        )
        assert len(with_floor) == 2
        assert all(hs["peak_density"] > 0.05 * density.max() for hs in with_floor)
