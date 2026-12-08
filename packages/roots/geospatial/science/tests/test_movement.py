"""Tests for fangorn.roots.geospatial.science.movement subpackage."""

import numpy as np
import pandas as pd
import pytest

from fangorn.roots.geospatial.science.movement import (
    compute_kinematics,
    dwell_profile,
    extract_corridors,
    segment_tracks,
    tag_visits,
    track_summary,
    visit_sequences,
)


@pytest.fixture
def track_data():
    """Two entities, each with a gap creating 2 tracks per entity."""
    rng = np.random.default_rng(42)
    times_a1 = pd.date_range("2024-01-01", periods=10, freq="1h")
    times_a2 = pd.date_range("2024-01-03", periods=10, freq="1h")  # 2-day gap
    times_b1 = pd.date_range("2024-01-01 06:00", periods=10, freq="1h")

    n = 30
    return pd.DataFrame({
        "CRAFT_ID": ["A"] * 20 + ["B"] * 10,
        "TIMESTAMP": list(times_a1) + list(times_a2) + list(times_b1),
        "LAT": rng.normal(55.0, 0.01, n),
        "LON": rng.normal(11.0, 0.01, n),
        "SPEED": rng.normal(10, 2, n),
        "COURSE": rng.uniform(0, 360, n),
    })


class TestTracks:
    def test_segment_tracks(self, track_data):
        result = segment_tracks(track_data, gap_hours=6.0, min_points=5)
        assert "track_id" in result.columns
        # Entity A has a 2-day gap → 2 tracks, entity B has 1 track
        track_ids = result["track_id"].unique()
        assert len(track_ids) == 3

    def test_segment_tracks_min_points_filter(self, track_data):
        result = segment_tracks(track_data, gap_hours=6.0, min_points=15)
        # Only tracks with >= 15 points survive (none in this data)
        assert len(result) == 0

    def test_segment_tracks_mixed_precision_iso_timestamps(self):
        """Timestamps with inconsistent fractional-second precision must parse.

        Real AIS/SQL-derived data mixes ``...T00:00:00.999999999`` (nanoseconds)
        with bare ``...T01:30:00`` rows. pandas infers the format from the first
        row, so an un-hinted ``to_datetime`` locks onto ``%...%S.%f`` and then
        raises on the first row without a fractional part. segment_tracks must
        tolerate the mix instead of failing mid-pipeline.
        """
        df = pd.DataFrame({
            "CRAFT_ID": ["v1"] * 6,
            "timestamp": [
                "2024-01-01T00:00:00.999999999",
                "2024-01-01T00:30:00.5",
                "2024-01-01T01:00:00.1",
                "2024-01-01T01:30:00",
                "2024-01-01T02:00:00",
                "2024-01-01T02:30:00",
            ],
            "LAT": [1.0] * 6,
            "LON": [2.0] * 6,
        })
        result = segment_tracks(df, gap_hours=6.0, min_points=5, time_col="timestamp")
        # All 6 pings are one continuous track (no gap > 6h).
        assert len(result) == 6
        assert result["track_id"].nunique() == 1

    def test_track_summary(self, track_data):
        tracks = segment_tracks(track_data, gap_hours=6.0, min_points=5)
        summary = track_summary(tracks)
        assert "duration_hours" in summary.columns
        assert "n_points" in summary.columns
        assert len(summary) == 3

    def test_compute_kinematics(self, track_data):
        result = compute_kinematics(track_data)
        assert "speed_kph" in result.columns
        assert "bearing_deg" in result.columns
        assert result["speed_kph"].iloc[0] == 0.0  # First point has no predecessor


