"""Entity-level behavioral analysis — visit patterns, scheduling, anomaly scoring."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science.schema import TrackSchema, resolve_col
from fangorn.roots.geospatial.science.signal import analyze_periodicity


def profile_entity(
    visits_df: pd.DataFrame,
    entity_id: str,
    tracks_df: pd.DataFrame | None = None,
    entity_id_col: str | None = None,
    speed_col: str | None = None,
) -> dict[str, Any]:
    """Comprehensive behavioral profile for a single entity.

    ``visits_df`` is read with **hardcoded** column names — ``"entity_id"``,
    ``"entry_time"``, ``"exit_time"``, ``"hotspot_index"``, ``"dwell_hours"``
    and ``"track_id"`` — so it must be a ``tag_visits`` frame with those exact
    names. The ``schema`` and ``*_col`` overrides apply only to ``tracks_df``.

    Args:
        visits_df: Output of tag_visits, with the hardcoded columns above.
        entity_id: Entity identifier to profile, matched against
            ``visits_df["entity_id"]``.
        tracks_df: Optional segmented tracks for kinematic stats.
        entity_id_col: Entity column in ``tracks_df`` — never in ``visits_df``.
            Omit it and tracks are joined by ``track_id`` instead, which is
            equally correct. Falls back to the package default column name.
        speed_col: Speed column in ``tracks_df``, falling back to the package
            default. When the column is absent, the ``speed`` block is omitted
            from the result.

    Returns:
        On success, a dict with:

        * ``entity_id`` (str): the ``entity_id`` argument, echoed back.
        * ``n_visits`` (int): count of visit rows for the entity.
        * ``n_hotspots_visited`` (int): count of distinct ``hotspot_index``
            values visited.
        * ``first_seen`` (str): earliest ``entry_time``, stringified.
        * ``last_seen`` (str): latest ``exit_time``, stringified.
        * ``active_days`` (float): span from first ``entry_time`` to last
            ``exit_time`` in days, rounded to 1 decimal.
        * ``hotspot_visits`` (list[dict]): one entry per visited hotspot,
            ordered by visit count descending, each with ``hotspot_index``
            (int), ``count`` (int) and ``fraction`` (float, share of the
            entity's visits, 0-1, rounded to 3 decimals).
        * ``dwell`` (dict): dwell-time summary from ``dwell_hours`` with
            ``median_hours``, ``mean_hours`` (floats, 2 decimals) and
            ``std_hours`` (sample standard deviation in hours, ``0`` for a
            single visit).
        * ``intervals`` (dict): present only when the entity has >= 2 visits.
            Gaps between consecutive ``entry_time`` values, truncated to whole
            hours, summarised as ``median_hours`` and ``mean_hours`` (floats, 1
            decimal), ``cv`` (coefficient of variation, unitless, 3 decimals)
            and ``regularity`` ("regular" for cv < 0.3, "semi-regular" for
            cv < 0.7, else "irregular"). With >= 7 visits and a detected cycle
            it also carries ``detected_period_hours`` (float, hours, 1 decimal)
            and ``period_pvalue`` (permutation-test p-value, 0-1, 4 decimals).
        * ``speed`` (dict): present only when ``tracks_df`` is given and its
            speed column resolves, with ``median``, ``p25`` and ``p75`` in the
            source frame's speed units (2 decimals).

        On failure, a dict whose only key is ``error`` — no exception is raised,
        and none of the keys above are present. It occurs when ``visits_df``
        contains no rows for ``entity_id``; the value is a human-readable
        message naming the entity. Callers must check for ``error`` before
        reading ``n_visits`` or any other key.
    """
    base = TrackSchema()
    eid_col = entity_id_col or base.entity_id
    spd_col = speed_col or base.speed
    ev = visits_df[visits_df["entity_id"] == entity_id].sort_values("entry_time")
    if ev.empty:
        return {"error": f"No visits found for entity '{entity_id}'"}

    result: dict[str, Any] = {
        "entity_id": entity_id,
        "n_visits": len(ev),
        "n_hotspots_visited": int(ev["hotspot_index"].nunique()),
        "first_seen": str(ev["entry_time"].min()),
        "last_seen": str(ev["exit_time"].max()),
        "active_days": round(
            (ev["exit_time"].max() - ev["entry_time"].min()).total_seconds() / 86400, 1
        ),
    }

    hs_counts = ev["hotspot_index"].value_counts()
    result["hotspot_visits"] = [
        {
            "hotspot_index": int(idx),
            "count": int(cnt),
            "fraction": round(cnt / len(ev), 3),
        }
        for idx, cnt in hs_counts.items()
    ]

    dwell = ev["dwell_hours"].values
    result["dwell"] = {
        "median_hours": round(float(np.median(dwell)), 2),
        "mean_hours": round(float(np.mean(dwell)), 2),
        "std_hours": round(float(np.std(dwell, ddof=1)), 2) if len(dwell) > 1 else 0,
    }

    if len(ev) >= 2:
        intervals = (
            np.diff(ev["entry_time"].values).astype("timedelta64[h]").astype(float)
        )
        cv = (
            float(np.std(intervals, ddof=1) / np.mean(intervals))
            if np.mean(intervals) > 0
            else 0
        )
        result["intervals"] = {
            "median_hours": round(float(np.median(intervals)), 1),
            "mean_hours": round(float(np.mean(intervals)), 1),
            "cv": round(cv, 3),
            "regularity": "regular"
            if cv < 0.3
            else "semi-regular"
            if cv < 0.7
            else "irregular",
        }
        if len(intervals) >= 6:
            r = analyze_periodicity(
                intervals, stride_hours=float(np.median(intervals)), n_permutations=99
            )
            if r["n_periods"] > 0:
                top = r["periods"].iloc[0]
                result["intervals"]["detected_period_hours"] = round(
                    float(top["period_hours"]), 1
                )
                result["intervals"]["period_pvalue"] = round(float(top["pvalue"]), 4)

    if tracks_df is not None:
        # Both columns are optional here — the code falls back to a track-id
        # join when the entity column is absent, and only reads speed when the
        # column exists (guarded below).
        resolved_eid = resolve_col(tracks_df, eid_col, required=False)
        entity_tracks = (
            tracks_df[tracks_df[resolved_eid] == entity_id]
            if resolved_eid in tracks_df.columns
            else pd.DataFrame()
        )
        if entity_tracks.empty:
            track_ids = ev["track_id"].astype("int64").unique()
            entity_tracks = tracks_df[
                tracks_df["track_id"].astype("int64").isin(track_ids)
            ]
        resolved_spd = resolve_col(entity_tracks, spd_col, required=False)
        if not entity_tracks.empty and resolved_spd in entity_tracks.columns:
            speeds = entity_tracks[resolved_spd].dropna().values
            if len(speeds) > 0:
                result["speed"] = {
                    "median": round(float(np.median(speeds)), 2),
                    "p25": round(float(np.percentile(speeds, 25)), 2),
                    "p75": round(float(np.percentile(speeds, 75)), 2),
                }

    return result


def score_entity_population(
    visits_df: pd.DataFrame,
    tracks_df: pd.DataFrame | None = None,
    min_visits: int = 3,
    speed_col: str | None = None,
) -> pd.DataFrame:
    """Score all entities against the population on behavioral dimensions.

    Like ``profile_entity``, ``visits_df`` is read with **hardcoded** column
    names — ``"entity_id"``, ``"entry_time"``, ``"exit_time"``,
    ``"hotspot_index"``, ``"dwell_hours"`` and ``"track_id"``. The ``*_col``
    overrides apply only to ``tracks_df``.

    Args:
        visits_df: Output of tag_visits, with the hardcoded columns above.
        tracks_df: Optional segmented tracks for kinematic stats.
        min_visits: Minimum visits to include an entity.
        speed_col: Speed column in ``tracks_df``, falling back to the package
            default. When the column is absent, the speed dimension is dropped
            from the scoring.

    Returns:
        DataFrame with one row per entity, percentile columns, and composite_score.
        Empty DataFrame when no entity meets ``min_visits``.
    """
    base = TrackSchema()
    spd_col = speed_col or base.speed
    g = visits_df.groupby("entity_id")
    entities = g.agg(
        n_visits=("hotspot_index", "count"),
        n_hotspots=("hotspot_index", "nunique"),
        median_dwell=("dwell_hours", "median"),
        first_seen=("entry_time", "min"),
        last_seen=("exit_time", "max"),
    )
    entities = entities[entities["n_visits"] >= min_visits].copy()
    if entities.empty:
        return pd.DataFrame()

    def _interval_cv(grp):
        times = grp["entry_time"].sort_values().values
        if len(times) < 2:
            return np.nan
        intervals = np.diff(times).astype("timedelta64[h]").astype(float)
        return (
            float(np.std(intervals, ddof=1) / np.mean(intervals))
            if np.mean(intervals) > 0
            else 0
        )

    entities["interval_cv"] = g.apply(_interval_cv, include_groups=False)

    def _entropy(grp):
        counts = grp["hotspot_index"].value_counts(normalize=True).values
        return float(-np.sum(counts * np.log(counts + 1e-10)))

    entities["route_entropy"] = g.apply(_entropy, include_groups=False)

    if tracks_df is not None:
        # speed is optional — population speed stats are added only when present.
        resolved_spd = resolve_col(tracks_df, spd_col, required=False)
        if resolved_spd in tracks_df.columns:
            track_ids_per_entity = (
                visits_df
                .groupby("entity_id")["track_id"]
                .apply(lambda s: set(s.astype("int64")))
                .to_dict()
            )
            median_speeds = {}
            for eid, tids in track_ids_per_entity.items():
                if eid not in entities.index:
                    continue
                et = tracks_df[tracks_df["track_id"].astype("int64").isin(tids)]
                speeds = et[resolved_spd].dropna().values
                if len(speeds) > 0:
                    median_speeds[eid] = float(np.median(speeds))
            entities["median_speed"] = pd.Series(median_speeds)

    score_cols = []
    for col in [
        "median_dwell",
        "interval_cv",
        "route_entropy",
        "n_visits",
        "median_speed",
    ]:
        if col not in entities.columns or entities[col].isna().all():
            continue
        pcol = f"{col}_pct"
        entities[pcol] = entities[col].rank(pct=True) * 100
        score_cols.append(pcol)

    if score_cols:
        entities["composite_score"] = entities[score_cols].apply(
            lambda row: float(np.nanmean(np.abs(row - 50))), axis=1
        )
        entities = entities.sort_values("composite_score", ascending=False)

    return entities.reset_index()
