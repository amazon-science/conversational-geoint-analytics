"""Tests for fangorn.roots.geospatial.science.spatial subpackage."""

import numpy as np
import pandas as pd
import pytest


class TestGeo:
    def test_haversine_known_distance(self):
        from fangorn.roots.geospatial.science.spatial.geo import haversine

        # London to Paris ≈ 343 km
        d = haversine(51.5, -0.12, 48.85, 2.35)
        assert 340 < d < 350

    def test_haversine_zero_distance(self):
        from fangorn.roots.geospatial.science.spatial.geo import haversine

        d = haversine(55.0, 11.0, 55.0, 11.0)
        assert d == 0.0

    def test_haversine_vectorized(self):
        from fangorn.roots.geospatial.science.spatial.geo import haversine

        lats1 = np.array([55.0, 56.0])
        lons1 = np.array([11.0, 12.0])
        lats2 = np.array([55.1, 56.1])
        lons2 = np.array([11.1, 12.1])
        d = haversine(lats1, lons1, lats2, lons2)
        assert d.shape == (2,)
        assert np.all(d > 0)

    def test_bearing_north(self):
        from fangorn.roots.geospatial.science.spatial.geo import bearing

        b = bearing(55.0, 11.0, 56.0, 11.0)
        assert abs(b - 0.0) < 1.0  # Due north

    def test_bearing_east(self):
        from fangorn.roots.geospatial.science.spatial.geo import bearing

        b = bearing(0.0, 0.0, 0.0, 1.0)
        assert abs(b - 90.0) < 1.0

    def test_min_haversine_to_route(self):
        from fangorn.roots.geospatial.science.spatial.geo import min_haversine_to_route

        pts = np.deg2rad(np.array([[55.0, 11.0], [55.5, 11.5]]))
        route = np.deg2rad(np.array([[55.0, 11.0], [55.1, 11.1], [55.2, 11.2]]))
        dists = min_haversine_to_route(pts, route)
        assert dists[0] < 0.1  # First point is on the route
        assert dists[1] > dists[0]


class TestH3:
    def test_h3_resolution_for_distance(self):
        from fangorn.roots.geospatial.science.spatial.h3 import (
            h3_resolution_for_distance,
        )

        res = h3_resolution_for_distance(5000)  # 5km
        assert 3 <= res <= 6

    def test_assign_h3_cells(self):
        from fangorn.roots.geospatial.science.spatial.h3 import assign_h3_cells

        df = pd.DataFrame({"LAT": [55.0, 55.1], "LON": [11.0, 11.1]})
        result = assign_h3_cells(df, lat_col="LAT", lon_col="LON", resolution=4)
        assert "h3_cell" in result.columns
        assert len(result) == 2
        assert result["h3_cell"].iloc[0] != ""

    def test_assign_h3_cells_case_insensitive(self):
        from fangorn.roots.geospatial.science.spatial.h3 import assign_h3_cells

        df = pd.DataFrame({"lat": [55.0, 55.1], "lon": [11.0, 11.1]})
        result = assign_h3_cells(df, lat_col="LAT", lon_col="LON", resolution=4)
        assert "h3_cell" in result.columns
        assert len(result) == 2


class TestCells:
    @pytest.fixture
    def sample_cell_data(self):
        rng = np.random.default_rng(42)
        n = 200
        times = pd.date_range("2024-01-01", periods=n, freq="1h")
        return pd.DataFrame({
            "ENTITY_ID": rng.choice(["A", "B", "C"], n),
            "TIMESTAMP": times,
            "h3_cell": rng.choice(["cell_0", "cell_1"], n),
        })

    def test_compute_cell_counts(self, sample_cell_data):
        from fangorn.roots.geospatial.science.cells import compute_cell_counts

        result = compute_cell_counts(sample_cell_data)
        assert "h3_cell" in result.columns
        assert "timestamp" in result.columns
        assert "entity_count" in result.columns
        assert len(result) > 0
        assert result["entity_count"].min() >= 1

    def test_compute_cell_kinematics(self):
        from fangorn.roots.geospatial.science.cells import compute_cell_kinematics

        rng = np.random.default_rng(42)
        n = 100
        df = pd.DataFrame({
            "h3_cell": rng.choice(["cell_0", "cell_1"], n),
            "TIMESTAMP": pd.date_range("2024-01-01", periods=n, freq="1h"),
            "SPEED": rng.normal(12, 3, n),
            "COURSE": rng.uniform(0, 360, n),
        })
        result = compute_cell_kinematics(df)
        assert "median_speed" in result.columns
        assert "bearing_R" in result.columns
        assert len(result) > 0

    def test_detect_cell_cycles(self, sample_cell_data):
        from fangorn.roots.geospatial.science.cells import (
            compute_cell_counts,
            detect_cell_cycles,
        )

        counts = compute_cell_counts(sample_cell_data, stride=pd.Timedelta("3h"))
        result = detect_cell_cycles(counts, min_points=10)
        assert "total_cells_analyzed" in result
        assert "cells_with_cycles" in result
        assert "periods" in result


class TestCompare:
    def test_compare_linear_distributions(self):
        from fangorn.roots.geospatial.science.stats import compare_distributions

        rng = np.random.default_rng(42)
        a = rng.normal(0, 1, 100)
        b = rng.normal(3, 1, 100)  # Shifted mean
        result = compare_distributions(a, b)
        assert result["ks_pvalue"] < 0.05
        assert result["mannwhitney_pvalue"] < 0.05

    def test_compare_circular_distributions(self):
        from fangorn.roots.geospatial.science.stats import compare_distributions

        rng = np.random.default_rng(42)
        a = rng.normal(90, 20, 100) % 360
        b = rng.normal(270, 20, 100) % 360
        result = compare_distributions(a, b, circular=True)
        assert "circular_mean_a" in result
        assert "kuiper_D" in result

    def test_compare_insufficient_data(self):
        from fangorn.roots.geospatial.science.stats import compare_distributions

        result = compare_distributions(np.array([1, 2]), np.array([3, 4]))
        assert "error" in result


class TestCorrelation:
    def test_spacetime_correlate_finds_cooccurrence(self):
        from fangorn.roots.geospatial.science.spatial.correlation import (
            spacetime_correlate,
        )

        base_time = pd.Timestamp("2024-01-01 12:00")
        df_a = pd.DataFrame({
            "latitude": [55.0, 55.1],
            "longitude": [11.0, 11.1],
            "timestamp": [base_time, base_time + pd.Timedelta(hours=2)],
        })
        df_b = pd.DataFrame({
            "latitude": [55.0, 56.0],
            "longitude": [11.0, 12.0],
            "timestamp": [
                base_time + pd.Timedelta(minutes=10),
                base_time + pd.Timedelta(hours=5),
            ],
        })
        result = spacetime_correlate(
            [df_a, df_b], within_meters=50000, within_seconds=3600
        )
        # Should find at least one co-occurrence (both near 55.0, 11.0 within 1 hour)
        assert len(result) >= 1

    def test_correlation_matrix(self):
        from fangorn.roots.geospatial.science.spatial.correlation import (
            correlation_matrix,
        )

        df_a = pd.DataFrame({"latitude": [55.0, 55.1], "longitude": [11.0, 11.1]})
        df_b = pd.DataFrame({"latitude": [55.0, 60.0], "longitude": [11.0, 20.0]})
        mat = correlation_matrix([df_a, df_b], h3_resolution=4)
        assert mat.shape == (2, 2)
        assert mat[0, 0] == 1.0
        assert 0 <= mat[0, 1] <= 1.0
