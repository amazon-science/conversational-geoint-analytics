"""Anomaly scoring tools: ScoreAnomaly, FindAnomalousEntities, ProfileEntity."""

from __future__ import annotations

from textwrap import dedent

import geopandas as gpd
import numpy as np
from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.geospatial.common.dimensions import without_tabular
from fangorn.roots.geospatial.science.network import od_matrix
from fangorn.roots.geospatial.science.scoring.anomaly import (
    score_destination,
    score_presence,
    score_transit_time,
)
from fangorn.roots.geospatial.science.scoring.entity import (
    profile_entity,
    score_entity_population,
)
from fangorn.roots.geospatial.spatial_analytics.app import app
from fangorn.roots.geospatial.spatial_analytics.services.artifacts import (
    load_artifact,
)
from fangorn.roots.geospatial.spatial_analytics.tools._helpers import (
    _raise_tool_error,
    companion_artifact_uri,
    get_ctx,
    parse_query_points,
    read_dataset,
    text_result,
)

_READONLY = MCPToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
)


@app.tool(
    name="ScoreAnomaly",
    description=dedent("""\
        Score anomalies at the individual observation or entity level using
        presence, destination, or transit time methods. All scores are continuous
        (no thresholds) — the percentile tells you how unusual something is.

        NOTE: For route/path anomalies (e.g. "is this vessel deviating from its
        expected route?"), use DetectRouteDeviations instead — it uses trajectory
        prediction which is multi-modal and better calibrated than comparing
        against a single average corridor.

        SCORING TYPES AND WHEN TO USE EACH:

        "presence" — Is this location/time unusual?
          Use when: You have specific coordinates to check against the activity
          baseline. Low percentile (<5th) = the observation is in a location/time
          with very little historical activity.
          Requires: kde_dataset (from BuildKDE), latitudes, longitudes, and
          optionally timestamps for temporal KDEs.

        "destination" — Is this destination unusual given the origin?
          Use when: You know an entity went from hotspot A to hotspot B and want
          to know if that route is common. Low transition_probability = rarely
          observed destination from this origin.
          Requires: visits_dataset (from TagVisits), hotspots_dataset (from
          FindHotspots), origin and destination hotspot indices.

        "transit_time" — Is this transit duration unusual for this corridor?
          Use when: You know how long a transit took and want to compare against
          historical norms. Percentile >95th = unusually slow, <5th = unusually fast.
          Requires: corridors_dataset (from ExtractCorridors), origin, destination,
          observed_hours.

        COMBINING SCORES: Use multiple scoring types together for comprehensive
        assessment. An entity with unusual presence + unusual destination +
        unusual transit time is more suspicious than one with just one anomaly."""),
    annotations=_READONLY,
)
async def score_anomaly(
    ctx: Context,
    scoring_type: str = Field(
        description="One of: presence, destination, transit_time.",
    ),
    kde_dataset: WorkspaceObject | None = Field(
        default=None,
        description="BuildKDE output (for presence scoring).",
    ),
    visits_dataset: WorkspaceObject | None = Field(
        default=None,
        description="TagVisits output (for destination scoring).",
    ),
    hotspots_dataset: WorkspaceObject | None = Field(
        default=None,
        description="FindHotspots output (for destination scoring).",
    ),
    corridors_dataset: WorkspaceObject | None = Field(
        default=None,
        description="ExtractCorridors output (for transit/route scoring).",
    ),
    latitudes: str = Field(
        default="",
        description="Comma-separated latitudes (presence scoring).",
    ),
    longitudes: str = Field(
        default="",
        description="Comma-separated longitudes (presence scoring).",
    ),
    timestamps: str = Field(
        default="",
        description="Comma-separated ISO timestamps (presence).",
    ),
    origin: int = Field(default=0, description="Origin hotspot index."),
    destination: int = Field(default=0, description="Destination hotspot index."),
    observed_hours: float = Field(
        default=0.0,
        description="Observed transit hours (transit_time).",
    ),
) -> list:
    """Score anomalies using the specified method."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        try:
            if scoring_type == "presence":
                if not kde_dataset:
                    _raise_tool_error(
                        "kde_dataset required for presence scoring",
                        ErrorCode.QUERY_ERROR,
                    )

                kde = await load_artifact(
                    companion_artifact_uri(
                        storage,
                        kde_dataset.id,
                        worker_ctx.workspace_id,
                        ".kde.npz",
                    ),
                    worker_ctx.workspace_id,
                )
                has_time_kernel = any(
                    name == "time" for name in kde.kernels if name != kde._spatial_key
                )
                points = parse_query_points(
                    latitudes,
                    longitudes,
                    timestamps,
                    has_time_kernel=has_time_kernel,
                )
                queries = []
                defaults: dict = {}
                for name in kde.kernels:
                    if name == kde._spatial_key or name == "time":
                        continue
                    if name in kde.data:
                        defaults[name] = float(np.median(kde.data[name]))
                for lat, lon, t in points:
                    q: dict = {**defaults, "space": (lat, lon)}
                    if t is not None:
                        q["time"] = t
                    queries.append(q)
                result = score_presence(kde, queries)
                return text_result({"scores": result})

            elif scoring_type == "destination":
                if not visits_dataset or not hotspots_dataset:
                    _raise_tool_error(
                        "visits_dataset and hotspots_dataset required",
                        ErrorCode.QUERY_ERROR,
                    )

                visits_df = await read_dataset(
                    storage, visits_dataset.location, worker_ctx.workspace_id
                )
                hs_gdf = await read_dataset(
                    storage, hotspots_dataset.location, worker_ctx.workspace_id
                )
                od = od_matrix(visits_df, n_hotspots=len(hs_gdf))
                result = score_destination(od["matrix"], origin, destination)
                return text_result(result)

            elif scoring_type == "transit_time":
                if not corridors_dataset:
                    _raise_tool_error(
                        "corridors_dataset required",
                        ErrorCode.QUERY_ERROR,
                    )

                corridors = await load_artifact(
                    companion_artifact_uri(
                        storage,
                        corridors_dataset.id,
                        worker_ctx.workspace_id,
                        ".corridors.npz",
                    ),
                    worker_ctx.workspace_id,
                )
                result = score_transit_time(
                    corridors, origin, destination, observed_hours
                )
                return text_result(result)

            else:
                _raise_tool_error(
                    f"Unknown scoring_type '{scoring_type}'",
                    ErrorCode.QUERY_ERROR,
                )
        except Exception as e:
            if "McpError" in type(e).__name__:
                raise
            _raise_tool_error(f"Scoring failed: {e}", ErrorCode.INVOCATION_ERROR)


@app.tool(
    name="FindAnomalousEntities",
    description=dedent("""\
        Rank entities by behavioral anomaly across multiple dimensions.

        WHEN TO USE: After TagVisits, when you want to find which entities are
        behaving most unusually compared to the population. This is the primary
        tool for anomaly detection at the entity level. Use ProfileEntity
        afterward to investigate the top-ranked entities in detail.

        SCORING DIMENSIONS (each percentile-ranked 0-100):
        - median_dwell_pct: high = unusually long stays, low = brief transits
        - interval_cv_pct: high = very irregular timing, low = clockwork schedule
        - route_entropy_pct: high = visits many hotspots equally, low = loyal to one
        - n_visits_pct: high = very frequent visitor, low = rare
        - median_speed_pct: high = fast, low = slow (requires tracks_dataset)

        The composite_score is the mean absolute distance from the 50th percentile
        across all dimensions — higher = more unusual behavior in any direction.

        INTERPRETING RESULTS: An entity with composite_score > 25 is notably
        different from the population. Look at which individual dimensions are
        extreme to understand *how* it's unusual. For example:
        - High dwell + low interval_cv = regular long-stay visitor (maintenance?)
        - High route_entropy + high n_visits = entity visiting everywhere (patrol?)
        - Low n_visits + extreme speed = rare fast transiter (emergency?)"""),
)
async def find_anomalous_entities_tool(
    ctx: Context,
    visits_dataset: WorkspaceObject = Field(description="TagVisits output."),
    tracks_dataset: WorkspaceObject | None = Field(
        default=None,
        description="SegmentTracks output (optional, for speed scoring).",
    ),
    min_visits: int = Field(default=3, description="Minimum visits to include."),
    top_n: int = Field(default=15, description="Number of top anomalous entities."),
    speed_col: str = Field(default="speed", description="Speed column."),
    output_title: str = Field(description="Title for the output dataset."),
) -> list:
    """Rank entities by anomaly score."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        try:
            visits_df = await read_dataset(
                storage, visits_dataset.location, worker_ctx.workspace_id
            )
            tracks_df = None
            if tracks_dataset:
                tracks_df = await read_dataset(
                    storage, tracks_dataset.location, worker_ctx.workspace_id
                )
        except Exception as e:
            _raise_tool_error(f"Failed to load inputs: {e}", ErrorCode.QUERY_ERROR)

        try:
            result = score_entity_population(
                visits_df,
                tracks_df=tracks_df,
                min_visits=min_visits,
                speed_col=speed_col,
            )
        except Exception as e:
            _raise_tool_error(f"Entity scoring failed: {e}", ErrorCode.INVOCATION_ERROR)

        if result.empty:
            return storage.empty_result(
                workspace_id=worker_ctx.workspace_id,
                tool_call_id=worker_ctx.tool_call_id,
                title=output_title,
                description="Anomalous entities from visit data",
                summary="No entities met the minimum visit threshold.",
            )

        top = result.head(top_n)
        gdf = gpd.GeoDataFrame(top)

        return await storage.persist_and_respond(
            ctx=ctx,
            gdf=gdf,
            workspace_id=worker_ctx.workspace_id,
            tool_call_id=worker_ctx.tool_call_id,
            title=output_title,
            description=f"Top {len(top)} anomalous entities from {len(result)} scored",
            summary=f"Scored {len(result)} entities, returning top {len(top)}",
            # score_entity_population groups by entity_id and resets the
            # index, so the output is exactly one row per entity — entity_id
            # is a generated-unique row identity. Lineage carries only when
            # the visits dataset is the sole row source (mirroring the
            # single-parent rule), minus the tabular axis — each row
            # aggregates many visits.
            identity_column="entity_id",
            base_dimensions=(
                without_tabular(visits_dataset.dimensions)
                if tracks_dataset is None
                else None
            ),
        )


