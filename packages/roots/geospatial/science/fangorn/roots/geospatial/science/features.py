"""Feature engineering — helpers for building ML feature vectors.

Transform raw geospatial observations into features suitable for
sklearn models. Each function takes a DataFrame and returns it with
additional feature columns.
"""

from __future__ import annotations

import h3
import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science.movement.tracks import compute_kinematics
from fangorn.roots.geospatial.science.schema import parse_timestamps, resolve_cols

__all__ = [
    "dwell_features",
    "h3_features",
    "interaction_features",
    "kinematic_features",
    "rolling_stats",
    "temporal_features",
]


def temporal_features(
    df: pd.DataFrame,
    time_col: str = "timestamp",
) -> pd.DataFrame:
    """Extract temporal features from a timestamp column.

    Args:
        df: Input DataFrame.
        time_col: Timestamp column.

    Returns:
        Copy of df with added columns: hour_of_day, day_of_week,
        is_weekend, month, hour_sin, hour_cos (cyclical encoding).
    """
    df = df.copy()
    ts = parse_timestamps(df[time_col])
    df["hour_of_day"] = ts.dt.hour
    df["day_of_week"] = ts.dt.dayofweek
    df["is_weekend"] = (ts.dt.dayofweek >= 5).astype(int)
    df["month"] = ts.dt.month
    df["hour_sin"] = np.sin(2 * np.pi * ts.dt.hour / 24)
    df["hour_cos"] = np.cos(2 * np.pi * ts.dt.hour / 24)
    return df


def h3_features(
    df: pd.DataFrame,
    lat_col: str = "latitude",
    lon_col: str = "longitude",
    resolutions: list[int] | None = None,
) -> pd.DataFrame:
    """Add H3 cell IDs at multiple resolutions.

    Multi-resolution H3 binning captures both local and regional patterns.

    Args:
        df: Input DataFrame.
        lat_col: Latitude column.
        lon_col: Longitude column.
        resolutions: H3 resolutions to compute. Defaults to [5, 7, 9].

    Returns:
        Copy of df with added h3_res{N} columns.
    """
    if resolutions is None:
        resolutions = [5, 7, 9]

    df = df.copy()
    lats = df[lat_col].values
    lons = df[lon_col].values

    for res in resolutions:
        df[f"h3_res{res}"] = [
            h3.latlng_to_cell(lat, lng, res) for lat, lng in zip(lats, lons)
        ]

    return df


def kinematic_features(
    df: pd.DataFrame,
    lat_col: str = "latitude",
    lon_col: str = "longitude",
    time_col: str = "timestamp",
) -> pd.DataFrame:
    """Compute kinematic features from position time series.

    Args:
        df: DataFrame sorted by time.
        lat_col: Latitude column.
        lon_col: Longitude column.
        time_col: Timestamp column.

    Returns:
        Copy of df with added columns: distance_km, dt_hours, speed_kph,
        bearing_deg, acceleration_kph2, turn_rate_deg_per_hour.
    """
    # Resolve up front: the turn-rate step below indexes ``time_col`` itself,
    # so the caller's spelling must be mapped to the frame's (any case).
    cols = resolve_cols(
        df, {"lat_col": lat_col, "lon_col": lon_col, "time_col": time_col}
    )
    lat_col, lon_col, time_col = cols["lat_col"], cols["lon_col"], cols["time_col"]
    df = compute_kinematics(df, lat_col=lat_col, lon_col=lon_col, time_col=time_col)

    # Add turn rate on top of the base kinematics (not in compute_kinematics
    # since it's a feature-engineering concern, not a pure kinematic quantity).
    dt_hours = df[time_col].diff().dt.total_seconds().values / 3600.0
    brg = df["bearing_deg"].values
    turn = np.zeros(len(df))
    dbearing = np.diff(brg)
    dbearing = (dbearing + 180) % 360 - 180
    with np.errstate(divide="ignore", invalid="ignore"):
        turn[2:] = np.where(dt_hours[2:] > 0, dbearing[1:] / dt_hours[2:], 0)
    df["turn_rate_deg_per_hour"] = turn
    return df


