"""Public functions resolve column names case-insensitively at entry.

``resolve_col`` bridges case differences between the caller's ``*_col``
argument and the frame (Iceberg lowercases, CSVs may uppercase). Functions that
index a column by the caller's raw spelling — even after delegating part of
the work to a function that does resolve — raise a cryptic ``KeyError`` when
the cases differ. Each test passes the default spelling against a frame whose
columns use a different case.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from fangorn.roots.geospatial.science.features import kinematic_features
from fangorn.roots.geospatial.science.prediction.data import (
    detect_sampling_interval,
    extract_transitions,
)
from fangorn.roots.geospatial.science.spatial.correlation import pairwise_cooccurrence


@pytest.fixture
def track() -> pd.DataFrame:
    """One entity, five fixes ten minutes apart, heading due north."""
    times = pd.date_range("2026-01-01", periods=5, freq="10min")
    return pd.DataFrame({
        "craft_id": ["v1"] * 5,
        "timestamp": times,
        "lat": [50.0, 50.01, 50.02, 50.03, 50.04],
        "lon": [0.0] * 5,
        "speed": [5.0] * 5,
        "course": [0.0] * 5,
    })


class TestKinematicFeatures:
    def test_time_col_in_a_different_case_is_resolved(self):
        df = pd.DataFrame({
            "LATITUDE": [0.0, 0.0, 0.0],
            "LONGITUDE": [0.0, 1.0, 2.0],
            "TIMESTAMP": pd.date_range("2026-01-01", periods=3, freq="1h"),
        })

        out = kinematic_features(df)

        assert "turn_rate_deg_per_hour" in out.columns
        # Hand check: 1 degree of longitude on the equator is
        # 6371 km * pi / 180 = 111.195 km, covered in one hour.
        assert out["speed_kph"].iloc[1] == pytest.approx(111.195, abs=1e-3)
        # Due east on both legs: no turn.
        assert out["turn_rate_deg_per_hour"].tolist() == [0.0, 0.0, 0.0]


class TestPairwiseCooccurrence:
    def test_time_col_is_resolved_per_frame(self):
        t0 = pd.Timestamp("2026-01-01T00:00:00")
        df_a = pd.DataFrame({
            "latitude": [10.0],
            "longitude": [20.0],
            "TIMESTAMP": [t0],
        })
        df_b = pd.DataFrame({
            "latitude": [10.0],
            "longitude": [20.0],
            "Timestamp": [t0 + pd.Timedelta(minutes=30)],
        })

        out = pairwise_cooccurrence(df_a, df_b)

        assert len(out) == 1
        assert out["time_diff_seconds"].iloc[0] == 1800.0
        assert {"timestamp_a", "timestamp_b"} <= set(out.columns)


class TestDetectSamplingInterval:
    def test_columns_in_a_different_case_are_resolved(self, track):
        # Ten-minute gaps; the default spellings are CRAFT_ID / TIMESTAMP.
        assert detect_sampling_interval(track) == 10.0


class TestExtractTransitions:
    def test_columns_in_a_different_case_are_resolved(self, track):
        out = extract_transitions(track, step_offset=1, sampling_interval_min=10)

        # Five resampled fixes, one step apart: four transitions.
        assert len(out["curr_lat"]) == 4
        np.testing.assert_allclose(out["curr_lat"], [50.0, 50.01, 50.02, 50.03])
        np.testing.assert_allclose(out["next_lat"], [50.01, 50.02, 50.03, 50.04])
        np.testing.assert_allclose(out["curr_sog"], [5.0] * 4)
