"""Pattern anomaly scoring — aggregate system behavior deviations."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science.schema import parse_timestamps


def score_pattern(
    cell_counts_df: pd.DataFrame | None = None,
    cell_kinematics_df: pd.DataFrame | None = None,
    window_start: pd.Timestamp | str = "",
    window_end: pd.Timestamp | str = "",
    measure: str = "activity",
    cells: list[str] | None = None,
) -> dict[str, Any]:
    """Score an aggregate measure for a time window against its history.

    The window value is compared against non-overlapping historical windows of
    the same duration, tiled from the earliest to the latest timestamp in the
    input frame. The tiling is aligned to the data's start rather than to the
    query window, so the query period is covered by the reference set but does
    not generally coincide with one of its windows.

    Args:
        cell_counts_df: Output of compute_cell_counts (for activity measure).
        cell_kinematics_df: Output of compute_cell_kinematics (for kinematic measures).
        window_start: Start of the query window (inclusive).
        window_end: End of the query window (exclusive).
        measure: "activity", "speed_median", "speed_spread",
                 "bearing_concentration", or "bearing_bidirectional".
        cells: Optional list of H3 cell IDs to restrict analysis to.

    Returns:
        On success, a dict with:

        * ``measure`` (str): the measure the value describes. For kinematic
            measures this echoes the ``measure`` argument; for ``"activity"`` it
            is ``"mean_entity_count"``, not ``"activity"``.
        * ``window_value`` (float): mean across the window's time bins of the
            per-bin aggregate, rounded to 4 decimals. Units follow the measure:
            entities per bin for ``"activity"``; source speed units for
            ``"speed_median"`` (mean of per-bin mean cell median speed) and
            ``"speed_spread"`` (per-bin interquartile range of cell median
            speed); a unitless 0-1 resultant length for
            ``"bearing_concentration"`` (R1) and ``"bearing_bidirectional"``
            (R2). ``0.0`` when no time bin falls inside the window.
        * ``percentile`` (float): position of ``window_value`` among the
            historical window values, 0-100. Ties take the midrank — the mean of
            the strictly-below and at-or-below ranks, as in scipy's
            ``percentileofscore(kind="mean")`` — so a window equal to every
            historical window scores 50, not 0. Rounded to 2 decimals.
        * ``historical_median`` (float): median of the historical window values,
            same units as ``window_value``.
        * ``historical_p5`` (float): 5th percentile of the historical window
            values.
        * ``historical_p95`` (float): 95th percentile of the historical window
            values.
        * ``n_historical_windows`` (int): count of historical windows that
            contained data and formed the reference distribution.

        On failure, a dict whose only key is ``error`` — no exception is raised,
        and none of the keys above are present. It occurs when ``measure`` is
        unrecognised, when the frame the chosen measure needs was not supplied
        (``cell_counts_df`` for ``"activity"``, ``cell_kinematics_df`` for the
        kinematic measures), or when no historical window could be built (an
        empty series after any ``cells`` filter, or a range too short to tile).
        The value is a human-readable message identifying which. Callers must
        check for ``error`` before reading ``percentile``.
    """
    ws = pd.Timestamp(window_start)
    we = pd.Timestamp(window_end)

    if measure == "activity":
        if cell_counts_df is None:
            return {"error": "cell_counts_df required for activity measure"}
        return _score_activity(cell_counts_df, ws, we, cells)
    elif measure in (
        "speed_median",
        "speed_spread",
        "bearing_concentration",
        "bearing_bidirectional",
    ):
        if cell_kinematics_df is None:
            return {"error": "cell_kinematics_df required for kinematic measures"}
        return _score_kinematic(cell_kinematics_df, ws, we, measure, cells)
    else:
        return {"error": f"Unknown measure '{measure}'"}


def _score_activity(cc, ws, we, cells):
    df = cc.copy()
    df["timestamp"] = parse_timestamps(df["timestamp"])
    if cells:
        df = df[df["h3_cell"].isin(cells)]

    per_bin = df.groupby("timestamp")["entity_count"].sum()
    window_mask = (per_bin.index >= ws) & (per_bin.index < we)
    window_val = float(per_bin[window_mask].mean()) if window_mask.any() else 0.0

    window_hours = (we - ws).total_seconds() / 3600
    hist = _rolling_window_means(per_bin, window_hours)
    return _rank(window_val, hist, "mean_entity_count")


def _score_kinematic(ck, ws, we, measure, cells):
    df = ck.copy()
    df["timestamp"] = parse_timestamps(df["timestamp"])
    if cells:
        df = df[df["h3_cell"].isin(cells)]

    col_map = {
        "speed_median": "median_speed",
        "speed_spread": "median_speed",
        "bearing_concentration": "bearing_R",
        "bearing_bidirectional": "bearing_R2",
    }
    col = col_map[measure]

    if measure == "speed_spread":
        per_bin = df.groupby("timestamp")[col].apply(
            lambda x: float(x.quantile(0.75) - x.quantile(0.25)) if len(x) > 1 else 0.0
        )
    else:
        per_bin = df.groupby("timestamp")[col].mean()

    window_mask = (per_bin.index >= ws) & (per_bin.index < we)
    window_val = float(per_bin[window_mask].mean()) if window_mask.any() else 0.0

    window_hours = (we - ws).total_seconds() / 3600
    hist = _rolling_window_means(per_bin, window_hours)
    return _rank(window_val, hist, measure)


def _rolling_window_means(series, window_hours):
    if series.empty:
        return np.array([])
    freq = pd.Timedelta(hours=window_hours)
    bins = pd.date_range(series.index.min(), series.index.max(), freq=freq)
    means = []
    for i in range(len(bins) - 1):
        mask = (series.index >= bins[i]) & (series.index < bins[i + 1])
        vals = series[mask]
        if len(vals) > 0:
            means.append(float(vals.mean()))
    return np.array(means)


def _rank(window_val, hist, measure_name):
    if len(hist) == 0:
        return {"error": "Insufficient historical data"}
    hist_sorted = np.sort(hist)
    # Midrank for ties: the mean of the strictly-below and at-or-below ranks,
    # which is scipy's percentileofscore(kind="mean"). Left insertion alone
    # reported 0.0 for a window equal to every historical window — a perfectly
    # ordinary period reading as unprecedentedly quiet, which matters because
    # this percentile drives deviation alerting.
    below = float(np.searchsorted(hist_sorted, window_val, side="left"))
    at_or_below = float(np.searchsorted(hist_sorted, window_val, side="right"))
    pct = (below + at_or_below) / 2 / len(hist_sorted) * 100
    return {
        "measure": measure_name,
        "window_value": round(window_val, 4),
        "percentile": round(pct, 2),
        "historical_median": round(float(np.median(hist)), 4),
        "historical_p5": round(float(np.percentile(hist, 5)), 4),
        "historical_p95": round(float(np.percentile(hist, 95)), 4),
        "n_historical_windows": len(hist),
    }
