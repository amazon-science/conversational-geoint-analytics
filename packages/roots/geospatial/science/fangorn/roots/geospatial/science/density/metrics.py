"""Evaluation metrics for spatiotemporal KDE.

- PAI (Predictive Accuracy Index): hit rate / area fraction at a given coverage
- PEI (Prediction Efficiency Index): captured events / most capturable in that
  area, so 1.0 is the best possible allocation and the scale is bounded
- ST-PAI: Spatiotemporal PAI using grid cells × time bins
- Temporal discrimination AUC: ability to distinguish peak vs trough times

PAI and PEI answer different questions and are meant to be read together. PAI is
"how many times better than chance?", unbounded above and inflated at small
coverage. PEI is "how close to the best achievable with this much area?", where
1.0 is unimprovable — a model can have a high PAI and a poor PEI when events are
concentrated in far fewer cells than the coverage budget allows.

There is no FAI here. It was reported as an accuracy measure but was extremal at
chance performance in both places it was implemented, so it ranked a coin-flip
model above a perfect one; ``pei`` replaces it. See ``pei`` for the arithmetic and
why the published definition could not simply be adopted.

Non-finite density
------------------
``pai``, ``hit_rate`` and ``pei`` refuse non-finite density by default rather
than ranking it. NumPy sorts NaN to the end ascending, so a descending sort put
it *first*: a NaN cell was selected as the top hotspot ahead of every real one
and the metric reported a near-zero score for an accurate model. Pass
``on_non_finite="exclude"`` to evaluate the finite subset instead; the excluded
cell and event counts are then reported as a warning.

``temporal_discrimination_auc`` already refuses NaN, by way of scikit-learn.
``log_density_lift`` is the exception: its ``> 0`` mask drops non-finite values
silently, because the logarithm requires strictly positive input regardless, so
the filtering there is a domain requirement rather than a policy on NaN.

Ties in density
---------------
Cell order is an artefact of grid flattening, so a metric must not depend on it.
When equal densities straddle the top-K boundary, the tied group contributes
pro rata — the expected share under a uniform random choice among the tied cells
— instead of letting the sort pick arbitrary winners. Without it, shuffling the
cells of one fixture moved ``hit_rate`` between 0.2 and 0.6.
"""

from __future__ import annotations

import warnings

import numpy as np
from sklearn.metrics import roc_auc_score

_NON_FINITE_POLICIES = ("raise", "exclude")


def _screen_and_size(
    density: np.ndarray,
    test_counts: np.ndarray,
    coverage: float,
    on_non_finite: str,
) -> tuple[np.ndarray, np.ndarray, int]:
    """Validate inputs, apply the non-finite policy, and size the selection.

    Args:
        density: Predicted density per cell.
        test_counts: Actual event counts per cell, aligned with ``density``.
        coverage: Fraction of cells to select as hotspots.
        on_non_finite: ``"raise"`` to refuse non-finite density, ``"exclude"`` to
            drop those cells and evaluate the finite subset.

    Returns:
        Tuple of the density, the counts and the number of cells to select. The
        arrays are the finite subset under the ``"exclude"`` policy, and the
        count is sized against them so coverage measures the area actually
        scored. ``n_top`` is zero only when no cells remain.

    Raises:
        ValueError: If ``on_non_finite`` is not a known policy, if the two arrays
            disagree in length, or if density holds non-finite values under the
            ``"raise"`` policy.
    """
    if on_non_finite not in _NON_FINITE_POLICIES:
        raise ValueError(
            f"Unknown on_non_finite policy {on_non_finite!r}. "
            f"Valid policies: {', '.join(_NON_FINITE_POLICIES)}."
        )

    density = np.asarray(density, dtype=float)
    test_counts = np.asarray(test_counts, dtype=float)
    if density.shape != test_counts.shape:
        raise ValueError(
            f"density and test_counts must be aligned per cell, got shapes "
            f"{density.shape} and {test_counts.shape}."
        )

    finite = np.isfinite(density)
    n_excluded = int((~finite).sum())
    if n_excluded:
        excluded_events = float(test_counts[~finite].sum())
        if on_non_finite == "raise":
            raise ValueError(
                f"density holds {n_excluded} non-finite value(s) of "
                f"{density.size}, which cannot be ranked — a descending sort "
                f"places NaN first, so those cells would be selected as the top "
                f"hotspots. They hold {excluded_events:g} of "
                f"{test_counts.sum():g} test events. Pass "
                f'on_non_finite="exclude" to evaluate the finite subset.'
            )
        warnings.warn(
            f"Excluded {n_excluded} of {density.size} cells with non-finite "
            f"density, along with the {excluded_events:g} of "
            f"{test_counts.sum():g} test events they hold. Coverage is now "
            f"measured against the {int(finite.sum())} cells that were scored.",
            RuntimeWarning,
            stacklevel=4,
        )
        density = density[finite]
        test_counts = test_counts[finite]

    n_cells = density.size
    n_top = min(n_cells, max(1, int(n_cells * coverage))) if n_cells else 0
    return density, test_counts, n_top


