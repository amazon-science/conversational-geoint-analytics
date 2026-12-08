"""Cell-level temporal aggregation — entity counts and kinematic time series."""

from __future__ import annotations

import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science.schema import parse_timestamps, resolve_col
from fangorn.roots.geospatial.science.signal import (
    analyze_periodicity,
    regular_grid_coverage,
)

__all__ = [
    "compute_cell_axial_reversal",
    "compute_cell_counts",
    "compute_cell_kinematics",
    "detect_cell_cycles",
]


def compute_cell_counts(
    df: pd.DataFrame,
    h3_col: str = "h3_cell",
    step: pd.Timedelta = pd.Timedelta("1h"),
    lookback: pd.Timedelta = pd.Timedelta("6h"),
    stride: pd.Timedelta | None = None,
    entity_id_col: str = "ENTITY_ID",
    time_col: str = "TIMESTAMP",
) -> pd.DataFrame:
    """Count distinct entities per (cell, time_bin) with rolling lookback.

    Returns:
        DataFrame(h3_cell, timestamp, entity_count) — sparse, non-zero only.
    """
    stride = stride or step
    entity_id_col = resolve_col(df, entity_id_col)
    time_col = resolve_col(df, time_col)
    h3_col = resolve_col(df, h3_col)
    tmp = df[[entity_id_col, time_col, h3_col]].copy()
    tmp[time_col] = parse_timestamps(tmp[time_col])

    t_min = tmp[time_col].min().floor(step)
    t_max = tmp[time_col].max().ceil(step)
    tmp["tick"] = tmp[time_col].sub(t_min).dt.total_seconds() // step.total_seconds()

    deduped = tmp.drop_duplicates(subset=[h3_col, "tick", entity_id_col])

    lookback_steps = int(lookback / step)
    ticks = pd.date_range(t_min, t_max, freq=step)
    n_ticks = len(ticks)
    stride_steps = max(1, int(stride / step))
    output_mask = np.arange(n_ticks) % stride_steps == 0

    grouped = deduped.groupby([h3_col, entity_id_col])["tick"].apply(
        lambda s: np.sort(s.unique().astype(np.int64))
    )

    cell_tick_counts: dict[str, tuple] = {}
    for cell, cell_group in grouped.groupby(level=0):
        counts = np.zeros(n_ticks, dtype=np.int32)
        for vt in cell_group.values:
            presence = np.zeros(n_ticks, dtype=np.int8)
            for t in vt:
                start, end = int(t), min(int(t) + lookback_steps + 1, n_ticks)
                presence[start:end] = 1
            counts += presence
        strided = counts[output_mask]
        nz = strided > 0
        if nz.any():
            cell_tick_counts[cell] = (np.where(nz)[0], strided[nz])

    output_ticks = ticks[output_mask]
    records = []
    for cell, (idxs, cnts) in cell_tick_counts.items():
        for i, c in zip(idxs, cnts):
            records.append((cell, output_ticks[i], int(c)))

    return pd.DataFrame(records, columns=["h3_cell", "timestamp", "entity_count"])


def compute_cell_kinematics(
    df: pd.DataFrame,
    h3_col: str = "h3_cell",
    stride: pd.Timedelta = pd.Timedelta("3h"),
    speed_col: str = "SPEED",
    bearing_col: str = "COURSE",
    time_col: str = "TIMESTAMP",
) -> pd.DataFrame:
    """Compute per-cell kinematic summaries at regular time intervals.

    Returns:
        DataFrame(h3_cell, timestamp, median_speed, mean_speed, speed_std,
                  mean_bearing, bearing_R, bearing_R2, n_obs)
    """
    h3_col = resolve_col(df, h3_col)
    time_col = resolve_col(df, time_col)
    speed_col = resolve_col(df, speed_col)
    bearing_col = resolve_col(df, bearing_col)
    tmp = df[[h3_col, time_col, speed_col, bearing_col]].copy()
    tmp[time_col] = parse_timestamps(tmp[time_col])
    tmp["time_bin"] = tmp[time_col].dt.floor(stride)

    rad = np.deg2rad(tmp[bearing_col].values)
    tmp["_cos"] = np.cos(rad)
    tmp["_sin"] = np.sin(rad)
    tmp["_cos2"] = np.cos(2 * rad)
    tmp["_sin2"] = np.sin(2 * rad)

    agg = (
        tmp
        .groupby([h3_col, "time_bin"])
        .agg(
            median_speed=(speed_col, "median"),
            mean_speed=(speed_col, "mean"),
            speed_std=(speed_col, "std"),
            cos_mean=("_cos", "mean"),
            sin_mean=("_sin", "mean"),
            cos2_mean=("_cos2", "mean"),
            sin2_mean=("_sin2", "mean"),
            n_obs=(speed_col, "count"),
        )
        .reset_index()
    )

    agg["mean_bearing"] = np.rad2deg(np.arctan2(agg["sin_mean"], agg["cos_mean"])) % 360
    agg["bearing_R"] = np.sqrt(agg["cos_mean"] ** 2 + agg["sin_mean"] ** 2)
    agg["bearing_R2"] = np.sqrt(agg["cos2_mean"] ** 2 + agg["sin2_mean"] ** 2)
    agg["speed_std"] = agg["speed_std"].fillna(0)

    result = agg.rename(columns={h3_col: "h3_cell", "time_bin": "timestamp"})
    return result[
        [
            "h3_cell",
            "timestamp",
            "median_speed",
            "mean_speed",
            "speed_std",
            "mean_bearing",
            "bearing_R",
            "bearing_R2",
            "n_obs",
        ]
    ]


