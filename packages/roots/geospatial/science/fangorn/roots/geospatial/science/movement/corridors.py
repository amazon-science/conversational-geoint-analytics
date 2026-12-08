"""Corridor extraction — dominant routes between hotspot pairs."""

from __future__ import annotations

from collections import defaultdict

import numpy as np
import pandas as pd

from fangorn.roots.geospatial.science.schema import parse_timestamps, resolve_col
from fangorn.roots.geospatial.science.signal import analyze_circular
from fangorn.roots.geospatial.science.spatial.geo import min_haversine_to_route


def extract_corridors(
    tracks_df: pd.DataFrame,
    visits_df: pd.DataFrame,
    min_vessels: int = 2,
    n_waypoints: int = 20,
    time_col: str = "TIMESTAMP",
    lat_col: str = "LAT",
    lon_col: str = "LON",
    speed_col: str = "SPEED",
    bearing_col: str = "COURSE",
) -> list[dict]:
    """Extract dominant traffic corridors between hotspot pairs.

    Args:
        tracks_df: Segmented tracks with track_id.
        visits_df: Visit data from tag_visits.
        min_vessels: Minimum distinct entities to form a corridor.
        n_waypoints: Waypoints for route geometry.
        time_col, lat_col, lon_col, speed_col, bearing_col: Column names.

    Returns:
        List of corridor dicts with route geometry, transit stats, bearing modes.
    """
    if visits_df.empty:
        return []

    time_col = resolve_col(tracks_df, time_col)
    lat_col = resolve_col(tracks_df, lat_col)
    lon_col = resolve_col(tracks_df, lon_col)
    # speed/bearing are optional — summarized only when present (guarded below).
    speed_col = resolve_col(tracks_df, speed_col, required=False)
    bearing_col = resolve_col(tracks_df, bearing_col, required=False)
    tracks_df = tracks_df.copy()
    tracks_df[time_col] = parse_timestamps(tracks_df[time_col])

    # Normalize track_id dtype for safe joins
    tracks_df["track_id"] = tracks_df["track_id"].astype("int64")
    visits_df = visits_df.copy()
    visits_df["track_id"] = visits_df["track_id"].astype("int64")

    legs = []
    for track_id, vgrp in visits_df.sort_values("visit_order").groupby("track_id"):
        if len(vgrp) < 2:
            continue
        vlist = vgrp.sort_values("visit_order").to_dict("records")
        track_obs = tracks_df[tracks_df["track_id"] == track_id].sort_values(time_col)
        for i in range(len(vlist) - 1):
            origin = vlist[i]
            dest = vlist[i + 1]
            mask = (track_obs[time_col] >= origin["exit_time"]) & (
                track_obs[time_col] <= dest["entry_time"]
            )
            seg = track_obs[mask]
            if len(seg) < 2:
                continue
            legs.append({
                "origin": int(origin["hotspot_index"]),
                "destination": int(dest["hotspot_index"]),
                "entity_id": origin["entity_id"],
                "track_id": track_id,
                "obs": seg,
                "transit_hours": (
                    dest["entry_time"] - origin["exit_time"]
                ).total_seconds()
                / 3600,
            })

    if not legs:
        return []

    pairs = defaultdict(list)
    for leg in legs:
        pairs[(leg["origin"], leg["destination"])].append(leg)

    corridors = []
    for (orig, dest), pair_legs in pairs.items():
        entities = set(l["entity_id"] for l in pair_legs)
        if len(entities) < min_vessels:
            continue

        transit_hours = np.array([l["transit_hours"] for l in pair_legs])
        route = _median_route(pair_legs, n_waypoints, lat_col, lon_col)

        all_obs = pd.concat([l["obs"] for l in pair_legs])
        speeds = (
            all_obs[speed_col].values if speed_col in all_obs.columns else np.array([])
        )
        bearings = (
            all_obs[bearing_col].values
            if bearing_col in all_obs.columns
            else np.array([])
        )

        leg_deviations = (
            _leg_deviations(pair_legs, route, lat_col, lon_col) if route else []
        )

        corridor = {
            "origin": orig,
            "destination": dest,
            "vessel_count": len(entities),
            "trip_count": len(pair_legs),
            "median_transit_hours": round(float(np.median(transit_hours)), 2),
            "p25_transit_hours": round(float(np.percentile(transit_hours, 25)), 2),
            "p75_transit_hours": round(float(np.percentile(transit_hours, 75)), 2),
            "route_coords": route,
            "transit_hours_all": transit_hours.tolist(),
            "leg_deviations_km": leg_deviations,
        }
        if len(speeds) > 0:
            corridor["median_speed"] = round(float(np.median(speeds)), 2)
        if len(bearings) > 10:
            circ = analyze_circular(bearings)
            corridor["bearing_modes"] = {
                "circular_mean": circ["circular_mean"],
                "R1": circ["R1"],
                "kappa": circ["kappa"],
            }

        corridors.append(corridor)

    corridors.sort(key=lambda c: c["vessel_count"], reverse=True)
    return corridors


def _median_route(legs, n_waypoints, lat_col, lon_col):
    normalized = []
    for leg in legs:
        obs = leg["obs"]
        lats = obs[lat_col].values
        lons = obs[lon_col].values
        if len(lats) < 2:
            continue
        idx_orig = np.linspace(0, 1, len(lats))
        idx_new = np.linspace(0, 1, n_waypoints)
        lat_interp = np.interp(idx_new, idx_orig, lats)
        lon_interp = np.interp(idx_new, idx_orig, lons)
        normalized.append(np.column_stack([lat_interp, lon_interp]))

    if not normalized:
        return []

    stacked = np.stack(normalized)
    median_pts = np.median(stacked, axis=0)
    return median_pts.tolist()


def _leg_deviations(legs, route, lat_col, lon_col):
    route_rad = np.deg2rad(np.array(route))
    deviations = []
    for leg in legs:
        obs = leg["obs"]
        lats = obs[lat_col].values
        lons = obs[lon_col].values
        if len(lats) == 0:
            deviations.append(0.0)
            continue
        pts_rad = np.deg2rad(np.column_stack([lats, lons]))
        dists = min_haversine_to_route(pts_rad, route_rad)
        deviations.append(round(float(np.mean(dists)), 2))
    return deviations
