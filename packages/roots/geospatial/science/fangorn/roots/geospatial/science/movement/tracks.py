"""Track segmentation and summarization from raw observations."""

from __future__ import annotations

import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science.schema import parse_timestamps, resolve_col
from fangorn.roots.geospatial.science.spatial.geo import bearing, haversine


def segment_tracks(
    df: pd.DataFrame,
    gap_hours: float = 6.0,
    min_points: int = 5,
    entity_id_col: str = "CRAFT_ID",
    time_col: str = "TIMESTAMP",
) -> pd.DataFrame:
    """Segment observations into discrete entity tracks by time gaps.

    Args:
        df: DataFrame with entity_id and timestamp columns.
        gap_hours: Max hours between pings before splitting into new track.
        min_points: Minimum pings per track (shorter tracks are dropped).
        entity_id_col: Entity identifier column.
        time_col: Timestamp column.

    Returns:
        Copy of df with added track_id column, short tracks dropped.
    """
    entity_id_col = resolve_col(df, entity_id_col)
    time_col = resolve_col(df, time_col)
    df = df.copy()
    df[time_col] = parse_timestamps(df[time_col])
    df = df.sort_values([entity_id_col, time_col]).reset_index(drop=True)

    dt = df[time_col].diff()
    entity_change = df[entity_id_col] != df[entity_id_col].shift()
    gap = dt > pd.Timedelta(hours=gap_hours)

    df["track_id"] = (entity_change | gap).to_numpy(dtype=bool, na_value=True).cumsum()

    counts = df.groupby("track_id")["track_id"].transform("count")
    df = df[counts >= min_points].reset_index(drop=True)

    if len(df):
        codes, _ = pd.factorize(df["track_id"], sort=True)
        df["track_id"] = codes

    return df


def track_summary(
    tracks_df: pd.DataFrame,
    entity_id_col: str = "CRAFT_ID",
    time_col: str = "TIMESTAMP",
    speed_col: str = "SPEED",
    lat_col: str = "LAT",
    lon_col: str = "LON",
) -> pd.DataFrame:
    """Per-track summary statistics.

    Returns:
        DataFrame indexed by track_id with duration, n_points, mean_speed, etc.
    """
    entity_id_col = resolve_col(tracks_df, entity_id_col)
    time_col = resolve_col(tracks_df, time_col)
    # speed is optional — only summarized when the column exists (guarded below).
    speed_col = resolve_col(tracks_df, speed_col, required=False)
    lat_col = resolve_col(tracks_df, lat_col)
    lon_col = resolve_col(tracks_df, lon_col)

    g = tracks_df.groupby("track_id")
    summary = pd.DataFrame({
        "entity_id": g[entity_id_col].first(),
        "start_time": g[time_col].min(),
        "end_time": g[time_col].max(),
        "n_points": g[time_col].count(),
        "start_lat": g[lat_col].first(),
        "start_lon": g[lon_col].first(),
        "end_lat": g[lat_col].last(),
        "end_lon": g[lon_col].last(),
    })
    if speed_col in tracks_df.columns:
        summary["mean_speed"] = g[speed_col].mean()
    summary["duration_hours"] = (
        summary["end_time"] - summary["start_time"]
    ).dt.total_seconds() / 3600
    return summary


def compute_kinematics(
    df: pd.DataFrame,
    lat_col: str = "LAT",
    lon_col: str = "LON",
    time_col: str = "TIMESTAMP",
) -> pd.DataFrame:
    """Derive speed (km/h) and bearing (degrees) from position and time.

    Args:
        df: DataFrame sorted by time with lat/lon/timestamp.
        lat_col, lon_col, time_col: Column names.

    Returns:
        DataFrame with added speed_kph and bearing_deg columns.
    """
    lat_col = resolve_col(df, lat_col)
    lon_col = resolve_col(df, lon_col)
    time_col = resolve_col(df, time_col)
    df = df.copy()
    df[time_col] = parse_timestamps(df[time_col])

    lats = df[lat_col].values
    lons = df[lon_col].values
    times = df[time_col].values

    dist_km = np.empty(len(df))
    dist_km[0] = 0.0
    dist_km[1:] = haversine(lats[:-1], lons[:-1], lats[1:], lons[1:])

    dt_hours = np.empty(len(df))
    dt_hours[0] = 0.0
    dt_hours[1:] = (np.diff(times).astype("timedelta64[s]").astype(float)) / 3600

    brg = np.empty(len(df))
    brg[0] = 0.0
    brg[1:] = bearing(lats[:-1], lons[:-1], lats[1:], lons[1:])

    with np.errstate(divide="ignore", invalid="ignore"):
        speed = np.where(dt_hours > 0, dist_km / dt_hours, 0.0)

    df["speed_kph"] = speed
    df["bearing_deg"] = brg
    return df