def compute_cell_axial_reversal(
    df: pd.DataFrame,
    h3_col: str = "h3_cell",
    stride: pd.Timedelta = pd.Timedelta("3h"),
    bearing_col: str = "COURSE",
    time_col: str = "TIMESTAMP",
    min_coherence: float = 0.2,
    min_amplitude: float = 0.5,
) -> dict:
    """Per-cell signed heading series for detecting reversal of travel direction.

    Answers "does traffic here periodically turn round?" — the tidal-strait
    pattern where everything runs north for six hours and south for the next six.
    This is a question about *direction*, unlike ``bearing_R`` (first-order
    concentration) and ``bearing_R2`` (axial alignment), which both measure how
    *organised* traffic is and are blind to which way it is going.

    Each cell gets one axial reference — the observation-weighted second-order
    circular mean over the whole cell, i.e. the corridor line, which is the same
    whichever way traffic currently runs. Each time bin's mean heading vector is
    then projected onto it:

        projection = cos_mean · cos(axis) + sin_mean · sin(axis)
                   = bearing_R · cos(mean_bearing − axis)

    so the series runs near +1 while traffic goes one way along the corridor and
    near −1 while it goes the other. A reversal becomes a square wave that FFT or
    Lomb-Scargle reads directly.

    Projecting the mean *vector* rather than the mean *angle* weights each bin by
    its own directional coherence for free, so a bin whose traffic straddles the
    turn — both directions present at once, ``bearing_R`` near zero — contributes
    about nothing instead of an arbitrary mean angle.

    A plain FFT of ``mean_bearing`` cannot answer this. The series is circular, so
    it conflates the size of a heading change with its numeric jump: measured on a
    12-bin cycle, a 350°↔10° wobble — a 20° change — scored ``power_fraction``
    1.00, the same as a genuine 0°↔180° reversal, because the numbers jump 340°.
    ``np.unwrap`` does not help: it splits on jumps strictly greater than π, and a
    180° reversal is exactly π, so it leaves the real reversal alone and the
    wobble inflated. Under the projection the wobble falls to 0.07 and the
    reversal reads 1.00 at the correct period.

    The projection's sign is arbitrary. An axial mean is a line, not a direction,
    so ``axis`` and ``axis + 180°`` are equally valid and flip the whole series;
    periodogram power is invariant under a global sign flip, so the detected
    period is unaffected. Which end of the corridor is "outbound" is therefore not
    reported — only that the direction alternates, and how completely.

    Args:
        df: Observation frame with a heading column and timestamps.
        h3_col: Column holding the H3 cell each observation falls in.
        stride: Width of each time bin.
        bearing_col: Heading column, in degrees.
        time_col: Timestamp column.
        min_coherence: Minimum mean per-bin ``bearing_R`` for a cell to be
            scored. This is the "is there a direction here at all?" gate, and it
            is deliberately **not** a gate on ``bearing_R2``: pooled R2 is
            approximately concentration × |cos Δ| for traffic alternating between
            headings Δ apart, so it approaches zero both for undirected traffic
            *and* for a genuine reversal near 90°. Measured, uniform bearings give
            R2 0.017 while a real 0°↔95° reversal gives 0.081, so any R2 threshold
            that excludes the first also discards the second. Mean ``bearing_R``
            separates them 0.14 against 0.99. Note the null level of ``bearing_R``
            falls as roughly 1/√n in the observations per bin, so a cell with very
            few observations per bin is harder to distinguish from undirected;
            ``n_obs`` is returned so a caller can judge.
        min_amplitude: Minimum reversal amplitude for a cell to be scored. Gates
            out heading changes that do not actually reverse the along-corridor
            component. The signal switches on at Δ > 90° because that is exactly
            when the projection changes sign, which is the definition of a
            reversal rather than a tuned cut. At Δ = 90° the axis is genuinely
            arbitrary — the doubled angles cancel — and the projection carries only
            jitter, yet its ``power_fraction`` still reads 0.96, so amplitude and
            not power is what separates that case (0.12 against 0.77 at 95°).

    Returns:
        Dict with:

        - ``series`` (DataFrame): One row per (cell, time bin) for scored cells
          only, sorted by cell then time, with columns ``h3_cell``,
          ``timestamp``, ``axial_projection`` (float in [-1, 1]), ``bearing_R``
          (that bin's first-order concentration) and ``n_obs`` (int). Empty with
          those columns when no cell is scored. Feed ``axial_projection`` to
          ``analyze_periodicity`` with ``sample_times=timestamp``.
        - ``cells`` (DataFrame): One row per cell, scored or not, with columns
          ``h3_cell``, ``axis_deg`` (float in [0, 180), the corridor line),
          ``coherence`` (float in [0, 1], mean per-bin ``bearing_R``),
          ``amplitude`` (float in [0, 1], half the 5th-to-95th-percentile spread
          of the projection — a percentile rather than min-to-max so one outlier
          bin cannot set it), ``n_bins`` (int) and ``scored`` (bool). Empty with
          those columns for an empty input.
        - ``n_cells`` (int): Cells present in the input.
        - ``n_cells_scored`` (int): Cells passing both gates.
        - ``n_cells_undirected`` (int): Cells dropped by ``min_coherence``, having
          no dominant direction to reverse.
        - ``n_cells_without_reversal`` (int): Cells dropped by ``min_amplitude``, whose
          heading varies without the along-corridor component changing sign.
        - ``min_coherence`` / ``min_amplitude`` (float): The gates applied, echoed
          so a caller can tell a thin result from a strict one.

        Observations with a non-finite heading are dropped before binning. One
        NaN would otherwise propagate through the cell's second-order mean and
        leave the axis undefined, silently yielding no cycle for the whole cell.
    """
    h3_col = resolve_col(df, h3_col)
    time_col = resolve_col(df, time_col)
    bearing_col = resolve_col(df, bearing_col)

    empty_series = pd.DataFrame({
        "h3_cell": pd.Series(dtype=object),
        "timestamp": pd.Series(dtype="datetime64[ns]"),
        "axial_projection": pd.Series(dtype=float),
        "bearing_R": pd.Series(dtype=float),
        "n_obs": pd.Series(dtype=int),
    })
    empty_cells = pd.DataFrame({
        "h3_cell": pd.Series(dtype=object),
        "axis_deg": pd.Series(dtype=float),
        "coherence": pd.Series(dtype=float),
        "amplitude": pd.Series(dtype=float),
        "n_bins": pd.Series(dtype=int),
        "scored": pd.Series(dtype=bool),
    })

    tmp = df[[h3_col, time_col, bearing_col]].copy()
    tmp[bearing_col] = pd.to_numeric(tmp[bearing_col], errors="coerce")
    tmp = tmp[np.isfinite(tmp[bearing_col].values)]
    if tmp.empty:
        return {
            "series": empty_series,
            "cells": empty_cells,
            "n_cells": 0,
            "n_cells_scored": 0,
            "n_cells_undirected": 0,
            "n_cells_without_reversal": 0,
            "min_coherence": float(min_coherence),
            "min_amplitude": float(min_amplitude),
        }

    tmp[time_col] = parse_timestamps(tmp[time_col])
    tmp["time_bin"] = tmp[time_col].dt.floor(stride)

    rad = np.deg2rad(tmp[bearing_col].values)
    tmp["_cos"] = np.cos(rad)
    tmp["_sin"] = np.sin(rad)
    tmp["_cos2"] = np.cos(2 * rad)
    tmp["_sin2"] = np.sin(2 * rad)

    per_bin = (
        tmp
        .groupby([h3_col, "time_bin"])
        .agg(
            cos_mean=("_cos", "mean"),
            sin_mean=("_sin", "mean"),
            cos2_sum=("_cos2", "sum"),
            sin2_sum=("_sin2", "sum"),
            n_obs=("_cos", "count"),
        )
        .reset_index()
        .rename(columns={h3_col: "h3_cell", "time_bin": "timestamp"})
    )
    per_bin["bearing_R"] = np.hypot(per_bin["cos_mean"], per_bin["sin_mean"])

    # One axis per cell, from the observation-weighted second-order mean, so it
    # is the corridor line over the whole window rather than whichever way
    # traffic happened to run in one bin. A per-bin axis would track the traffic
    # and flatten the very alternation being measured.
    totals = per_bin.groupby("h3_cell")[["cos2_sum", "sin2_sum", "n_obs"]].sum()
    axis_rad = 0.5 * np.arctan2(
        totals["sin2_sum"] / totals["n_obs"], totals["cos2_sum"] / totals["n_obs"]
    )

    per_bin["_axis"] = per_bin["h3_cell"].map(axis_rad)
    per_bin["axial_projection"] = per_bin["cos_mean"] * np.cos(
        per_bin["_axis"]
    ) + per_bin["sin_mean"] * np.sin(per_bin["_axis"])

    grouped = per_bin.groupby("h3_cell")
    cells = pd.DataFrame({
        "axis_deg": np.rad2deg(axis_rad) % 180,
        "coherence": grouped["bearing_R"].mean(),
        "amplitude": grouped["axial_projection"].apply(
            lambda s: (np.percentile(s, 95) - np.percentile(s, 5)) / 2
        ),
        "n_bins": grouped.size(),
    }).reset_index()

    directed = cells["coherence"] >= min_coherence
    reversing = cells["amplitude"] >= min_amplitude
    cells["scored"] = directed & reversing

    scored_ids = set(cells.loc[cells["scored"], "h3_cell"])
    series = (
        per_bin[per_bin["h3_cell"].isin(scored_ids)][
            ["h3_cell", "timestamp", "axial_projection", "bearing_R", "n_obs"]
        ]
        .sort_values(["h3_cell", "timestamp"])
        .reset_index(drop=True)
    )

    return {
        "series": series if len(series) else empty_series,
        "cells": cells,
        "n_cells": int(len(cells)),
        "n_cells_scored": int(cells["scored"].sum()),
        "n_cells_undirected": int((~directed).sum()),
        "n_cells_without_reversal": int((directed & ~reversing).sum()),
        "min_coherence": float(min_coherence),
        "min_amplitude": float(min_amplitude),
    }


