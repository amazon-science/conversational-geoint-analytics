"""The evaluation protocol: turning tracks into comparable prediction problems.

A trajectory-prediction number means nothing without the protocol behind it -- how much
history the predictor saw, how far ahead it predicted, and which tracks qualified. The
defaults here reproduce the reported experiment: 18 observed steps of 10 minutes, a 3-step
horizon of 1 hour each, one window per track anchored at its start, and a track skipped
unless it carries the full 36 observations.

Encoding it here rather than in each script means a metric, a baseline and a plot cannot
disagree about what they measured. :func:`densify_positions` exists for the same reason: an
hourly predictor and a ten-minutely one are not comparable on a full-trajectory metric until
both sit on one grid.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

import pandas as pd

from fangorn.roots.geospatial.science.schema import parse_timestamps, resolve_col
from fangorn.roots.geospatial.science.spatial.geo import interpolate_great_circle

__all__ = [
    "EvaluationWindow",
    "count_evaluation_windows",
    "densify_positions",
    "iter_evaluation_windows",
]

DEFAULT_OBSERVE_STEPS = 18
DEFAULT_STEP_OFFSET = 6
DEFAULT_HORIZON_STEPS = 3


@dataclass
class EvaluationWindow:
    """One prediction problem: a query state, and what actually happened next.

    Attributes:
        group: Identifier of the track this window came from.
        start_index: Row offset of the last observed position within the track.
        lat: Latitude of the last observed position — the prediction origin.
        lon: Longitude of the last observed position.
        speed: Observed speed at the origin, in knots.
        bearing: Observed course at the origin, in degrees.
        hour: Fractional hour-of-day at the origin, for temporal conditioning.
        dow: Day-of-week at the origin (Monday=0).
        truth_positions: Ground-truth ``(lat, lon)`` at each predicted step, in order.
            ``truth_positions[k - 1]`` is the truth for prediction step *k*.
        truth_times: Timestamp of each ground-truth position.
    """

    group: object
    start_index: int
    lat: float
    lon: float
    speed: float
    bearing: float
    hour: float
    dow: int
    truth_positions: list[tuple[float, float]] = field(default_factory=list)
    truth_times: list[pd.Timestamp] = field(default_factory=list)

    @property
    def n_steps(self) -> int:
        """Number of prediction steps this window scores."""
        return len(self.truth_positions)


def iter_evaluation_windows(
    df: pd.DataFrame,
    group_col: str = "TRAJ_ID",
    observe_steps: int = DEFAULT_OBSERVE_STEPS,
    horizon_steps: int = DEFAULT_HORIZON_STEPS,
    step_offset: int = DEFAULT_STEP_OFFSET,
    stride: int | None = None,
    max_gap_minutes: float | None = 20.0,
    lat_col: str = "LAT",
    lon_col: str = "LON",
    speed_col: str = "SPEED",
    bearing_col: str = "COURSE",
    time_col: str = "TIMESTAMP",
) -> Iterator[EvaluationWindow]:
    """Yield evaluation windows from a frame of tracks.

    Defaults reproduce the protocol the paper reports: 18 observed steps, a 3-step horizon of
    1-hour steps (``step_offset=6`` at 10-minute sampling), one window per track anchored at its
    start, and a track skipped unless it holds ``observe_steps + horizon_steps * step_offset``
    observations.

    ``max_gap_minutes`` checks the whole span the window depends on, history included, because
    the origin's speed and course describe motion over the preceding steps. A window spanning a
    larger gap is skipped rather than interpolated across.

    Args:
        df: Track observations.
        group_col: Column identifying a track.
        observe_steps: Observations of history before the origin.
        horizon_steps: Prediction steps to score.
        step_offset: Observations per prediction step.
        stride: Observations between successive windows on one track. ``None`` yields one
            window per track.
        max_gap_minutes: Reject a window whose span contains a larger gap. ``None`` disables.
        lat_col, lon_col, speed_col, bearing_col, time_col: Column overrides.

    Yields:
        One :class:`EvaluationWindow` per qualifying window.
    """
    cols = {
        "group": resolve_col(df, group_col),
        "lat": resolve_col(df, lat_col),
        "lon": resolve_col(df, lon_col),
        "speed": resolve_col(df, speed_col),
        "bearing": resolve_col(df, bearing_col),
        "time": resolve_col(df, time_col),
    }
    needed = observe_steps + horizon_steps * step_offset
    origin_offset = observe_steps - 1
    gap_limit = pd.Timedelta(minutes=max_gap_minutes) if max_gap_minutes else None

    frame = df.copy()
    frame[cols["time"]] = parse_timestamps(frame[cols["time"]])
    frame = frame.sort_values([cols["group"], cols["time"]])

    for group, track in frame.groupby(cols["group"], sort=False):
        track = track.reset_index(drop=True)
        if len(track) < needed:
            continue

        # One window per track by default, from its start.
        last_origin = len(track) - 1 - horizon_steps * step_offset
        origins = (
            [origin_offset]
            if stride is None
            else list(range(origin_offset, last_origin + 1, stride))
        )

        times = track[cols["time"]]
        for origin in origins:
            end = origin + horizon_steps * step_offset
            if end >= len(track):
                continue

            if gap_limit is not None:
                # Check the whole span including history: the origin's speed and course
                # describe motion over the preceding steps.
                span = times.iloc[max(0, origin - origin_offset) : end + 1]
                if span.diff().dropna().gt(gap_limit).any():
                    continue

            origin_row = track.iloc[origin]
            origin_time = pd.Timestamp(times.iloc[origin])
            truth_positions, truth_times = [], []
            for k in range(1, horizon_steps + 1):
                row = track.iloc[origin + k * step_offset]
                truth_positions.append((
                    float(row[cols["lat"]]),
                    float(row[cols["lon"]]),
                ))
                truth_times.append(pd.Timestamp(times.iloc[origin + k * step_offset]))

            yield EvaluationWindow(
                group=group,
                start_index=origin,
                lat=float(origin_row[cols["lat"]]),
                lon=float(origin_row[cols["lon"]]),
                speed=float(origin_row[cols["speed"]]),
                bearing=float(origin_row[cols["bearing"]]),
                hour=origin_time.hour + origin_time.minute / 60.0,
                dow=int(origin_time.dayofweek),
                truth_positions=truth_positions,
                truth_times=truth_times,
            )


def count_evaluation_windows(df: pd.DataFrame, **kwargs) -> int:
    """Number of windows a frame yields under a protocol.

    Cheap enough to call before a run, and worth doing: an eligibility rule that silently
    excludes most of the evaluation set is easier to spot as a count than as a slightly
    different mean.
    """
    return sum(1 for _ in iter_evaluation_windows(df, **kwargs))


def densify_positions(
    positions: list[tuple[float, float]], subdivisions: int
) -> list[tuple[float, float]]:
    """Resample a predicted path onto a finer time grid by great-circle interpolation.

    An hourly predictor and a ten-minutely one cannot be compared on a full-trajectory metric
    until both are on one grid. This puts ours there without changing the model: the route is
    the prediction, and reading a position off it between waypoints is a fair reading of it.
    Straight segments cut corners on turns, so the interpolation costs accuracy rather than
    flattering it.

    Args:
        positions: Path including the origin at index 0, as a Branch carries it.
        subdivisions: Sub-steps per original step. Six turns hourly into ten-minute steps.

    Returns:
        Positions at each sub-step, **excluding** the origin, so index ``k - 1`` is sub-step
        ``k``. Every original waypoint is reproduced exactly at its own sub-step, so a metric
        read at a waypoint is unchanged by densifying.
    """
    if subdivisions < 1:
        raise ValueError(f"subdivisions must be >= 1, got {subdivisions}")
    if len(positions) < 2:
        return []

    out: list[tuple[float, float]] = []
    for i in range(len(positions) - 1):
        lat1, lon1 = positions[i]
        lat2, lon2 = positions[i + 1]
        for j in range(1, subdivisions + 1):
            out.append(
                interpolate_great_circle(lat1, lon1, lat2, lon2, j / subdivisions)
            )
    return out
