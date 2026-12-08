"""Evaluation metrics for trajectory prediction.

All distances are in kilometers using the haversine formula.
"""

from __future__ import annotations

import numpy as np

from fangorn.roots.geospatial.science.spatial.geo import haversine


def ade(
    positions: list[tuple[float, float]],
    truth_positions: list[tuple[float, float]],
    steps: int | None = None,
) -> float:
    """Average Displacement Error: mean distance to truth along the predicted path.

    Where :func:`fde` scores one endpoint, this averages every scored step, so a prediction
    that ends in the right place after wandering is penalised for the wandering.

    Args:
        positions: A branch's positions **including the origin at index 0**, so prediction
            step *k* is ``positions[k]``. Same convention as :func:`fde`; an origin-stripped
            list shifts every comparison by one step.
        truth_positions: Ground truth per step, so step *k* is ``truth_positions[k - 1]``.
        steps: Average over steps 1..``steps``. ``None`` uses every step both sequences
            support. ADE at 3 hours is the mean over the steps up to it, not the error at it.

    Returns:
        Mean haversine distance in km, or ``nan`` when the request cannot be met — an empty
        comparison, or ``steps`` beyond what the path supports. ``nan`` rather than 0.0 or a
        shorter average, so a skipped evaluation cannot read as a good result.
    """
    available = min(len(positions) - 1, len(truth_positions))
    if steps is None:
        n = available
    elif steps > available:
        return float("nan")
    else:
        n = steps
    if n < 1:
        return float("nan")
    errors = [
        haversine(
            positions[k][0],
            positions[k][1],
            truth_positions[k - 1][0],
            truth_positions[k - 1][1],
        )
        for k in range(1, n + 1)
    ]
    return float(np.mean(errors))


def top1_ade(
    branches: list,
    truth_positions: list[tuple[float, float]],
    steps: int | None = None,
) -> float:
    """ADE of the highest-ranked branch.

    Both inference modes return branches sorted by cumulative log-density, so the top-1
    prediction is ``branches[0]``.
    """
    if not branches:
        return float("nan")
    return ade(branches[0].positions, truth_positions, steps)


def best_of_n_ade(
    branches: list,
    truth_positions: list[tuple[float, float]],
    steps: int | None = None,
) -> float:
    """Best-of-N ADE: the lowest whole-path error among N branches.

    **Path-level, and that distinction is the whole point.** Each branch is scored over its
    entire path and the minimum of those scores is returned. The tempting alternative — take
    the minimum error at each step independently — describes an oracle that switches branches
    mid-trajectory and reports a number no single prediction achieved. It is always lower,
    and it is not a prediction error.

    Args:
        branches: Objects exposing ``.positions``.
        truth_positions: Ground truth per prediction step.
        steps: Average over steps 1..``steps``, or every available step when ``None``.

    Returns:
        Minimum whole-path ADE in km, or ``inf`` when no branch can be scored.
    """
    scores = [ade(b.positions, truth_positions, steps) for b in branches]
    scores = [s for s in scores if s == s]  # drop nan
    return float(min(scores)) if scores else float("inf")


def ade_by_step(
    branches: list,
    truth_positions: list[tuple[float, float]],
    steps: tuple[int, ...] | list[int],
) -> dict[int, dict[str, float]]:
    """Top-1 and best-of-N ADE at each requested horizon.

    ADE at step *k* averages steps 1..*k*, so entries are cumulative rather than
    independent: the value at step 3 includes the error at steps 1 and 2. Keyed by step
    index, leaving duration labelling to the caller, as with :func:`fde_by_step`.
    """
    out: dict[int, dict[str, float]] = {}
    for step in steps:
        top1 = top1_ade(branches, truth_positions, step)
        best = best_of_n_ade(branches, truth_positions, step)
        if top1 == top1 and best != float("inf"):
            out[int(step)] = {"top1": top1, "best_of_n": best}
    return out


def fde(
    positions: list[tuple[float, float]],
    truth_positions: list[tuple[float, float]],
    step: int,
) -> float:
    """Final Displacement Error: distance to truth at one prediction step.

    Args:
        positions: A branch's positions **including the origin at index 0**, so step *k* is
            ``positions[k]``. An origin-stripped list would score the wrong step.
        truth_positions: Ground truth per step, so step *k* is ``truth_positions[k - 1]``.
        step: Which prediction step to score, 1-indexed.

    Returns:
        Haversine distance in km, or ``nan`` if either sequence is too short to reach
        ``step`` — never a silently substituted nearer step.
    """
    if step < 1 or step >= len(positions) or step > len(truth_positions):
        return float("nan")
    truth_lat, truth_lon = truth_positions[step - 1]
    return float(
        haversine(positions[step][0], positions[step][1], truth_lat, truth_lon)
    )


