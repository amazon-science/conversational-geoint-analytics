"""Anomaly scoring — presence, destination, transit time, route deviation."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

from fangorn.roots.geospatial.science.kde.estimator import ProductKDE
from fangorn.roots.geospatial.science.spatial.geo import min_haversine_to_route


def score_presence(
    kde: ProductKDE,
    queries: list[dict[str, Any]],
    sample_size: int = 10_000,
    seed: int = 42,
    _ref_cache: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Score observations by density percentile against a fitted KDE.

    Args:
        kde: Fitted ProductKDE instance.
        queries: List of query dicts (e.g. [{"space": (lat, lon), "time": ts}]).
        sample_size: Reference distribution sample size.
        seed: Random seed.
        _ref_cache: Optional mutable dict for caching reference distribution.

    Returns:
        List of dicts with density and percentile (0-100).
    """
    ref = _build_reference(kde, sample_size, seed, _ref_cache)
    results = []
    for q in queries:
        density = kde.evaluate(q)
        pct = (
            float(np.searchsorted(ref, density) / len(ref) * 100)
            if len(ref) > 0
            else 0.0
        )
        results.append({"density": density, "percentile": round(pct, 2)})
    return results


def score_destination(
    od_matrix: list[list[int]],
    origin: int,
    destination: int,
) -> dict[str, Any]:
    """Score how unusual a destination is given an origin using the OD matrix.

    Args:
        od_matrix: Square (n x n) origin-destination transition counts, as
            produced by ``od_matrix(...)["matrix"]``. Row ``i`` holds the
            departures observed from hotspot ``i``.
        origin: Row index into ``od_matrix``.
        destination: Column index into ``od_matrix``.

    Returns:
        On success, a dict with:

        * ``transition_probability`` (float): fraction of all departures from
            ``origin`` that ended at ``destination``, rounded to 4 decimals.
            ``0.0`` when ``origin`` has no recorded departures.
        * ``transition_count`` (int): count of ``origin`` -> ``destination``
            transitions.
        * ``origin_total_departures`` (int): total count of departures from
            ``origin`` across all destinations (the row sum).
        * ``rank_among_destinations`` (int): 1-based rank of
            ``transition_count`` **ascending**, computed as the number of
            matrix columns with a strictly smaller count plus one. So ``1``
            means no destination is less frequented than this one, and ``n``
            means it is the most frequented. Ranking spans all ``n`` columns,
            including zero-count destinations and the diagonal.
        * ``n_destinations_from_origin`` (int): number of distinct destinations
            with at least one transition from ``origin``.

        On failure, a dict with a single ``error`` key instead of any of the
        above — no exception is raised. This happens when ``origin`` or
        ``destination`` is >= the matrix dimension; ``error`` is a human-readable
        message naming the matrix shape. Callers must check for ``error``
        before reading the scoring keys.
    """
    mat = np.array(od_matrix)
    n = mat.shape[0]
    if origin >= n or destination >= n:
        return {"error": f"Index out of range (matrix is {n}x{n})"}

    row = mat[origin]
    total = int(row.sum())
    count = int(row[destination])
    prob = count / total if total > 0 else 0.0
    rank = int((row < count).sum()) + 1
    n_destinations = int((row > 0).sum())

    return {
        "transition_probability": round(prob, 4),
        "transition_count": count,
        "origin_total_departures": total,
        "rank_among_destinations": rank,
        "n_destinations_from_origin": n_destinations,
    }