def _expected_capture(
    density: np.ndarray, test_counts: np.ndarray, n_top: int
) -> float:
    """Events captured by the ``n_top`` densest cells, ties settled by expectation.

    Cell order is an artefact of grid flattening, so the result must not depend on
    it. Cells strictly denser than the cut are taken whole; the tied group
    spanning the cut contributes the fraction of itself that fits, which is the
    expected capture under a uniform random choice among the tied cells. With no
    tie at the cut this is exactly the top-K sum.

    Args:
        density: Predicted density per cell, all finite.
        test_counts: Actual event counts per cell, aligned with ``density``.
        n_top: Number of cells to select.

    Returns:
        Expected number of events captured.
    """
    cut = np.partition(density, density.size - n_top)[density.size - n_top]
    above = density > cut
    tied = density == cut
    captured = test_counts[above].sum()
    room = n_top - int(above.sum())
    n_tied = int(tied.sum())
    if room > 0 and n_tied > 0:
        captured += (room / n_tied) * test_counts[tied].sum()
    return float(captured)


def _top_k_event_share(
    density: np.ndarray,
    test_counts: np.ndarray,
    coverage: float,
    on_non_finite: str,
) -> tuple[float, float]:
    """Share of test events falling in the top-``coverage`` cells by density.

    Shared by ``pai``, ``hit_rate`` and ``pei`` so they cannot drift apart in how
    they rank, exclude or break ties.

    Args:
        density: Predicted density per cell.
        test_counts: Actual event counts per cell, aligned with ``density``.
        coverage: Fraction of cells to select as hotspots.
        on_non_finite: ``"raise"`` to refuse non-finite density, ``"exclude"`` to
            drop those cells and evaluate the finite subset.

    Returns:
        Tuple of the event share in [0, 1] and the coverage the selection
        actually realised — ``n_top / n_cells``. The realised value is returned
        from here rather than recomputed by callers because the cell count is the
        post-exclusion one and ``n_top`` is floored and truncated, so neither is
        recoverable from ``coverage`` alone. Both are zero when no cells
        remain; the share alone is zero when no events remain to attribute.

    Raises:
        ValueError: If the inputs fail the checks in ``_screen_and_size``.
    """
    density, test_counts, n_top = _screen_and_size(
        density, test_counts, coverage, on_non_finite
    )
    if n_top == 0:
        return 0.0, 0.0
    realised_coverage = n_top / density.size
    total_events = test_counts.sum()
    if total_events <= 0:
        return 0.0, realised_coverage
    return (
        _expected_capture(density, test_counts, n_top) / total_events,
        realised_coverage,
    )


def pai(
    density: np.ndarray,
    test_counts: np.ndarray,
    coverage: float = 0.05,
    *,
    on_non_finite: str = "raise",
) -> float:
    """Predictive Accuracy Index at a given area coverage.

    PAI = (hits in top-K cells / total hits) / (K / N)

    Higher is better. PAI=1 means no better than random.

    The denominator is the area the selection *realised*, ``K / N``, not the
    ``coverage`` requested. The two differ whenever ``n_cells * coverage`` is not
    a whole number, because the selection floors at one cell and truncates
    otherwise, and under ``on_non_finite="exclude"`` ``N`` is the surviving cell
    count. Dividing by the requested value made PAI disagree with the formula
    above and with itself across grid sizes: on a 10-cell grid at 5% coverage one
    cell is selected — 10% of the area — so a perfect forecast reported 20.0
    where its ceiling is 10.0. Truncation skews the other way, reporting
    below the true value. Ties at the selection boundary are settled by
    expectation, so the numerator is order-independent.

    Args:
        density: Predicted density per cell (1D array, same shape as test_counts).
        test_counts: Actual event counts per cell in the test period.
        coverage: Fraction of cells to select as "hotspots" (e.g., 0.05 = top 5%).
        on_non_finite: ``"raise"`` (default) to refuse non-finite density,
            ``"exclude"`` to drop those cells, warn with the excluded cell and
            event counts, and measure coverage against the cells that remain.

    Returns:
        PAI score. Zero when no test events remain to attribute, and when no
        cells remain to score.

    Raises:
        ValueError: Under the default policy when density holds non-finite
            values, or when the arrays are misaligned.
    """
    if coverage <= 0:
        return 0.0
    share, realised_coverage = _top_k_event_share(
        density, test_counts, coverage, on_non_finite
    )
    if realised_coverage <= 0:
        return 0.0
    return float(share / realised_coverage)


