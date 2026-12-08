"""Dwell time analysis — log-space KDE mode detection on stay durations."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science.kde.estimator import ProductKDE
from fangorn.roots.geospatial.science.kde.kernels import GaussianKernel
from fangorn.roots.geospatial.science.schema import parse_timestamps, resolve_col
from fangorn.roots.geospatial.science.signal import analyze_distribution


def dwell_profile(
    dwell_hours: np.ndarray, min_samples: int = 10
) -> dict[str, Any] | None:
    """Log-space KDE mode detection on dwell durations.

    Non-positive and non-finite durations are dropped before anything is
    computed, so every statistic below describes only the surviving positive
    durations.

    Args:
        dwell_hours: Array of dwell durations in hours.
        min_samples: Minimum number of positive durations required.

    Returns:
        ``None`` if fewer than ``min_samples`` positive durations remain.

        Otherwise a dict with exactly these eight keys — there is no KDE curve
        in this contract (no ``kde_x``/``kde_y``; those come from
        ``spatial.kinematic.profile_region``):

        - ``modes`` (list[dict]): Detected dwell modes, sorted by descending
          density. Each entry has ``value`` (mode location in hours),
          ``density`` (mean unnormalised Gaussian kernel weight at that point,
          a relative height in [0, 1] — not a probability density), and
          ``ratio_to_peak`` (that density divided by the highest density on the
          evaluation grid, so the first mode is always 1.0). Only interior
          local maxima of a 300-point grid spanning the 0.5th to 99.5th
          percentile of the durations are reported, so the list may be empty
          for a flat or monotonic distribution. The kernel may work in
          log-space (chosen by ``analyze_distribution`` for skewed data), but
          ``value`` is always in hours.
        - ``n_modes`` (int): ``len(modes)``.
        - ``median_hours`` (float): Median duration, hours.
        - ``mean_hours`` (float): Arithmetic mean duration, hours.
        - ``p25_hours`` (float): 25th percentile duration, hours.
        - ``p75_hours`` (float): 75th percentile duration, hours.
        - ``p95_hours`` (float): 95th percentile duration, hours.
        - ``n_samples`` (int): Count of positive durations the statistics were
          computed from, which is at most ``len(dwell_hours)``.
    """
    dwell_hours = np.asarray(dwell_hours, dtype=float)
    dwell_hours = dwell_hours[dwell_hours > 0]
    if len(dwell_hours) < min_samples:
        return None

    diag = analyze_distribution(dwell_hours)
    kp = diag["kernel_params"]
    kernel = GaussianKernel(bandwidth=kp["bandwidth"], log=kp.get("log", False))
    kde = ProductKDE(kernels={"dwell": kernel}, data={"dwell": dwell_hours})

    lo = float(np.percentile(dwell_hours, 0.5))
    hi = float(np.percentile(dwell_hours, 99.5))
    modes = kde.mode_detect("dwell", n_eval=300, eval_range=(lo, hi))

    return {
        "modes": modes,
        "n_modes": len(modes),
        "median_hours": float(np.median(dwell_hours)),
        "mean_hours": float(np.mean(dwell_hours)),
        "p25_hours": float(np.percentile(dwell_hours, 25)),
        "p75_hours": float(np.percentile(dwell_hours, 75)),
        "p95_hours": float(np.percentile(dwell_hours, 95)),
        "n_samples": len(dwell_hours),
    }


def dwell_analysis(
    visits_df: pd.DataFrame,
    hotspot_labels: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Per-hotspot dwell statistics from visit data.

    Args:
        visits_df: Output of tag_visits.
        hotspot_labels: Optional labels for hotspots.

    Returns:
        One dict per hotspot present in ``visits_df`` (empty list for an empty
        frame), each with:

        - ``hotspot_index`` (int): Hotspot index from ``visits_df``.
        - ``label`` (str): ``hotspot_labels[hotspot_index]`` when supplied and
          in range, otherwise ``"hotspot_{index}"``.
        - ``total_visits`` (int): Number of visit rows, counting repeat visits.
        - ``unique_entities`` (int): Distinct entity count.
        - ``visits_per_entity`` (float): ``total_visits / unique_entities``,
          rounded to 2 decimals.
        - ``profile`` (dict | None): ``dwell_profile`` of this hotspot's
          durations — ``None`` when the hotspot has too few positive durations.
    """
    if visits_df.empty:
        return []

    results = []
    for hs_idx, grp in visits_df.groupby("hotspot_index"):
        label = (
            hotspot_labels[hs_idx]
            if hotspot_labels and hs_idx < len(hotspot_labels)
            else f"hotspot_{hs_idx}"
        )
        durations = grp["dwell_hours"].values
        n_unique = grp["entity_id"].nunique()
        profile = dwell_profile(durations)
        results.append({
            "hotspot_index": int(hs_idx),
            "label": label,
            "total_visits": len(grp),
            "unique_entities": n_unique,
            "visits_per_entity": round(len(grp) / max(n_unique, 1), 2),
            "profile": profile,
        })
    return results