def score_transit_time(
    corridors: list[dict[str, Any]],
    origin: int,
    destination: int,
    observed_hours: float,
) -> dict[str, Any]:
    """Score how unusual a transit time is for a given corridor.

    Args:
        corridors: Corridor dicts as produced by ``find_corridors``. The
            corridor matching ``origin``/``destination`` supplies
            ``transit_hours_all``, the list of historical leg durations in
            hours.
        origin: Corridor origin hotspot index.
        destination: Corridor destination hotspot index.
        observed_hours: Transit duration to score, in hours.

    Returns:
        On success, a dict with:

        * ``percentile`` (float): position of ``observed_hours`` in the
            historical distribution, 0-100, computed as the fraction of
            historical durations strictly below it. Rounded to 2 decimals.
        * ``observed_hours`` (float): the ``observed_hours`` argument, rounded
            to 2 decimals.
        * ``median_hours`` (float): median historical transit time in hours.
        * ``p25_hours`` (float): 25th percentile of historical transit times,
            in hours.
        * ``p75_hours`` (float): 75th percentile of historical transit times,
            in hours.
        * ``n_historical`` (int): count of historical transit times used.
        * ``ratio_to_median`` (float | None): ``observed_hours`` divided by the
            historical median (unitless; 1.0 = typical), rounded to 2 decimals.
            ``None`` when the historical median is not positive.

        On failure, a dict whose only key is ``error`` — no exception is
        raised, and none of the keys above are present. Two conditions produce
        it: no corridor in ``corridors`` matches ``origin`` -> ``destination``,
        or the matched corridor has an empty ``transit_hours_all``. The value is
        a human-readable message identifying which. Callers must check for
        ``error`` before reading ``percentile``.
    """
    corridor = _find_corridor(corridors, origin, destination)
    if corridor is None:
        return {"error": f"No corridor found for {origin} -> {destination}"}

    hist = np.array(corridor.get("transit_hours_all", []))
    if len(hist) == 0:
        return {"error": "No historical transit times available"}

    hist_sorted = np.sort(hist)
    pct = float(np.searchsorted(hist_sorted, observed_hours) / len(hist_sorted) * 100)

    return {
        "percentile": round(pct, 2),
        "observed_hours": round(observed_hours, 2),
        "median_hours": round(float(np.median(hist)), 2),
        "p25_hours": round(float(np.percentile(hist, 25)), 2),
        "p75_hours": round(float(np.percentile(hist, 75)), 2),
        "n_historical": len(hist),
        "ratio_to_median": round(observed_hours / float(np.median(hist)), 2)
        if np.median(hist) > 0
        else None,
    }


def score_route_deviation(
    corridors: list[dict[str, Any]],
    origin: int,
    destination: int,
    leg_lats: np.ndarray,
    leg_lons: np.ndarray,
) -> dict[str, Any]:
    """Score how much a leg deviates from the dominant corridor route.

    Each observation in the leg is measured as the minimum haversine distance
    (km) to the nearest waypoint of the corridor's median route.

    Args:
        corridors: Corridor dicts as produced by ``find_corridors``. The
            matching corridor supplies ``route_coords`` (median route waypoints
            as ``[lat, lon]`` degree pairs) and ``leg_deviations_km`` (one
            historical per-leg *mean* deviation in km per leg).
        origin: Corridor origin hotspot index.
        destination: Corridor destination hotspot index.
        leg_lats: Latitudes of the leg's observations, in degrees.
        leg_lons: Longitudes of the leg's observations, in degrees.

    Returns:
        On success, a dict with:

        * ``mean_deviation_km`` (float): mean over the leg's observations of the
            distance to the nearest route waypoint, in km, rounded to 2
            decimals.
        * ``max_deviation_km`` (float): largest single-observation distance to
            the nearest route waypoint, in km, rounded to 2 decimals.
        * ``percentile`` (float | None): position of ``mean_deviation_km``
            among the historical per-leg mean deviations, 0-100, as the fraction
            strictly below it. ``None`` when the corridor carries no
            ``leg_deviations_km`` history.
        * ``n_historical_legs`` (int): count of historical leg deviations used;
            ``0`` when the corridor has no deviation history.
        * ``median_historical_deviation_km`` (float | None): median of the
            historical per-leg mean deviations, in km. ``None`` when there is no
            history.

        On failure, a dict whose only key is ``error`` — no exception is
        raised, and none of the keys above are present. Two conditions produce
        it: no corridor matches ``origin`` -> ``destination``, or the matched
        corridor has empty ``route_coords`` (nothing to measure against). The
        value is a human-readable message identifying which. Note the distinction
        from a missing deviation *history*, which is not an error and instead
        yields ``percentile=None`` with ``n_historical_legs=0``.
    """
    corridor = _find_corridor(corridors, origin, destination)
    if corridor is None:
        return {"error": f"No corridor found for {origin} -> {destination}"}

    route = corridor.get("route_coords", [])
    if not route:
        return {"error": "No route geometry available"}

    route_rad = np.deg2rad(np.array(route))
    pts_rad = np.deg2rad(np.column_stack([leg_lats, leg_lons]))
    ping_dists = min_haversine_to_route(pts_rad, route_rad)

    mean_dev = float(np.mean(ping_dists))
    max_dev = float(np.max(ping_dists))

    hist = np.array(corridor.get("leg_deviations_km", []))
    pct = None
    if len(hist) > 0:
        hist_sorted = np.sort(hist)
        pct = float(np.searchsorted(hist_sorted, mean_dev) / len(hist_sorted) * 100)

    return {
        "mean_deviation_km": round(mean_dev, 2),
        "max_deviation_km": round(max_dev, 2),
        "percentile": round(pct, 2) if pct is not None else None,
        "n_historical_legs": len(hist),
        "median_historical_deviation_km": round(float(np.median(hist)), 2)
        if len(hist) > 0
        else None,
    }