class TestVisits:
    def test_tag_visits(self):
        # Create tracks that pass through two hotspot polygons
        times = pd.date_range("2024-01-01", periods=20, freq="30min")
        df = pd.DataFrame({
            "CRAFT_ID": ["A"] * 20,
            "TIMESTAMP": times,
            "LAT": [55.0] * 5 + [55.5] * 5 + [56.0] * 5 + [55.0] * 5,
            "LON": [11.0] * 5 + [11.5] * 5 + [12.0] * 5 + [11.0] * 5,
            "track_id": [0] * 20,
        })
        hotspots = [
            {"boundary": [(54.9, 10.9), (54.9, 11.1), (55.1, 11.1), (55.1, 10.9)]},
            {"boundary": [(55.9, 11.9), (55.9, 12.1), (56.1, 12.1), (56.1, 11.9)]},
        ]
        visits = tag_visits(df, hotspots, min_pings=2)
        assert len(visits) >= 2  # Should detect visits to at least both hotspots
        assert "dwell_hours" in visits.columns
        assert "visit_order" in visits.columns

    def test_transit_endpoints_preserved_without_dwell(self):
        """A vessel transiting between two ports pings once at each endpoint.

        Regression for #473: with min_pings=2 those single-ping endpoint touches
        were dropped, leaving the track with fewer than two visits and no OD leg.
        The first and last hotspot touches of a track are its origin/destination
        and must survive the ping filter even when the vessel does not dwell.
        """
        # 6 pings: 1 at port A (origin), 4 in transit (no hotspot), 1 at port B.
        times = pd.date_range("2024-01-01", periods=6, freq="1h")
        df = pd.DataFrame({
            "CRAFT_ID": ["transit_v0"] * 6,
            "TIMESTAMP": times,
            "LAT": [55.0, 55.2, 55.4, 55.6, 55.8, 56.0],
            "LON": [11.0, 11.2, 11.4, 11.6, 11.8, 12.0],
            "track_id": [0] * 6,
        })
        hotspots = [
            {"boundary": [(54.9, 10.9), (54.9, 11.1), (55.1, 11.1), (55.1, 10.9)]},
            {"boundary": [(55.9, 11.9), (55.9, 12.1), (56.1, 12.1), (56.1, 11.9)]},
        ]
        visits = tag_visits(df, hotspots, min_pings=2)

        # Both endpoints registered as visits despite only one ping each.
        assert len(visits) == 2
        assert list(visits.sort_values("visit_order")["hotspot_index"]) == [0, 1]
        assert list(visits["n_pings"]) == [1, 1]

    def test_midtrack_subthreshold_touch_still_filtered(self):
        """Endpoint preservation must not resurrect mid-track noise clips."""
        # A(3 pings) → B(1 ping, mid-track noise) → C(3 pings). B should drop.
        times = pd.date_range("2024-01-01", periods=7, freq="1h")
        df = pd.DataFrame({
            "CRAFT_ID": ["v0"] * 7,
            "TIMESTAMP": times,
            "LAT": [55.0, 55.0, 55.0, 55.5, 56.0, 56.0, 56.0],
            "LON": [11.0, 11.0, 11.0, 11.5, 12.0, 12.0, 12.0],
            "track_id": [0] * 7,
        })
        hotspots = [
            {"boundary": [(54.9, 10.9), (54.9, 11.1), (55.1, 11.1), (55.1, 10.9)]},
            {"boundary": [(55.4, 11.4), (55.4, 11.6), (55.6, 11.6), (55.6, 11.4)]},
            {"boundary": [(55.9, 11.9), (55.9, 12.1), (56.1, 12.1), (56.1, 11.9)]},
        ]
        visits = tag_visits(df, hotspots, min_pings=2)

        # Only the two endpoint hotspots survive; the 1-ping middle touch is noise.
        assert list(visits.sort_values("visit_order")["hotspot_index"]) == [0, 2]

    def test_visit_sequences(self):
        visits = pd.DataFrame({
            "track_id": [0, 0, 0, 1],
            "entity_id": ["A", "A", "A", "B"],
            "hotspot_index": [0, 1, 0, 1],
            "visit_order": [0, 1, 2, 0],
            "entry_time": pd.date_range("2024-01-01", periods=4, freq="6h"),
            "exit_time": pd.date_range("2024-01-01 01:00", periods=4, freq="6h"),
            "dwell_hours": [1.0, 2.0, 1.5, 3.0],
            "n_pings": [5, 8, 4, 10],
        })
        seqs = visit_sequences(visits)
        assert len(seqs) == 2
        assert seqs.iloc[0]["n_visits"] == 3


class TestCorridors:
    def test_extract_corridors_minimum(self):
        # 2 entities traveling from hotspot 0 to hotspot 1
        times = pd.date_range("2024-01-01", periods=10, freq="30min")
        tracks = pd.DataFrame({
            "CRAFT_ID": ["A"] * 10 + ["B"] * 10,
            "TIMESTAMP": list(times) + list(times + pd.Timedelta(hours=1)),
            "LAT": list(np.linspace(55.0, 56.0, 10)) * 2,
            "LON": list(np.linspace(11.0, 12.0, 10)) * 2,
            "SPEED": [10.0] * 20,
            "COURSE": [45.0] * 20,
            "track_id": [0] * 10 + [1] * 10,
        })
        visits = pd.DataFrame({
            "track_id": [0, 0, 1, 1],
            "entity_id": ["A", "A", "B", "B"],
            "hotspot_index": [0, 1, 0, 1],
            "entry_time": [
                times[0],
                times[8],
                times[0] + pd.Timedelta(hours=1),
                times[8] + pd.Timedelta(hours=1),
            ],
            "exit_time": [
                times[1],
                times[9],
                times[1] + pd.Timedelta(hours=1),
                times[9] + pd.Timedelta(hours=1),
            ],
            "dwell_hours": [0.5, 0.5, 0.5, 0.5],
            "n_pings": [2, 2, 2, 2],
            "visit_order": [0, 1, 0, 1],
        })
        corridors = extract_corridors(tracks, visits, min_vessels=2)
        assert len(corridors) >= 1
        assert corridors[0]["vessel_count"] >= 2
        assert corridors[0]["route_coords"]


class TestDwell:
    def test_dwell_profile_basic(self):
        rng = np.random.default_rng(42)
        dwell = rng.lognormal(mean=1.0, sigma=0.5, size=50)
        profile = dwell_profile(dwell)
        assert profile is not None
        assert profile["n_samples"] == 50
        assert profile["median_hours"] > 0
        assert "modes" in profile

    def test_dwell_profile_insufficient_data(self):
        profile = dwell_profile(np.array([1.0, 2.0, 3.0]), min_samples=10)
        assert profile is None
