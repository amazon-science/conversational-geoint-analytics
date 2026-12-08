"""Visit extraction — tag track pings with hotspot membership."""

from __future__ import annotations

import numpy as np
import pandas as pd
from matplotlib.path import Path

from fangorn.roots.geospatial.science.schema import parse_timestamps, resolve_col


def tag_visits(
    tracks_df: pd.DataFrame,
    hotspots: list[dict],
    min_pings: int = 2,
    entity_id_col: str = "CRAFT_ID",
    time_col: str = "TIMESTAMP",
    lat_col: str = "LAT",
    lon_col: str = "LON",
) -> pd.DataFrame:
    """Tag pings with hotspot membership and extract visits.

    Each track's first and last hotspot touch (origin/destination) are always
    preserved even if they have fewer than ``min_pings``. Vessels transiting
    between ports without dwelling register only a single ping at each endpoint;
    dropping those would leave the track with fewer than two visits and no OD leg
    for corridor extraction. Sub-threshold touches in the *middle* of a track are
    still filtered as noise.

    Args:
        tracks_df: Output of segment_tracks (must have track_id).
        hotspots: Hotspot dicts with "boundary" key (list of (lat, lon) tuples).
        min_pings: Minimum pings to count as a visit.
        entity_id_col, time_col, lat_col, lon_col: Column names.

    Returns:
        DataFrame with one row per visit: track_id, entity_id,
        hotspot_index, entry_time, exit_time, dwell_hours, n_pings, visit_order.
    """
    time_col = resolve_col(tracks_df, time_col)
    lat_col = resolve_col(tracks_df, lat_col)
    lon_col = resolve_col(tracks_df, lon_col)
    entity_id_col = resolve_col(tracks_df, entity_id_col)
    df = tracks_df.copy()
    df[time_col] = parse_timestamps(df[time_col])
    pts = np.column_stack([df[lat_col].values, df[lon_col].values])

    # Assign each ping to a hotspot (-1 = none)
    hs_id = np.full(len(df), -1, dtype=np.int32)
    for i, hs in enumerate(hotspots):
        boundary = hs.get("boundary", [])
        if len(boundary) < 3:
            continue
        mask = Path(boundary).contains_points(pts)
        hs_id[mask & (hs_id == -1)] = i

    df["_hs_id"] = hs_id

    # Visit boundaries (change in hotspot assignment or track)
    visit_start = (df["_hs_id"] != df["_hs_id"].shift()) | (
        df["track_id"] != df["track_id"].shift()
    )
    df["_vg"] = visit_start.to_numpy(dtype=bool, na_value=True).cumsum()

    inside = df[df["_hs_id"] >= 0]
    if inside.empty:
        return _empty()

    g = inside.groupby("_vg")
    visits = pd.DataFrame({
        "track_id": g["track_id"].first(),
        "entity_id": g[entity_id_col].first(),
        "hotspot_index": g["_hs_id"].first(),
        "entry_time": g[time_col].min(),
        "exit_time": g[time_col].max(),
        "n_pings": g[time_col].count(),
    })

    # Keep visits meeting the ping threshold, plus each track's first/last touch.
    visits = visits.sort_values(["track_id", "entry_time"])
    order_in_track = visits.groupby("track_id").cumcount()
    order_from_end = visits.groupby("track_id").cumcount(ascending=False)
    is_endpoint = (order_in_track == 0) | (order_from_end == 0)
    visits = visits[(visits["n_pings"] >= min_pings) | is_endpoint].reset_index(
        drop=True
    )
    if visits.empty:
        return _empty()

    visits["dwell_hours"] = (
        visits["exit_time"] - visits["entry_time"]
    ).dt.total_seconds() / 3600
    visits = visits.sort_values(["track_id", "entry_time"]).reset_index(drop=True)
    visits["visit_order"] = visits.groupby("track_id").cumcount()

    return visits[
        [
            "track_id",
            "entity_id",
            "hotspot_index",
            "entry_time",
            "exit_time",
            "dwell_hours",
            "n_pings",
            "visit_order",
        ]
    ]


def visit_sequences(visits_df: pd.DataFrame) -> pd.DataFrame:
    """Ordered hotspot visit sequences per track."""
    if visits_df.empty:
        return pd.DataFrame(
            columns=["track_id", "entity_id", "sequence_idx", "n_visits"]
        )

    g = visits_df.sort_values("visit_order").groupby("track_id")
    seqs = pd.DataFrame({
        "entity_id": g["entity_id"].first(),
        "sequence_idx": g["hotspot_index"].apply(list),
    })
    seqs["n_visits"] = seqs["sequence_idx"].apply(len)
    return seqs.reset_index()


def _empty():
    return pd.DataFrame(
        columns=[
            "track_id",
            "entity_id",
            "hotspot_index",
            "entry_time",
            "exit_time",
            "dwell_hours",
            "n_pings",
            "visit_order",
        ]
    )