def _build_reference(kde, sample_size, seed, cache):
    if cache is not None and "ref" in cache:
        return cache["ref"]

    rng = np.random.default_rng(seed)
    n = kde.n
    if n == 0:
        return np.array([])

    idx = rng.choice(n, size=min(sample_size, n), replace=False)
    densities = np.empty(len(idx))
    for i, obs_i in enumerate(idx):
        query = {}
        if kde._spatial_key is not None:
            sk = kde.kernels[kde._spatial_key]
            query[kde._spatial_key] = (sk._lats[obs_i], sk._lons[obs_i])
        for name, data in kde.data.items():
            if hasattr(data, "iloc"):
                query[name] = data.iloc[obs_i]
            elif isinstance(data, np.ndarray) and data.ndim == 2:
                query[name] = tuple(data[obs_i])
            else:
                query[name] = data[obs_i]
        densities[i] = kde.evaluate(query)

    ref = np.sort(densities)
    if cache is not None:
        cache["ref"] = ref
    return ref


def _find_corridor(corridors, origin, destination):
    for c in corridors:
        if c["origin"] == origin and c["destination"] == destination:
            return c
    return None


def isolation_forest_features(
    df: pd.DataFrame,
    feature_cols: list[str],
    contamination: float = 0.05,
    random_state: int = 42,
) -> pd.DataFrame:
    """Run Isolation Forest and return anomaly scores.

    Convenience wrapper around sklearn's IsolationForest that adds
    anomaly_score and is_anomaly columns to the DataFrame.

    Args:
        df: DataFrame with feature columns.
        feature_cols: Columns to use as features.
        contamination: Expected proportion of anomalies.
        random_state: Random seed for reproducibility.

    Returns:
        Copy of df with added anomaly_score (-1 to 0, lower = more
        anomalous) and is_anomaly (bool) columns.
    """
    df = df.copy()
    X = df[feature_cols].fillna(0).values

    iso = IsolationForest(
        contamination=contamination,
        random_state=random_state,
        n_estimators=100,
    )
    iso.fit(X)

    df["anomaly_score"] = iso.decision_function(X)
    df["is_anomaly"] = iso.predict(X) == -1
    return df


def zscore_by_cell(
    df: pd.DataFrame,
    value_col: str,
    cell_col: str = "h3_cell",
) -> pd.DataFrame:
    """Compute per-cell z-scores for a value column.

    Each observation is scored relative to the mean/std of its spatial
    cell. Useful for detecting locally unusual values.

    Args:
        df: DataFrame with value and cell columns.
        value_col: Column to z-score.
        cell_col: Spatial cell column for grouping.

    Returns:
        Copy of df with added zscore column.
    """
    df = df.copy()
    stats = df.groupby(cell_col)[value_col].agg(["mean", "std"]).reset_index()
    stats.columns = [cell_col, "_cell_mean", "_cell_std"]
    df = df.merge(stats, on=cell_col, how="left")
    df["zscore"] = (df[value_col] - df["_cell_mean"]) / df["_cell_std"].clip(lower=1e-6)
    df = df.drop(columns=["_cell_mean", "_cell_std"])
    return df
