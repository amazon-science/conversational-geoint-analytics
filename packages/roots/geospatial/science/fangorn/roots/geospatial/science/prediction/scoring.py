"""Route deviation scoring using trajectory prediction."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd
from pydantic import BaseModel, Field
from shapely.geometry import Point

from fangorn.roots.geospatial.science.prediction.data import (
    prepare_track_times,
    select_eval_indices,
)
from fangorn.roots.geospatial.science.prediction.inference import predict_beam_batch
from fangorn.roots.geospatial.science.prediction.metrics import ade
from fangorn.roots.geospatial.science.prediction.transition_table import TransitionTable
from fangorn.roots.geospatial.science.schema import TrackSchema


def _resolve_schema(
    df: pd.DataFrame,
    entity_id_col: str | None,
    time_col: str | None,
    lat_col: str | None,
    lon_col: str | None,
    speed_col: str | None,
    bearing_col: str | None,
) -> TrackSchema:
    """Build a resolved TrackSchema from the caller's overrides + defaults."""
    base = TrackSchema()
    overridden = TrackSchema(
        entity_id=entity_id_col or base.entity_id,
        time=time_col or base.time,
        lat=lat_col or base.lat,
        lon=lon_col or base.lon,
        speed=speed_col or base.speed,
        bearing=bearing_col or base.bearing,
    )
    return overridden.resolve(
        df, required_fields={"entity_id", "time", "lat", "lon", "speed", "bearing"}
    )


class RouteDeviationRecord(BaseModel):
    """Deviation scoring result for a single entity."""

    entity_id: Any = Field(description="Entity identifier from the dataset.")
    mean_deviation_km: float = Field(
        description="Mean ADE across all evaluation points (km)."
    )
    max_deviation_km: float = Field(
        description="Maximum ADE across all evaluation points (km)."
    )
    n_eval_points: int = Field(description="Number of evaluation points scored.")
    max_deviation_lat: float = Field(
        description="Latitude of the point with maximum deviation."
    )
    max_deviation_lon: float = Field(
        description="Longitude of the point with maximum deviation."
    )
    track_start_lat: float = Field(description="Start latitude of the track.")
    track_start_lon: float = Field(description="Start longitude of the track.")
    track_end_lat: float = Field(description="End latitude of the track.")
    track_end_lon: float = Field(description="End longitude of the track.")
    n_observations: int = Field(
        description="Total number of observations in this entity's track."
    )

    @classmethod
    def to_geodataframe(cls, records: list[RouteDeviationRecord]) -> gpd.GeoDataFrame:
        """Convert a list of records to a GeoDataFrame.

        Geometry is a Point at the max-deviation location (lon, lat),
        following the project coordinate convention.
        """
        rows = [r.model_dump() for r in records]
        geom = [Point(r.max_deviation_lon, r.max_deviation_lat) for r in records]
        return gpd.GeoDataFrame(rows, geometry=geom, crs="EPSG:4326")


