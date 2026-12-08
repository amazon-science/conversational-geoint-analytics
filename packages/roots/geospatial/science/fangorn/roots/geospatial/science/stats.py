"""Statistical comparison of two distributions or regions."""

from __future__ import annotations

from typing import Any

import numpy as np
from scipy import stats

__all__ = [
    "compare_distributions",
]


def compare_distributions(
    a: np.ndarray,
    b: np.ndarray,
    circular: bool = False,
) -> dict[str, Any]:
    """Compare two samples with nonparametric tests.

    The returned key set depends on ``circular``: the numeric branch reports KS
    and Mann-Whitney results, the circular branch reports Kuiper and circular
    concentration instead. Neither shape is a superset of the other — a caller
    written against one will find keys missing in the other.

    Args:
        a: First sample. Non-finite values are dropped.
        b: Second sample. Non-finite values are dropped.
        circular: If True, use circular statistics (for bearings/angles in
            degrees). This is the only thing that selects between the two
            result shapes below.

    Returns:
        On failure, a single-key dict ``{"error": str}`` returned in band rather
        than raised: ``{"error": "need at least 5 samples in each group"}`` when
        either sample has fewer than 5 finite values. No statistic keys are
        present in that case, so callers must check for ``error`` first.

        On success, always present (units are those of the inputs; degrees when
        ``circular``):

        - ``n_a`` / ``n_b`` (int): Finite sample sizes actually used.
        - ``mean_a`` / ``mean_b`` (float): Arithmetic means. These are linear
          means even when ``circular=True``, where they are misleading across
          the 0/360 wrap — use ``circular_mean_a`` / ``circular_mean_b`` for
          angles.
        - ``median_a`` / ``median_b`` (float): Linear medians, same caveat.
        - ``std_a`` / ``std_b`` (float): Sample standard deviations (ddof=1),
          linear, same caveat.
        - ``median_diff`` (float): ``median_b - median_a``, so positive means
          ``b`` sits higher.
        - ``median_ratio`` (float, 3 dp): ``median_b / median_a``. **Omitted**
          when ``median_a == 0``.

        Only when ``circular=False``:

        - ``ks_statistic`` (float in [0, 1]): Two-sample Kolmogorov-Smirnov D,
          the largest absolute gap between the two empirical CDFs.
        - ``ks_pvalue`` (float in [0, 1]): Two-sided p-value for that D; small
          means the distributions differ.
        - ``mannwhitney_U`` (float): Mann-Whitney U statistic with ``a`` as the
          first sample, i.e. the number of (a, b) pairs where a > b, counting
          ties as 0.5. Ranges from 0 to ``n_a * n_b``.
        - ``mannwhitney_pvalue`` (float in [0, 1]): Two-sided p-value for U.
        - ``rank_biserial`` (float in [-1, 1]): Rank-biserial effect size
          computed as ``1 - 2U / (n_a * n_b)``. Note the sign convention: this
          is the negative of the common ``2U/(n_a*n_b) - 1`` form, so it is
          **+1 when every b exceeds every a**, -1 when every a exceeds every b,
          and 0 for complete overlap — the same direction as ``median_diff``.

        Only when ``circular=True`` (no KS or Mann-Whitney keys at all):

        - ``circular_mean_a`` / ``circular_mean_b`` (float in [0, 360)): Mean
          direction in degrees, from the mean resultant vector.
        - ``R1_a`` / ``R1_b`` (float in [0, 1]): First-order mean resultant
          length — the concentration of each sample. 0 means uniformly spread
          around the circle, 1 means every value is identical. This is the
          unimodal (R1) measure; it is near 0 for an axial/bidirectional sample
          such as a two-way shipping lane, which an R2 measure would flag as
          concentrated. R2 is not computed here.
        - ``kuiper_D`` (float in [0, 2]): Two-sample Kuiper statistic, the
          rotation-invariant circular analogue of KS:
          ``max(F_a - F_b) - min(F_a - F_b)``, i.e. D+ plus D-. 0 means
          identical empirical distributions; larger means more separation. No
          p-value is produced. **Omitted** if the computation raises, which is
          swallowed silently.
    """
    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    a = a[np.isfinite(a)]
    b = b[np.isfinite(b)]

    if len(a) < 5 or len(b) < 5:
        return {"error": "need at least 5 samples in each group"}

    result: dict[str, Any] = {
        "n_a": len(a),
        "n_b": len(b),
        "mean_a": float(np.mean(a)),
        "mean_b": float(np.mean(b)),
        "median_a": float(np.median(a)),
        "median_b": float(np.median(b)),
        "std_a": float(np.std(a, ddof=1)),
        "std_b": float(np.std(b, ddof=1)),
    }

    if circular:
        a_rad, b_rad = np.deg2rad(a), np.deg2rad(b)
        result["circular_mean_a"] = float(
            np.rad2deg(np.arctan2(np.mean(np.sin(a_rad)), np.mean(np.cos(a_rad)))) % 360
        )
        result["circular_mean_b"] = float(
            np.rad2deg(np.arctan2(np.mean(np.sin(b_rad)), np.mean(np.cos(b_rad)))) % 360
        )
        result["R1_a"] = float(
            np.sqrt(np.mean(np.cos(a_rad)) ** 2 + np.mean(np.sin(a_rad)) ** 2)
        )
        result["R1_b"] = float(
            np.sqrt(np.mean(np.cos(b_rad)) ** 2 + np.mean(np.sin(b_rad)) ** 2)
        )
        # Kuiper two-sample test (circular KS analog)
        try:
            combined = np.sort(
                np.concatenate([a_rad % (2 * np.pi), b_rad % (2 * np.pi)])
            )
            n1, n2 = len(a), len(b)
            ecdf_a = (
                np.searchsorted(np.sort(a_rad % (2 * np.pi)), combined, side="right")
                / n1
            )
            ecdf_b = (
                np.searchsorted(np.sort(b_rad % (2 * np.pi)), combined, side="right")
                / n2
            )
            diff = ecdf_a - ecdf_b
            result["kuiper_D"] = float(np.max(diff) - np.min(diff))
        except Exception:  # nosec B110
            pass
    else:
        ks_stat, ks_p = stats.ks_2samp(a, b)
        result["ks_statistic"] = float(ks_stat)
        result["ks_pvalue"] = float(ks_p)
        u_stat, u_p = stats.mannwhitneyu(a, b, alternative="two-sided")
        result["mannwhitney_U"] = float(u_stat)
        result["mannwhitney_pvalue"] = float(u_p)
        result["rank_biserial"] = float(1 - 2 * u_stat / (len(a) * len(b)))

    result["median_diff"] = float(np.median(b) - np.median(a))
    if np.median(a) != 0:
        result["median_ratio"] = round(float(np.median(b) / np.median(a)), 3)

    return result