def detect_cell_cycles(
    cell_counts_df: pd.DataFrame,
    stride_hours: float = 3.0,
    power_threshold: float = 0.01,
    min_points: int = 50,
    period_bin_hours: float = 6.0,
) -> dict:
    """Detect repeating temporal cycles per H3 cell from count data.

    Returns:
        Dict with periods (binned), total_cells_analyzed, cells_with_cycles.
    """
    stride_td = pd.Timedelta(hours=stride_hours)
    all_periods = []
    cells_with = 0
    total_cells = cell_counts_df["h3_cell"].nunique()

    for cell_id, grp in cell_counts_df.groupby("h3_cell"):
        grp = grp.sort_values("timestamp")
        ts = grp["timestamp"]
        vals = grp["entity_count"].values.astype(float)
        # Grid sizing is shared with the kinematic path so the two agree
        # on where the gaps are. The *fill* is deliberately not shared: an absent
        # count bin is an observed zero, whereas an absent speed bin is merely
        # unobserved and zero would fabricate a stationary entity.
        n_grid, _ = regular_grid_coverage(ts.values, stride_hours)
        full_idx = pd.date_range(ts.min(), periods=n_grid, freq=stride_td)
        filled = (
            pd.Series(vals, index=ts.values).reindex(full_idx, fill_value=0.0).values
        )
        if len(filled) < min_points:
            continue

        result = analyze_periodicity(
            filled, stride_hours=stride_hours, power_threshold=power_threshold
        )
        if result["n_periods"] > 0:
            cells_with += 1
            for _, r in result["periods"].iterrows():
                all_periods.append((
                    float(r.period_hours),
                    float(r.power_fraction),
                    cell_id,
                    float(r.pvalue),
                ))

    if not all_periods:
        return {
            "periods": [],
            "total_cells_analyzed": total_cells,
            "cells_with_cycles": 0,
        }

    return {
        "periods": _bin_periods(all_periods, period_bin_hours),
        "total_cells_analyzed": total_cells,
        "cells_with_cycles": cells_with,
    }


def _bin_periods(all_periods, bin_hours):
    sorted_p = sorted(all_periods, key=lambda x: x[0])
    bins = [[sorted_p[0]]]
    for p in sorted_p[1:]:
        if p[0] - bins[-1][-1][0] <= bin_hours:
            bins[-1].append(p)
        else:
            bins.append([p])

    result = []
    for b in bins:
        hours = [p[0] for p in b]
        powers = [p[1] for p in b]
        cells = set(p[2] for p in b)
        pvals = [p[3] for p in b if not np.isnan(p[3])]
        mean_h = float(np.mean(hours))
        entry = {
            "period_hours": round(mean_h, 1),
            "period_days": round(mean_h / 24, 2),
            "mean_power_fraction": round(float(np.mean(powers)), 4),
            "max_power_fraction": round(float(np.max(powers)), 4),
            "n_cells": len(cells),
        }
        if pvals:
            entry["median_pvalue"] = round(float(np.median(pvals)), 4)
            entry["frac_significant"] = round(
                sum(1 for p in pvals if p < 0.05) / len(pvals), 3
            )
        result.append(entry)
    result.sort(key=lambda x: x["mean_power_fraction"], reverse=True)
    return result
