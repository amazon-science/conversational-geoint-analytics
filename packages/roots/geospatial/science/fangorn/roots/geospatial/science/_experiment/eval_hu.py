"""Hu et al. 2023 evaluation protocol: rolling weekly prediction with FPI and PEI.

Follows the protocol of:
"A cyclically adjusted spatio-temporal kernel density estimation method
for predictive crime hotspot analysis" (Annals of GIS, 2023)

Protocol:
- Expanding training window (all data before each test week)
- Predict each test week separately
- Sweep hotspot area thresholds
- Report FPI (=PAI) and PEI averaged across test weeks

Deviation from the paper: the paper's headline comparison is a lower
``abs(1 - FAI)``, which this module does not reproduce. It previously computed
``fai = 1 - |hit_rate - coverage|``, which is maximal at chance performance and
falls as a model gets better, so ranking models by it preferred the worse
one. That cannot be the published quantity either — the paper reports a lower
``abs(1 - FAI)`` *and* a higher FPI as simultaneous improvements, which is
impossible for anything extremal at chance. The paper is paywalled and no citing
source restates the formula, so instead of guessing this reports PEI, the bounded
efficiency index whose ideal genuinely is 1. Comparisons against the paper's
published FAI figures are therefore not possible; FPI is directly comparable.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science.density.metrics import _top_k_event_share, pei


def evaluate_hu_protocol(
    df: pd.DataFrame,
    kde_builder: callable,
    test_weeks: list[tuple[pd.Timestamp, pd.Timestamp]],
    grid_lats: np.ndarray,
    grid_lons: np.ndarray,
    area_coverages: list[float] | None = None,
) -> dict[str, Any]:
    """Run Hu et al. rolling weekly evaluation.

    Args:
        df: Full dataset with columns: lat, lon, time_hours, timestamp.
        kde_builder: Function(train_df) -> (kde, has_time) that builds a KDE from training data.
        test_weeks: List of (start, end) Timestamp tuples for each test week.
        grid_lats: 1D array of grid latitude values.
        grid_lons: 1D array of grid longitude values.
        area_coverages: Hotspot area fractions to evaluate. Each is a fraction
            of grid cells in (0, 1]; defaults to [0.05, 0.10, 0.15, 0.20].

    Returns:
        On failure, a single-key dict ``{"error": str}`` returned in band rather
        than raised: ``{"error": "no valid weeks"}`` when no test week survived
        screening — a week is skipped when it has fewer than 50 prior training
        rows, fewer than 5 test rows, no test events landing in the grid, or a
        non-finite density anywhere on the grid (NaN sorts to the front of a
        descending rank, so it would be chosen as the top hotspot).
        ``summary`` and ``weekly`` are absent in that case, so a caller that
        does not check for ``error`` cannot tell a failed run from a real one.

        On success, a dict with exactly two keys, where ``pct`` below is each
        coverage fraction as a whole-number percentage (``0.05`` → ``5``):

        - ``summary`` (dict): Metrics averaged over the evaluated weeks —
          ``n_weeks`` (int, number of weeks that survived screening) and
          ``n_weeks_non_finite_density`` (int, weeks screened out because the KDE
          produced a non-finite density for at least one grid cell — non-zero
          means the reported means cover fewer weeks than were requested) plus,
          for each coverage, ``mean_fpi_{pct}pct``, ``std_fpi_{pct}pct`` (population
          standard deviation, ddof=0), ``mean_pei_{pct}pct`` and
          ``std_pei_{pct}pct``.
        - ``weekly`` (list[dict]): One entry per evaluated week, in test-week
          order, each with ``week_start`` (ISO date string), ``n_test`` (int
          count of that week's test events; coordinates outside the grid are
          clamped into the edge cell rather than dropped) and, per coverage:

          - ``hit_rate_{pct}pct`` (float in [0, 1]): Fraction of that week's
            events falling in the top ``pct``% of cells ranked by predicted
            density.
          - ``fpi_{pct}pct`` (float): FPI, identical to PAI — the captured share
            over the area the selection *realised*, ``n_top / n_cells``, not over
            the ``pct``% requested. The two differ whenever the grid size does
            not divide the coverage evenly, because the selection floors at one
            cell and truncates otherwise. 1.0 is chance performance and
            higher is better, with an upper bound of ``n_cells / n_top`` — which
            equals ``1 / coverage`` only when the division is exact.
          - ``pei_{pct}pct`` (float in [0, 1]): Prediction Efficiency Index —
            events captured by the selected cells over the events the ``pct``%
            busiest cells held. 1.0 means no allocation of that much area could
            have done better, so unlike ``fpi`` it is bounded and says how much
            headroom is left. Read the two together: ``fpi`` can look strong at
            small coverage while ``pei`` shows the events were concentrated in
            far fewer cells than the budget allowed.
    """
    if area_coverages is None:
        area_coverages = [0.05, 0.10, 0.15, 0.20]
    grid_res_lat = len(grid_lats)
    grid_res_lon = len(grid_lons)
    lon_grid, lat_grid = np.meshgrid(grid_lons, grid_lats)
    flat_lats = lat_grid.ravel()
    flat_lons = lon_grid.ravel()
    n_cells = len(flat_lats)

    lat_range = (grid_lats.min(), grid_lats.max())
    lon_range = (grid_lons.min(), grid_lons.max())

    weekly_results = []
    n_weeks_non_finite = 0

    for week_start, week_end in test_weeks:
        # Expanding training window: all data before this week
        train = df[df["timestamp"] < week_start]
        test = df[(df["timestamp"] >= week_start) & (df["timestamp"] < week_end)]

        if len(train) < 50 or len(test) < 5:
            continue

        # Build KDE
        kde, has_time = kde_builder(train)

        # Evaluate time at midpoint of test week
        eval_time = (
            week_start - pd.Timestamp("2010-01-01")
        ).total_seconds() / 3600 + 84  # mid-week

        # Compute density surface
        density = np.zeros(n_cells)
        for i in range(n_cells):
            q = {"space": (flat_lats[i], flat_lons[i])}
            if has_time:
                q["time"] = eval_time
            density[i] = kde.evaluate(q)

        # Count test events per cell
        test_lat_idx = np.clip(
            (
                (test["lat"].values - lat_range[0])
                / (lat_range[1] - lat_range[0])
                * grid_res_lat
            ).astype(int),
            0,
            grid_res_lat - 1,
        )
        test_lon_idx = np.clip(
            (
                (test["lon"].values - lon_range[0])
                / (lon_range[1] - lon_range[0])
                * grid_res_lon
            ).astype(int),
            0,
            grid_res_lon - 1,
        )
        test_counts = np.zeros((grid_res_lat, grid_res_lon))
        for i in range(len(test)):
            test_counts[test_lat_idx[i], test_lon_idx[i]] += 1
        test_flat = test_counts.ravel()
        N = test_flat.sum()

        if N == 0:
            continue

        # A cell whose kernel produced non-finite density cannot be ranked: a
        # descending sort places NaN first, so it would be picked as the top
        # hotspot and the week would score near zero for an accurate model.
        # Screen the week out, as weeks with too little data already are,
        # rather than reporting a number built on it.
        if not np.isfinite(density).all():
            n_weeks_non_finite += 1
            continue

        # Compute PEI and FPI at each coverage level
        week_metrics = {"week_start": str(week_start.date()), "n_test": int(N)}
        for cov in area_coverages:
            # Shared with pai/hit_rate/pei so ranking, exclusion and tie handling
            # cannot drift between the harness and the library. Density is known
            # finite here, so the policy never fires. FPI is PAI's construct —
            # captured share over area spent — so it divides by the coverage the
            # selection realised, not the one requested; the two differ whenever
            # the grid size does not divide the coverage evenly.
            hit_rate, realised_cov = _top_k_event_share(
                density, test_flat, cov, "raise"
            )
            fpi = hit_rate / realised_cov if realised_cov > 0 else 0.0

            week_metrics[f"fpi_{int(cov * 100)}pct"] = float(fpi)
            week_metrics[f"pei_{int(cov * 100)}pct"] = float(
                pei(density, test_flat, cov)
            )
            week_metrics[f"hit_rate_{int(cov * 100)}pct"] = float(hit_rate)

        weekly_results.append(week_metrics)

    # Aggregate across weeks
    if not weekly_results:
        return {"error": "no valid weeks"}

    summary = {
        "n_weeks": len(weekly_results),
        "n_weeks_non_finite_density": n_weeks_non_finite,
    }
    for cov in area_coverages:
        pct = int(cov * 100)
        fpis = [w[f"fpi_{pct}pct"] for w in weekly_results]
        peis = [w[f"pei_{pct}pct"] for w in weekly_results]
        summary[f"mean_fpi_{pct}pct"] = float(np.mean(fpis))
        summary[f"std_fpi_{pct}pct"] = float(np.std(fpis))
        summary[f"mean_pei_{pct}pct"] = float(np.mean(peis))
        summary[f"std_pei_{pct}pct"] = float(np.std(peis))

    return {"summary": summary, "weekly": weekly_results}


def generate_test_weeks(
    start: str, n_weeks: int, freq: str = "W-MON"
) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    """Generate consecutive test week intervals."""
    starts = pd.date_range(start, periods=n_weeks, freq=freq)
    return [(s, s + pd.Timedelta(weeks=1)) for s in starts]
