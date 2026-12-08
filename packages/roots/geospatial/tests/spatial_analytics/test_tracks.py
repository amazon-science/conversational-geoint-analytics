"""Tests for track analysis services."""

import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science.movement.tracks import (
    segment_tracks,
    track_summary,
)


def _make_track_df(n_entities=3, points_per_entity=20):
    """Create a synthetic observation DataFrame."""
    rng = np.random.default_rng(42)
    records = []
    for i in range(n_entities):
        base_time = pd.Timestamp("2024-01-01") + pd.Timedelta(hours=i * 100)
        for j in range(points_per_entity):
            records.append({
                "entity_id": f"E{i}",
                "timestamp": base_time + pd.Timedelta(minutes=j * 30),
                "latitude": rng.uniform(-1, 1),
                "longitude": rng.uniform(-1, 1),
                "speed": rng.uniform(0, 15),
            })
    return pd.DataFrame(records)


class TestSegmentTracks:
    def test_segments_by_entity(self):
        df = _make_track_df(n_entities=3, points_per_entity=20)
        result = segment_tracks(
            df,
            gap_hours=6.0,
            min_points=5,
            entity_id_col="entity_id",
            time_col="timestamp",
        )

        assert "track_id" in result.columns
        assert result["track_id"].nunique() == 3

    def test_splits_on_gap(self):
        df = _make_track_df(n_entities=1, points_per_entity=20)
        # Insert a large gap in the middle
        df.loc[10:, "timestamp"] = df.loc[10:, "timestamp"] + pd.Timedelta(hours=24)

        result = segment_tracks(
            df,
            gap_hours=6.0,
            min_points=5,
            entity_id_col="entity_id",
            time_col="timestamp",
        )

        assert result["track_id"].nunique() == 2

    def test_drops_short_tracks(self):
        df = _make_track_df(n_entities=1, points_per_entity=3)
        result = segment_tracks(
            df,
            gap_hours=6.0,
            min_points=5,
            entity_id_col="entity_id",
            time_col="timestamp",
        )

        assert len(result) == 0


class TestTrackSummary:
    def test_summary_columns(self):
        df = _make_track_df(n_entities=2, points_per_entity=20)
        tracks = segment_tracks(
            df,
            gap_hours=6.0,
            min_points=5,
            entity_id_col="entity_id",
            time_col="timestamp",
        )
        summary = track_summary(
            tracks,
            entity_id_col="entity_id",
            time_col="timestamp",
            lat_col="latitude",
            lon_col="longitude",
        )

        assert "duration_hours" in summary.columns
        assert "n_points" in summary.columns
        assert len(summary) == tracks["track_id"].nunique()