def hit_rate(
    density: np.ndarray,
    test_counts: np.ndarray,
    coverage: float = 0.05,
    *,
    on_non_finite: str = "raise",
) -> float:
    """Fraction of test events captured in the top-coverage cells.

    Args:
        density: Predicted density per cell.
        test_counts: Actual event counts per cell.
        coverage: Fraction of cells to select.
        on_non_finite: ``"raise"`` (default) to refuse non-finite density,
            ``"exclude"`` to drop those cells and warn with the counts.

    Returns:
        Hit rate in [0, 1].

    Raises:
        ValueError: Under the default policy when density holds non-finite
            values, or when the arrays are misaligned.
    """
    return _top_k_event_share(density, test_counts, coverage, on_non_finite)[0]


def pei(
    density: np.ndarray,
    test_counts: np.ndarray,
    coverage: float = 0.20,
    *,
    on_non_finite: str = "raise",
) -> float:
    """Prediction Efficiency Index: captured events over the most capturable.

    PEI = (events in the top-K densest cells) / (events in the K busiest cells)

    Higher is better, bounded to [0, 1], and 1.0 means the selected cells captured
    every event that *any* K cells could have captured. Unlike PAI it is not
    open-ended, so it answers "how close to the best possible allocation of this
    much area?" rather than "how many times better than chance?".

    This replaces the former ``fai`` ("Forecast Accuracy Index"), which was
    reported as an accuracy measure but was extremal at chance performance: it
    computed ``|1 - hit_rate/coverage|`` and so read 0 — its best value under
    "lower is better" — exactly when the hit rate equalled the area fraction. A
    perfect model scored 4.0 at 20% coverage and a coin-flip model scored 0.0.
    ``_experiment/eval_hu.py`` used the additive form ``1 - |hit_rate - coverage|``
    with the same defect mirrored, reading 1.0 at chance and falling with
    skill. Neither can be the published FAI: Hu et al. (2023) report a
    *lower* ``abs(1 - FAI)`` and a *higher* FPI as simultaneous improvements,
    which is impossible for a quantity that is extremal at chance, so the
    published figure must be one whose ideal genuinely is 1. That paper is
    paywalled and no citing source restates the formula, so rather than guess at
    it this uses the efficiency index the same literature pairs with PAI, whose
    ideal is 1 by construction.

    Args:
        density: Predicted density per cell.
        test_counts: Actual event counts per cell.
        coverage: Fraction of cells to select as hotspots.
        on_non_finite: ``"raise"`` (default) to refuse non-finite density,
            ``"exclude"`` to drop those cells and warn with the counts.

    Returns:
        PEI in [0, 1]. Zero when no test events remain to attribute, since no
        allocation could have captured anything.

    Raises:
        ValueError: Under the default policy when density holds non-finite
            values, or when the arrays are misaligned.
    """
    if coverage <= 0:
        return 0.0
    density, test_counts, n_top = _screen_and_size(
        density, test_counts, coverage, on_non_finite
    )
    if n_top == 0:
        return 0.0
    # The benchmark is the same area spent perfectly: the K busiest cells. Ties in
    # the counts need no care here, because any K-subset of equally busy cells
    # sums to the same total.
    best_possible = float(np.sort(test_counts)[-n_top:].sum())
    if best_possible <= 0:
        return 0.0
    return _expected_capture(density, test_counts, n_top) / best_possible


def temporal_discrimination_auc(
    peak_scores: np.ndarray,
    trough_scores: np.ndarray,
) -> float:
    """AUC for distinguishing peak-time from trough-time observations.

    A KDE with good temporal awareness should assign higher density to
    observations at peak times than trough times. AUC=0.5 means no temporal
    discrimination; AUC=1.0 means perfect separation.

    Args:
        peak_scores: KDE density scores for peak-time observations.
        trough_scores: KDE density scores for trough-time observations.

    Returns:
        ROC AUC score.
    """
    y_true = np.concatenate([np.ones(len(peak_scores)), np.zeros(len(trough_scores))])
    y_scores = np.concatenate([peak_scores, trough_scores])
    if len(np.unique(y_true)) < 2 or np.all(y_scores == y_scores[0]):
        return 0.5
    return float(roc_auc_score(y_true, y_scores))


def log_density_lift(
    scores_with_temporal: np.ndarray,
    scores_spatial_only: np.ndarray,
) -> float:
    """Mean log-density improvement from adding temporal modulation.

    Positive means temporal modulation increases density at test points.

    Args:
        scores_with_temporal: KDE scores with temporal kernel.
        scores_spatial_only: KDE scores with spatial kernel only.

    Returns:
        Mean log-ratio (ln(with_temporal / spatial_only)).
    """
    valid = (scores_with_temporal > 0) & (scores_spatial_only > 0)
    if not valid.any():
        return 0.0
    ratio = scores_with_temporal[valid] / scores_spatial_only[valid]
    return float(np.mean(np.log(ratio)))