@app.tool(
    name="ProfileEntity",
    description=dedent("""\
        Comprehensive behavioral profile for a single entity.

        WHEN TO USE: After FindAnomalousEntities identifies interesting entities,
        use this to understand *why* a specific entity is unusual. Also useful
        when an analyst asks about a specific known entity.

        WHAT IT RETURNS:
        - hotspot_visits: which hotspots visited and how often (route loyalty)
        - dwell: median/mean/std dwell hours per visit (operational pattern)
        - intervals: time between visits with CV and regularity classification
          - CV < 0.3 = regular (scheduled service)
          - CV 0.3-0.7 = semi-regular
          - CV > 0.7 = irregular
          - detected_period_hours: if visits are periodic, the detected schedule
        - speed stats (median, p25, p75) if tracks_dataset provided

        NOTE: This is a two-turn pattern — first run FindAnomalousEntities to
        get entity IDs, then call ProfileEntity with a specific entity_id from
        those results."""),
    annotations=_READONLY,
)
async def profile_entity_tool(
    ctx: Context,
    visits_dataset: WorkspaceObject = Field(description="TagVisits output."),
    entity_id: str = Field(description="Entity identifier to profile."),
    tracks_dataset: WorkspaceObject | None = Field(
        default=None,
        description="SegmentTracks output (optional, for kinematics).",
    ),
    speed_col: str = Field(default="speed", description="Speed column."),
    entity_id_col: str | None = Field(
        default=None,
        description="Entity ID column in the TRACKS dataset. SegmentTracks "
        "preserves the source data's own column names, so this is whatever the "
        "original observations called it (mmsi, craft_id, vessel, …) — there is "
        "no standard value. Optional: when omitted, an entity's tracks are "
        "matched through track_id instead, which is equally correct.",
    ),
) -> list:
    """Profile a single entity's behavior."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        try:
            visits_df = await read_dataset(
                storage, visits_dataset.location, worker_ctx.workspace_id
            )
            tracks_df = None
            if tracks_dataset:
                tracks_df = await read_dataset(
                    storage, tracks_dataset.location, worker_ctx.workspace_id
                )
        except Exception as e:
            _raise_tool_error(f"Failed to load inputs: {e}", ErrorCode.QUERY_ERROR)

        try:
            result = profile_entity(
                visits_df,
                entity_id=entity_id,
                tracks_df=tracks_df,
                entity_id_col=entity_id_col,
                speed_col=speed_col,
            )
        except Exception as e:
            _raise_tool_error(
                f"Entity profiling failed: {e}", ErrorCode.INVOCATION_ERROR
            )

        return text_result(result)
