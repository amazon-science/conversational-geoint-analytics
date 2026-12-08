"""Data preparation for trajectory prediction.

Resamples irregular AIS tracks to uniform time intervals, then extracts
state→next-position transition pairs for use with TransitionTable.

The resampling step is critical: the transition table assumes each step
represents a fixed time duration (step_offset × sampling_interval). Without
regular sampling, step_offset=6 could mean 6 hours or 30 hours depending
on reporting frequency.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science.schema import parse_timestamps, resolve_cols

# Default bounds for auto-detected interval
MIN_INTERVAL_MIN = 5.0
MAX_INTERVAL_MIN = 120.0


def to_naive_utc(timestamps: pd.Series, time_col: str) -> pd.Series:
    """Parse a timestamp column to timezone-naive UTC datetimes.

    Resampling builds a ``DatetimeIndex`` from these values and unions it with a
    generated ``date_range``. A tz-aware source produces a *mismatched* pair —
    ``Series.values`` silently strips the tz while ``Timestamp.ceil()`` preserves
    it — and the union of a tz-naive and a tz-aware index degrades to ``object``
    dtype, which ``interpolate(method="time")`` rejects. Rather than thread the
    timezone through every index construction, normalise once here.

    Timezone-aware input is converted to UTC; naive input is assumed to already
    be UTC. Either way the result is naive, so downstream index arithmetic has a
    single convention. Mixed aware/naive input is also handled, instead of
    raising "Cannot compare tz-naive and tz-aware timestamps".

    Args:
        timestamps: Timestamp values — datetime64 (aware or naive), Python
            datetimes, or parseable strings.
        time_col: Column name, used only for the error message. Required: a
            default would put a wrong column name in the one message whose
            job is to name the right one.

    Returns:
        Series of tz-naive UTC ``datetime64`` values.

    Raises:
        ValueError: If the values cannot be parsed as timestamps.
    """
    try:
        # ISO8601 parsing, so mixed fractional-second precision does not lock
        # onto the first row's format.
        parsed = parse_timestamps(timestamps)
    except (ValueError, TypeError) as first_error:
        # Mixed aware/naive input: reconcile by reading naive values as UTC.
        try:
            parsed = pd.to_datetime(timestamps, utc=True)
        except (ValueError, TypeError):
            raise ValueError(
                f"Column {time_col!r} could not be parsed as timestamps: "
                f"{first_error}. Expected datetime values or parseable date "
                f"strings; got dtype "
                f"{getattr(timestamps, 'dtype', type(timestamps).__name__)!r}."
            ) from first_error

    tz = getattr(getattr(parsed, "dt", None), "tz", None)
    if tz is not None:
        # tz-aware: convert to UTC, then drop the tz.
        return parsed.dt.tz_convert("UTC").dt.tz_localize(None)
    if parsed.dtype == object:
        # An object column parses but will not index reliably.
        return pd.to_datetime(parsed, utc=True).dt.tz_localize(None)
    # Already tz-naive datetime64 — assumed UTC.
    return parsed


def prepare_track_times(timestamps: pd.Series) -> tuple[np.ndarray, pd.Series]:
    """Parse timestamps and extract fractional hour-of-day.

    Args:
        timestamps: Series of timestamp values (strings or datetime64).

    Returns:
        (hours, parsed) where hours is a float array of fractional hour-of-day
        (0.0–24.0) and parsed is the datetime64 Series.
    """
    parsed = parse_timestamps(timestamps)
    hours = (parsed.dt.hour + parsed.dt.minute / 60.0).values.astype(float)
    return hours, parsed


def select_eval_indices(
    timestamps: pd.Series,
    max_idx: int,
    interval_hours: float | None = None,
    fallback_spacing: int = 5,
) -> list[int]:
    """Select evaluation indices along a track at regular time intervals.

    When ``interval_hours`` is provided, places eval points at evenly-spaced
    times and maps each to the nearest observation index. Falls back to
    index-based spacing when ``interval_hours`` is None.

    Args:
        timestamps: Parsed datetime64 Series for the track (must be sorted).
        max_idx: Maximum valid evaluation index (inclusive). Typically
            ``n_obs - (n_steps * step_offset) - 1``.
        interval_hours: Time interval between eval points. If None, uses
            fallback_spacing.
        fallback_spacing: Index stride when interval_hours is None.

    Returns:
        Sorted, deduplicated list of evaluation indices in [0, max_idx].
    """
    if max_idx < 0:
        return []

    if interval_hours is not None:
        interval = pd.Timedelta(hours=interval_hours)
        eval_times = pd.date_range(
            timestamps.iloc[0], timestamps.iloc[max_idx], freq=interval
        )
        time_values = timestamps.values
        eval_indices: list[int] = []
        for et in eval_times:
            idx = int(np.searchsorted(time_values, et.to_numpy()))
            idx = min(idx, max_idx)
            eval_indices.append(idx)
        return sorted(set(eval_indices))

    return list(range(0, max_idx + 1, fallback_spacing))


def detect_sampling_interval(
    df: pd.DataFrame,
    entity_id_col: str = "CRAFT_ID",
    time_col: str = "TIMESTAMP",
) -> float:
    """Auto-detect the natural sampling interval from observation gaps.

    Computes the median gap per entity, then takes the median across entities,
    and rounds to the nearest 5 minutes. Clamped to [5, 120] minutes.

    Returns:
        Sampling interval in minutes.
    """
    cols = resolve_cols(df, {"entity_id_col": entity_id_col, "time_col": time_col})
    entity_id_col, time_col = cols["entity_id_col"], cols["time_col"]
    df = df.copy()
    df[time_col] = parse_timestamps(df[time_col])
    median_gaps = (
        df
        .sort_values([entity_id_col, time_col])
        .groupby(entity_id_col)[time_col]
        .apply(lambda s: s.diff().median())
    )
    overall_median = median_gaps.median()
    interval_min = round(overall_median.total_seconds() / 60 / 5) * 5.0
    return float(max(MIN_INTERVAL_MIN, min(interval_min, MAX_INTERVAL_MIN)))


def _resample_track(
    group: pd.DataFrame,
    time_col: str,
    lat_col: str,
    lon_col: str,
    speed_col: str,
    bearing_col: str,
    interval_min: float,
    max_gap_hours: float,
) -> list[pd.DataFrame]:
    """Resample a single entity's track to regular time intervals.

    Splits at gaps > max_gap_hours, interpolates linearly in time for lat/lon/speed,
    and circularly for bearing (COG). Never extrapolates: the output grid runs from the
    first interval boundary at or after a segment starts to the last at or before it ends.

    Returns list of resampled segment DataFrames (one per continuous segment).
    """
    group = group.sort_values(time_col).reset_index(drop=True)
    # One timezone convention for both indexes; see to_naive_utc.
    times = to_naive_utc(group[time_col], time_col)

    # Split at large gaps
    gaps = times.diff()
    gap_threshold = pd.Timedelta(hours=max_gap_hours)
    split_points = [0] + list(gaps[gaps > gap_threshold].index) + [len(group)]

    segments = []
    for seg_start, seg_end in zip(split_points[:-1], split_points[1:]):
        seg = group.iloc[seg_start:seg_end]
        seg_times = times.iloc[seg_start:seg_end]
        if len(seg) < 2:
            continue

        t_start = seg_times.iloc[0].ceil(f"{int(interval_min)}min")
        t_end = seg_times.iloc[-1].floor(f"{int(interval_min)}min")
        if t_start >= t_end:
            continue

        new_index = pd.date_range(t_start, t_end, freq=f"{int(interval_min)}min")
        if len(new_index) < 2:
            continue

        # np.interp on integer nanoseconds: same linear-in-time result as pandas
        # interpolate, without a union index and a Series per column per segment.
        x = seg_times.to_numpy().astype("datetime64[ns]").astype("int64")
        keep = np.concatenate(([True], np.diff(x) != 0))  # duplicate stamps, keep first
        x = x[keep]
        if len(x) < 2:
            continue
        xi = new_index.to_numpy().astype("datetime64[ns]").astype("int64")

        columns = {
            col: np.interp(xi, x, seg[col].to_numpy()[keep])
            for col in (lat_col, lon_col, speed_col)
        }
        # Course is circular, so interpolate its sine and cosine and recombine.
        cog_rad = np.deg2rad(seg[bearing_col].to_numpy()[keep])
        sin_i = np.interp(xi, x, np.sin(cog_rad))
        cos_i = np.interp(xi, x, np.cos(cog_rad))
        columns[bearing_col] = np.rad2deg(np.arctan2(sin_i, cos_i)) % 360
        resampled = pd.DataFrame(columns, index=new_index)

        resampled[time_col] = new_index
        segments.append(resampled)

    return segments


def extract_transitions(
    df: pd.DataFrame,
    step_offset: int = 6,
    sampling_interval_min: float | None = None,
    max_gap_hours: float = 2.0,
    max_transitions: int | None = 150_000,
    entity_id_col: str = "CRAFT_ID",
    time_col: str = "TIMESTAMP",
    lat_col: str = "LAT",
    lon_col: str = "LON",
    speed_col: str = "SPEED",
    bearing_col: str = "COURSE",
    seed: int = 42,
) -> dict[str, np.ndarray]:
    """Extract state→next-position transition pairs from track data.

    First resamples all tracks to uniform time intervals, then pairs each
    observation with the one step_offset positions later. This guarantees
    each transition represents exactly:
        step_offset × sampling_interval_min minutes of real time.

    Args:
        df: DataFrame with entity tracks.
        step_offset: Number of resampled observations between current and
            next position. Default 6.
        sampling_interval_min: Resample interval in minutes. If None,
            auto-detected from median observation gaps in the data.
        max_gap_hours: Maximum time gap before splitting a track. Gaps
            larger than this indicate separate voyages (no interpolation).
        max_transitions: Cap on total transitions (subsampled if exceeded).
        entity_id_col: Entity identifier column.
        time_col: Timestamp column.
        lat_col: Latitude column.
        lon_col: Longitude column.
        speed_col: Speed column (knots).
        bearing_col: Bearing/course column (degrees).
        seed: Random seed for subsampling.

    Returns:
        Dict with arrays: curr_lat, curr_lon, curr_sog, curr_cog, curr_hour,
        curr_dow, next_lat, next_lon. Also includes metadata key
        '_sampling_interval_min' with the interval used.
    """
    cols = resolve_cols(
        df,
        {
            "entity_id_col": entity_id_col,
            "time_col": time_col,
            "lat_col": lat_col,
            "lon_col": lon_col,
            "speed_col": speed_col,
            "bearing_col": bearing_col,
        },
    )
    entity_id_col, time_col = cols["entity_id_col"], cols["time_col"]
    lat_col, lon_col = cols["lat_col"], cols["lon_col"]
    speed_col, bearing_col = cols["speed_col"], cols["bearing_col"]
    df = df.copy()
    # Normalise once so every downstream consumer sees one convention.
    df[time_col] = to_naive_utc(df[time_col], time_col)
    df = df.sort_values([entity_id_col, time_col]).reset_index(drop=True)

    if sampling_interval_min is None:
        sampling_interval_min = detect_sampling_interval(df, entity_id_col, time_col)

    curr_lat, curr_lon = [], []
    curr_sog, curr_cog = [], []
    curr_hour, curr_dow = [], []
    next_lat, next_lon = [], []

    for _, group in df.groupby(entity_id_col):
        segments = _resample_track(
            group,
            time_col,
            lat_col,
            lon_col,
            speed_col,
            bearing_col,
            interval_min=sampling_interval_min,
            max_gap_hours=max_gap_hours,
        )

        for segment in segments:
            if len(segment) <= step_offset:
                continue

            lats = segment[lat_col].values
            lons = segment[lon_col].values
            speeds = segment[speed_col].values
            bearings = segment[bearing_col].values
            times = parse_timestamps(segment[time_col])
            hours = (times.dt.hour + times.dt.minute / 60.0).values
            dows = times.dt.dayofweek.astype(float).values

            n = len(segment)
            for i in range(n - step_offset):
                curr_lat.append(lats[i])
                curr_lon.append(lons[i])
                curr_sog.append(speeds[i])
                curr_cog.append(bearings[i])
                curr_hour.append(hours[i])
                curr_dow.append(dows[i])
                next_lat.append(lats[i + step_offset])
                next_lon.append(lons[i + step_offset])

    result = {
        "curr_lat": np.array(curr_lat),
        "curr_lon": np.array(curr_lon),
        "curr_sog": np.array(curr_sog),
        "curr_cog": np.array(curr_cog),
        "curr_hour": np.array(curr_hour),
        "curr_dow": np.array(curr_dow),
        "next_lat": np.array(next_lat),
        "next_lon": np.array(next_lon),
        "_sampling_interval_min": sampling_interval_min,
    }

    n_total = len(result["curr_lat"])
    if max_transitions and n_total > max_transitions:
        rng = np.random.default_rng(seed)
        idx = rng.choice(n_total, max_transitions, replace=False)
        result = {
            k: (v[idx] if isinstance(v, np.ndarray) else v) for k, v in result.items()
        }

    return result
