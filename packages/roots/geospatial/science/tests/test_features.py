"""Tests for fangorn.roots.geospatial.science.features."""

import numpy as np
import pandas as pd
import pytest

from fangorn.roots.geospatial.science.features import (
    dwell_features,
    h3_features,
    kinematic_features,
    rolling_stats,
    temporal_features,
)


@pytest.fixture
def sample_df():
    n = 20
    return pd.DataFrame({
        "timestamp": pd.date_range("2024-01-01", periods=n, freq="1h"),
        "latitude": np.linspace(30.0, 30.1, n),
        "longitude": np.linspace(-90.0, -89.9, n),
        "entity_id": ["ship_1"] * n,
        "speed_kph": np.random.default_rng(42).uniform(5, 15, n),
    })


class TestTemporalFeatures:
    def test_adds_columns(self, sample_df):
        result = temporal_features(sample_df)
        assert "hour_of_day" in result.columns
        assert "day_of_week" in result.columns
        assert "is_weekend" in result.columns
        assert "hour_sin" in result.columns
        assert "hour_cos" in result.columns

    def test_cyclical_encoding_bounds(self, sample_df):
        result = temporal_features(sample_df)
        assert result["hour_sin"].between(-1, 1).all()
        assert result["hour_cos"].between(-1, 1).all()


class TestH3Features:
    def test_adds_columns(self, sample_df):
        result = h3_features(sample_df, resolutions=[5, 7])
        assert "h3_res5" in result.columns
        assert "h3_res7" in result.columns

    def test_same_area_same_coarse_cell(self):
        df = pd.DataFrame({
            "latitude": [30.0, 30.001],
            "longitude": [-90.0, -90.001],
        })
        result = h3_features(df, resolutions=[3])
        assert result["h3_res3"].iloc[0] == result["h3_res3"].iloc[1]


class TestKinematicFeatures:
    def test_adds_columns(self, sample_df):
        result = kinematic_features(sample_df)
        assert "speed_kph" in result.columns
        assert "bearing_deg" in result.columns

    def test_first_row_zeros(self, sample_df):
        result = kinematic_features(sample_df)
        assert result["speed_kph"].iloc[0] == 0.0


class TestDwellFeatures:
    def test_stationary_detection(self):
        df = pd.DataFrame({
            "entity_id": ["A"] * 10,
            "timestamp": pd.date_range("2024-01-01", periods=10, freq="1h"),
            "speed_kph": [0.1] * 5 + [10.0] * 5,
        })
        result = dwell_features(df)
        assert result["is_stationary"].sum() == 5
        assert result["dwell_hours"].iloc[4] > 0
        assert result["dwell_hours"].iloc[9] == 0


class TestRollingStats:
    def test_adds_columns(self, sample_df):
        result = rolling_stats(sample_df, "speed_kph", windows=[3, 5])
        assert "speed_kph_roll3_mean" in result.columns
        assert "speed_kph_roll5_std" in result.columns

    def test_mean_convergence(self):
        df = pd.DataFrame({
            "timestamp": pd.date_range("2024-01-01", periods=10, freq="1h"),
            "value": [10.0] * 10,
        })
        result = rolling_stats(df, "value", windows=[3])
        assert all(result["value_roll3_mean"] == 10.0)
