"""Tests for fangorn.roots.geospatial.science.scoring subpackage."""

import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science import ProductKDE, SpatialKernel
from fangorn.roots.geospatial.science.scoring import (
    score_destination,
    score_pattern,
    score_presence,
    score_route_deviation,
    score_transit_time,
)


class TestScorePresence:
    def test_score_presence_high_density_point(self):
        rng = np.random.default_rng(42)
        lats = rng.normal(55.0, 0.1, 200)
        lons = rng.normal(11.0, 0.1, 200)
        sk = SpatialKernel(bandwidth_km=10.0).fit(lats, lons)
        kde = ProductKDE(kernels={"space": sk}, data={})

        results = score_presence(kde, [{"space": (55.0, 11.0)}])
        assert results[0]["density"] > 0
        assert results[0]["percentile"] > 50  # Center should be high density

    def test_score_presence_low_density_point(self):
        rng = np.random.default_rng(42)
        lats = rng.normal(55.0, 0.1, 200)
        lons = rng.normal(11.0, 0.1, 200)
        sk = SpatialKernel(bandwidth_km=10.0).fit(lats, lons)
        kde = ProductKDE(kernels={"space": sk}, data={})

        results = score_presence(kde, [{"space": (55.5, 11.5)}])
        assert results[0]["percentile"] < 50  # Edge should be lower


class TestScoreDestination:
    def test_score_common_destination(self):
        # 0→1 is very common (10 trips), 0→2 is rare (1 trip)
        od = [[0, 10, 1], [0, 0, 0], [0, 0, 0]]
        result = score_destination(od, origin=0, destination=1)
        assert result["transition_probability"] > 0.8

    def test_score_rare_destination(self):
        od = [[0, 10, 1], [0, 0, 0], [0, 0, 0]]
        result = score_destination(od, origin=0, destination=2)
        assert result["transition_probability"] < 0.2
        assert result["rank_among_destinations"] <= 2  # Among the least common


class TestScoreTransitTime:
    def test_score_normal_transit(self):
        corridors = [
            {
                "origin": 0,
                "destination": 1,
                "transit_hours_all": [2.0, 2.5, 3.0, 2.2, 2.8],
            }
        ]
        result = score_transit_time(corridors, 0, 1, observed_hours=2.5)
        assert 30 < result["percentile"] < 70

    def test_score_slow_transit(self):
        corridors = [
            {
                "origin": 0,
                "destination": 1,
                "transit_hours_all": [2.0, 2.5, 3.0, 2.2, 2.8],
            }
        ]
        result = score_transit_time(corridors, 0, 1, observed_hours=10.0)
        assert result["percentile"] > 90

    def test_score_no_corridor(self):
        result = score_transit_time([], 0, 1, observed_hours=5.0)
        assert "error" in result


class TestScoreRouteDeviation:
    def test_score_on_route(self):
        route = [[55.0, 11.0], [55.5, 11.5], [56.0, 12.0]]
        corridors = [
            {
                "origin": 0,
                "destination": 1,
                "route_coords": route,
                "leg_deviations_km": [1.0, 2.0, 1.5, 3.0],
            }
        ]
        # Leg that's on the route
        leg_lats = np.array([55.0, 55.5, 56.0])
        leg_lons = np.array([11.0, 11.5, 12.0])
        result = score_route_deviation(corridors, 0, 1, leg_lats, leg_lons)
        assert result["mean_deviation_km"] < 1.0


class TestScorePattern:
    def test_score_pattern_activity(self):
        times = pd.date_range("2024-01-01", periods=100, freq="3h")
        rng = np.random.default_rng(42)
        cc = pd.DataFrame({
            "h3_cell": ["cell_0"] * 100,
            "timestamp": times,
            "entity_count": rng.poisson(5, 100),
        })
        # Query a window at the end
        result = score_pattern(
            cell_counts_df=cc,
            window_start="2024-01-12",
            window_end="2024-01-13",
            measure="activity",
        )
        assert "percentile" in result
        assert 0 <= result["percentile"] <= 100

    def test_score_pattern_unknown_measure(self):
        result = score_pattern(measure="unknown")
        assert "error" in result