def cell_dwell(
    df: pd.DataFrame,
    h3_col: str = "h3_cell",
    gap_hours: float = 1.0,
    top_n: int = 20,
    entity_id_col: str = "ENTITY_ID",
    time_col: str = "TIMESTAMP",
    lat_col: str = "LAT",
    lon_col: str = "LON",
) -> list[dict[str, Any]]:
    """Per-cell dwell analysis without hotspot detection.

    Args:
        df: Observation DataFrame with H3 column.
        h3_col: H3 cell column name.
        gap_hours: Merge spans closer than this.
        top_n: Return top N cells by median dwell.
        entity_id_col: Entity identifier column name.
        time_col: Timestamp column name.
        lat_col: Latitude column name.
        lon_col: Longitude column name.

    Returns:
        Up to ``top_n`` dicts, ordered by descending median dwell, each with:

        - ``h3_cell``: H3 cell identifier, as it appears in ``h3_col``.
        - ``lat`` (float): Mean latitude of the cell's spans, degrees.
        - ``lon`` (float): Mean longitude of the cell's spans, degrees.
        - ``median_dwell_hours`` (float): Median span duration, hours.
        - ``n_spans`` (int): Number of merged dwell spans in the cell.
        - ``profile`` (dict | None): ``dwell_profile`` of the cell's span
          durations — ``None`` when the cell has too few positive durations,
          which is common for cells with few spans.
    """
    df = df.copy()
    h3_col = resolve_col(df, h3_col)
    entity_id_col = resolve_col(df, entity_id_col)
    time_col = resolve_col(df, time_col)
    lat_col = resolve_col(df, lat_col)
    lon_col = resolve_col(df, lon_col)
    df[time_col] = parse_timestamps(df[time_col])
    df = df.sort_values([entity_id_col, h3_col, time_col])

    entity_change = df[entity_id_col] != df[entity_id_col].shift()
    cell_change = df[h3_col] != df[h3_col].shift()
    gap = df[time_col].diff() > pd.Timedelta(hours=gap_hours)
    span_id = (
        (entity_change | cell_change | gap).to_numpy(dtype=bool, na_value=True).cumsum()
    )

    spans = df.groupby(span_id).agg(
        cell=(h3_col, "first"),
        start=(time_col, "min"),
        end=(time_col, "max"),
        lat=(lat_col, "mean"),
        lon=(lon_col, "mean"),
    )
    spans["dwell_hours"] = (spans["end"] - spans["start"]).dt.total_seconds() / 3600

    cell_med = spans.groupby("cell")["dwell_hours"].median().nlargest(top_n)

    results = []
    for cell_id, med in cell_med.items():
        cell_spans = spans[spans["cell"] == cell_id]
        durations = cell_spans["dwell_hours"].values
        profile = dwell_profile(durations)
        results.append({
            "h3_cell": cell_id,
            "lat": float(cell_spans["lat"].mean()),
            "lon": float(cell_spans["lon"].mean()),
            "median_dwell_hours": float(med),
            "n_spans": len(cell_spans),
            "profile": profile,
        })
    return results