def dwell_features(
    df: pd.DataFrame,
    entity_id_col: str = "entity_id",
    time_col: str = "timestamp",
    threshold_speed: float = 0.5,
    speed_col: str = "speed_kph",
) -> pd.DataFrame:
    """Compute dwell (stationary) duration features per observation.

    Identifies stationary periods and annotates each observation with
    how long the entity has been stopped.

    Args:
        df: DataFrame with entity, time, and speed columns.
        entity_id_col: Entity identifier column.
        time_col: Timestamp column.
        threshold_speed: Speed below which entity is "stopped".
        speed_col: Speed column.

    Returns:
        Copy of df with added columns: is_stationary, dwell_hours
        (cumulative time stopped in current stop event).
    """
    df = df.copy()
    df[time_col] = parse_timestamps(df[time_col])
    df = df.sort_values([entity_id_col, time_col]).reset_index(drop=True)

    df["is_stationary"] = df[speed_col] <= threshold_speed
    df["dwell_hours"] = 0.0

    for _, group in df.groupby(entity_id_col):
        idx = group.index
        stationary = group["is_stationary"].values
        times = group[time_col].values

        dwell = np.zeros(len(group))
        stop_start = None
        for i in range(len(group)):
            if stationary[i]:
                if stop_start is None:
                    stop_start = i
                dwell[i] = (times[i] - times[stop_start]) / np.timedelta64(1, "h")
            else:
                stop_start = None

        df.loc[idx, "dwell_hours"] = dwell

    return df


def interaction_features(
    df_a: pd.DataFrame,
    df_b: pd.DataFrame,
    time_col: str = "timestamp",
    h3_col: str = "h3_cell",
    time_window_hours: float = 1.0,
) -> pd.DataFrame:
    """Count co-occurrences between two datasets per cell per time window.

    Args:
        df_a: Primary dataset (features are added to this).
        df_b: Secondary dataset to check for co-occurrence.
        time_col: Timestamp column (must exist in both).
        h3_col: H3 cell column (must exist in both).
        time_window_hours: Time window for co-occurrence counting.

    Returns:
        Copy of df_a with added cooccurrence_count column.
    """
    df_a = df_a.copy()
    df_a[time_col] = parse_timestamps(df_a[time_col])
    df_b = df_b.copy()
    df_b[time_col] = parse_timestamps(df_b[time_col])

    window = pd.Timedelta(hours=time_window_hours)
    counts = np.zeros(len(df_a), dtype=int)

    b_by_cell = df_b.groupby(h3_col)[time_col].apply(list).to_dict()

    for i, row in df_a.iterrows():
        cell = row[h3_col]
        if cell not in b_by_cell:
            continue
        t = row[time_col]
        b_times = parse_timestamps(pd.Series(b_by_cell[cell]))
        counts[i] = int(((b_times - t).abs() <= window).sum())

    df_a["cooccurrence_count"] = counts
    return df_a


def rolling_stats(
    df: pd.DataFrame,
    value_col: str,
    windows: list[int] | None = None,
    time_col: str = "timestamp",
) -> pd.DataFrame:
    """Compute rolling statistics for a value column.

    Args:
        df: DataFrame sorted by time.
        value_col: Column to compute stats for.
        windows: Window sizes (number of observations). Defaults to [3, 6, 12].
        time_col: Timestamp column (for sorting).

    Returns:
        Copy of df with added columns: {value_col}_roll{w}_mean,
        {value_col}_roll{w}_std for each window size.
    """
    if windows is None:
        windows = [3, 6, 12]

    df = df.copy()
    df[time_col] = parse_timestamps(df[time_col])
    df = df.sort_values(time_col).reset_index(drop=True)

    for w in windows:
        df[f"{value_col}_roll{w}_mean"] = df[value_col].rolling(w, min_periods=1).mean()
        df[f"{value_col}_roll{w}_std"] = (
            df[value_col].rolling(w, min_periods=1).std().fillna(0)
        )

    return df