def evaluate_route_deviations(
    table: TransitionTable,
    df: pd.DataFrame,
    *,
    entity_id_col: str | None = None,
    time_col: str | None = None,
    lat_col: str | None = None,
    lon_col: str | None = None,
    speed_col: str | None = None,
    bearing_col: str | None = None,
    n_steps: int,
    step_offset: int,
    eval_interval_hours: float | None = None,
    max_workers: int = 1,
) -> list[RouteDeviationRecord]:
    """Score route deviation for each entity via rolling trajectory prediction.

    Walks each entity's track at regular intervals, predicts ``n_steps`` forward
    with beam search from every evaluation point, and compares the best branch
    against the actual future positions. Per-point ADE values are aggregated into
    mean and max deviation, and the entities are returned sorted by mean deviation
    (most anomalous first).

    Entities with fewer than ``step_offset * (n_steps + 2)`` observations are
    skipped, as are evaluation points that yield no branches or no reachable
    future positions.

    Args:
        table: Fitted transition table to predict from.
        df: Observation dataset (sorted internally by entity then time).
        entity_id_col: Entity/track identifier column. All six column roles are
            required by this function, but each may be left to the package
            default column name; pass the ones your frame names differently.
        time_col: Observation timestamp column.
        lat_col: Latitude column.
        lon_col: Longitude column.
        speed_col: Speed-over-ground column.
        bearing_col: Heading/course column.
        n_steps: Prediction horizon in steps.
        step_offset: Observation stride between prediction steps.
        eval_interval_hours: Time interval between evaluation points. If None,
            falls back to index-based spacing (every ``step_offset`` observations).
        max_workers: Thread pool size for parallel entity scoring. Threading pays off
            because ``BallTree.query_radius`` releases the GIL, so >1 helps on
            multi-core hosts; 1 avoids the overhead on two-core dev pods.

    Returns:
        One deviation record per qualifying entity, sorted by mean deviation
        descending. Empty if no entity had sufficient data.
    """
    cols = _resolve_schema(
        df, entity_id_col, time_col, lat_col, lon_col, speed_col, bearing_col
    )
    df_sorted = df.sort_values([cols.entity_id, cols.time]).reset_index(drop=True)
    hours_all, ts = prepare_track_times(df_sorted[cols.time])

    eval_spacing = max(5, step_offset)  # fallback index-based spacing

    def _score_entity(entity_group):
        """Score a single entity's route deviation. Thread-safe (read-only table)."""
        entity, group = entity_group
        n_obs = len(group)
        if n_obs < step_offset * (n_steps + 2):
            return None

        lats = group[cols.lat].values
        lons = group[cols.lon].values
        speeds = group[cols.speed].values
        bearings = group[cols.bearing].values
        times_g = ts.iloc[group.index]
        hours = hours_all[group.index]

        max_eval_idx = n_obs - (n_steps * step_offset) - 1
        eval_indices = select_eval_indices(
            times_g, max_eval_idx, eval_interval_hours, fallback_spacing=eval_spacing
        )

        point_deviations = []

        eval_lats = np.array([float(lats[i]) for i in eval_indices])
        eval_lons = np.array([float(lons[i]) for i in eval_indices])
        eval_speeds = np.array([float(speeds[i]) for i in eval_indices])
        eval_bearings = np.array([float(bearings[i]) for i in eval_indices])
        eval_hours = np.array([float(hours[i]) for i in eval_indices])

        all_branches = predict_beam_batch(
            table,
            eval_lats,
            eval_lons,
            eval_speeds,
            eval_bearings,
            n_steps=n_steps,
            beam_width=4,
            hours=eval_hours,
        )

        for bi, eval_idx in enumerate(eval_indices):
            branches = all_branches[bi]

            if not branches:
                continue

            actual_positions = []
            for s in range(1, n_steps + 1):
                future_idx = eval_idx + s * step_offset
                if future_idx < n_obs:
                    actual_positions.append((
                        float(lats[future_idx]),
                        float(lons[future_idx]),
                    ))

            if not actual_positions:
                continue

            # ade() takes positions with the origin at index 0 and scores the overlap.
            best = branches[0]
            ade_km = ade(best.positions, actual_positions)
            point_deviations.append({
                "ade_km": ade_km,
                "eval_idx": eval_idx,
                "lat": float(lats[eval_idx]),
                "lon": float(lons[eval_idx]),
            })

        if not point_deviations:
            return None

        ade_values = [p["ade_km"] for p in point_deviations]
        mean_deviation = float(np.mean(ade_values))
        max_deviation = float(np.max(ade_values))
        max_point = max(point_deviations, key=lambda p: p["ade_km"])

        return RouteDeviationRecord(
            entity_id=entity,
            mean_deviation_km=mean_deviation,
            max_deviation_km=max_deviation,
            n_eval_points=len(point_deviations),
            max_deviation_lat=max_point["lat"],
            max_deviation_lon=max_point["lon"],
            track_start_lat=float(lats[0]),
            track_start_lon=float(lons[0]),
            track_end_lat=float(lats[-1]),
            track_end_lon=float(lons[-1]),
            n_observations=n_obs,
        )

    # Serial or threaded per max_workers; see its docstring entry.
    groups = list(df_sorted.groupby(cols.entity_id))

    if max_workers > 1:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            results = list(pool.map(_score_entity, groups))
    else:
        results = [_score_entity(g) for g in groups]

    deviations = [r for r in results if r is not None]

    deviations.sort(key=lambda d: d.mean_deviation_km, reverse=True)
    return deviations