def best_of_n_fde(
    branches: list,
    truth_positions: list[tuple[float, float]],
    step: int,
) -> float:
    """Best-of-N FDE: the closest of N branches at one prediction step.

    The standard multi-modal measure -- a predictor offering several plausible routes is
    credited for covering the one taken. Quote it beside top-1 rather than alone, since a
    method can buy best-of-N coverage at the cost of its ranked prediction.

    Args:
        branches: Branch objects, each carrying ``positions`` **including the origin at
            index 0**, the same convention as :func:`fde`.
        truth_positions: Ground truth per step, so step *k* is ``truth_positions[k - 1]``.
        step: Which prediction step to score, 1-indexed.

    Returns:
        The smallest haversine distance in km across branches, or ``inf`` if no branch
        reaches ``step``.
    """
    errors = [
        fde(b.positions, truth_positions, step)
        for b in branches
        if len(b.positions) > step
    ]
    errors = [e for e in errors if e == e]  # drop nan
    return float(min(errors)) if errors else float("inf")


def top1_fde(
    branches: list,
    truth_positions: list[tuple[float, float]],
    step: int,
) -> float:
    """FDE of the highest-ranked branch.

    Both inference modes return branches sorted by cumulative log-density, so the top-1
    prediction is ``branches[0]``. Reported alongside best-of-N because the two measure
    different things: a diversity mechanism improves best-of-N while costing top-1.
    """
    if not branches:
        return float("nan")
    return fde(branches[0].positions, truth_positions, step)


def fde_by_step(
    branches: list,
    truth_positions: list[tuple[float, float]],
    steps: tuple[int, ...] | list[int],
) -> dict[int, dict[str, float]]:
    """Top-1 and best-of-N FDE at each requested step.

    Keyed by step index rather than by a duration label: how long a step represents is a
    property of the transition table, not of the metric, so labelling is left to the caller.
    """
    out: dict[int, dict[str, float]] = {}
    for step in steps:
        top1 = top1_fde(branches, truth_positions, step)
        best = best_of_n_fde(branches, truth_positions, step)
        if top1 == top1 and best != float("inf"):
            out[int(step)] = {"top1": top1, "best_of_n": best}
    return out


def crps_energy(
    sample_lats: np.ndarray,
    sample_lons: np.ndarray,
    truth_lat: float,
    truth_lon: float,
    weights: np.ndarray | None = None,
) -> float:
    """Energy score (multivariate CRPS): E[||X-y||] - 0.5*E[||X-X'||].

    The norm is haversine distance, so the score is in kilometres and reduces to the ordinary
    CRPS in one dimension.

    This is proper **for samples drawn from the predictive distribution**. Applied to a set
    chosen some other way -- the top-N modes of a beam search, or a repulsion-thinned subset --
    it still returns a number, but that number no longer measures calibration.

    Args:
        sample_lats: Predicted latitudes, one per sample.
        sample_lons: Predicted longitudes, one per sample.
        truth_lat: Ground truth latitude.
        truth_lon: Ground truth longitude.
        weights: Optional sample weights, normalised internally. Omit for an equally weighted
            ensemble, which uses the unbiased pair estimator dividing by ``n(n-1)``; supplying
            weights switches to the plug-in double sum, biased towards rewarding
            under-dispersion.

    Returns:
        Energy score in km. Lower is better. ``nan`` for an empty ensemble.
    """
    sample_lats = np.asarray(sample_lats, dtype=float)
    sample_lons = np.asarray(sample_lons, dtype=float)
    n = len(sample_lats)
    if n == 0:
        return float("nan")

    if weights is None:
        e_xy = float(np.mean(haversine(sample_lats, sample_lons, truth_lat, truth_lon)))
    else:
        w = np.asarray(weights, dtype=float)
        if len(w) != n:
            raise ValueError(f"weights has length {len(w)} but there are {n} samples")
        if np.any(w < 0):
            raise ValueError("weights must be non-negative")
        total = w.sum()
        if total <= 0:
            raise ValueError("weights must not sum to zero")
        w = w / total
        e_xy = float(w @ haversine(sample_lats, sample_lons, truth_lat, truth_lon))

    if n == 1:
        # One sample has no spread, so the score is just the distance to truth.
        return e_xy

    pair = haversine(
        sample_lats[:, None],
        sample_lons[:, None],
        sample_lats[None, :],
        sample_lons[None, :],
    )
    if weights is None:
        # Unbiased: the diagonal is zero, so summing all pairs and dividing by
        # n(n-1) already excludes it.
        e_xx = float(pair.sum() / (n * (n - 1)))
    else:
        e_xx = float(w @ pair @ w)
    return e_xy - 0.5 * e_xx
