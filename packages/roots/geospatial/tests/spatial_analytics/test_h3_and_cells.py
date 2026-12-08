"""Tests for H3 utilities and cell aggregation."""

import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science.spatial.h3 import assign_h3_cells


class TestAssignH3Cells:
    def test_adds_h3_column(self):
        df = pd.DataFrame({
            "lat": [37.7749, 37.7750, 34.0522],
            "lon": [-122.4194, -122.4195, -118.2437],
        })
        result = assign_h3_cells(df, lat_col="lat", lon_col="lon", resolution=4)

        assert "h3_cell" in result.columns
        assert len(result) == 3
        # First two points are close, should be same cell at res 4
        assert result.iloc[0]["h3_cell"] == result.iloc[1]["h3_cell"]
        # Third point is far away, different cell
        assert result.iloc[0]["h3_cell"] != result.iloc[2]["h3_cell"]

    def test_different_resolutions(self):
        df = pd.DataFrame({
            "latitude": [37.7749],
            "longitude": [-122.4194],
        })
        r4 = assign_h3_cells(df, "latitude", "longitude", resolution=4)
        r6 = assign_h3_cells(df, "latitude", "longitude", resolution=6)

        assert r4.iloc[0]["h3_cell"] != r6.iloc[0]["h3_cell"]


class TestCellCounts:
    def test_basic_counts(self):
        from fangorn.roots.geospatial.science.cells import compute_cell_counts

        df = pd.DataFrame({
            "entity_id": ["A", "A", "B", "B"],
            "timestamp": pd.to_datetime([
                "2024-01-01 00:00",
                "2024-01-01 01:00",
                "2024-01-01 00:00",
                "2024-01-01 01:00",
            ]),
            "h3_cell": ["cell1", "cell1", "cell1", "cell1"],
        })

        result = compute_cell_counts(
            df,
            h3_col="h3_cell",
            entity_id_col="entity_id",
            time_col="timestamp",
        )

        assert "h3_cell" in result.columns
        assert "timestamp" in result.columns
        assert "entity_count" in result.columns
        assert len(result) > 0


class TestCellKinematics:
    def test_basic_kinematics(self):
        from fangorn.roots.geospatial.science.cells import (
            compute_cell_kinematics,
        )

        rng = np.random.default_rng(42)
        n = 50
        df = pd.DataFrame({
            "h3_cell": ["cell1"] * n,
            "timestamp": pd.date_range("2024-01-01", periods=n, freq="1h"),
            "speed": rng.uniform(0, 15, n),
            "bearing": rng.uniform(0, 360, n),
        })

        result = compute_cell_kinematics(
            df,
            h3_col="h3_cell",
            speed_col="speed",
            bearing_col="bearing",
            time_col="timestamp",
        )

        assert "median_speed" in result.columns
        assert "bearing_R" in result.columns
        assert len(result) > 0
