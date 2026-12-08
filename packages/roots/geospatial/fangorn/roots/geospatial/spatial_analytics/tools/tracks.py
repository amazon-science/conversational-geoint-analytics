"""Track analysis tools: SegmentTracks, TagVisits, ExtractCorridors, AnalyzeDwell, BuildODMatrix."""

from __future__ import annotations

from textwrap import dedent

import geopandas as gpd
import numpy as np
from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field
from shapely.geometry import LineString

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.geospatial.common.dimensions import without_tabular
from fangorn.roots.geospatial.science.movement import (
    dwell_analysis,
    extract_corridors,
    segment_tracks,
    tag_visits,
)
from fangorn.roots.geospatial.science.network import network_stats, od_matrix
from fangorn.roots.geospatial.spatial_analytics.app import app
from fangorn.roots.geospatial.spatial_analytics.services.artifacts import (
    artifact_uri,
    load_artifact,
    save_artifact,
)
from fangorn.roots.geospatial.spatial_analytics.tools._helpers import (
    _raise_tool_error,
    companion_artifact_uri,
    get_ctx,
    read_dataset,
    text_result,
)

_READONLY = MCPToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
)


@app.tool(
    name="SegmentTracks",
    description=dedent("""\
        Segment observations into discrete entity tracks by time gaps.

        WHEN TO USE: When you have raw point observations (e.g. AIS pings, GPS
        traces, sensor readings) and need to reconstruct individual movement
        tracks. This is a prerequisite for TagVisits, ExtractCorridors, and all
        entity-level analysis.

        HOW IT WORKS: Groups observations by entity_id_col, sorts by time, then
        splits into separate tracks whenever the time gap between consecutive
        observations exceeds gap_minutes. Short tracks (< min_points) are dropped.

        TUNING:
        - gap_minutes: The key parameter. For AIS data, 360 (6 hours) works well.
          For high-frequency GPS, use 30-60 minutes. Too small = fragments real
          tracks. Too large = merges separate journeys.
        - min_points: Increase to filter out noise (brief appearances). Decrease
          if entities have sparse observations.

        The entity_id_col parameter is critical — use SummarizeDataset or
        PreviewDataset first to identify which column contains the entity
        identifier (e.g. MMSI, vehicle_id, device_id)."""),
)
async def segment_tracks_tool(
    ctx: Context,
    dataset: WorkspaceObject = Field(description="Input observation dataset."),
    gap_minutes: float = Field(
        default=360.0,
        description="Max minutes between pings before splitting.",
    ),
    min_points: int = Field(default=5, description="Minimum pings per track."),
    entity_id_col: str = Field(description="Entity identifier column name."),
    time_col: str = Field(default="timestamp", description="Timestamp column."),
    output_title: str = Field(description="Title for the output dataset."),
) -> list:
    """Segment observations into tracks."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        try:
            df = await read_dataset(storage, dataset.location, worker_ctx.workspace_id)
        except Exception as e:
            _raise_tool_error(f"Failed to read dataset: {e}", ErrorCode.QUERY_ERROR)

        try:
            tracks_df = segment_tracks(
                df,
                gap_hours=gap_minutes / 60.0,
                min_points=min_points,
                entity_id_col=entity_id_col,
                time_col=time_col,
            )
        except Exception as e:
            _raise_tool_error(
                f"Track segmentation failed: {e}", ErrorCode.INVOCATION_ERROR
            )

        if tracks_df.empty:
            return storage.empty_result(
                workspace_id=worker_ctx.workspace_id,
                tool_call_id=worker_ctx.tool_call_id,
                title=output_title,
                description=f"Segmented tracks from {dataset.title or dataset.id}",
                summary="No tracks found with current parameters.",
            )

        n_tracks = tracks_df["track_id"].nunique()
        gdf = gpd.GeoDataFrame(tracks_df)

        input_cols = ", ".join(map(str, df.columns))
        return await storage.persist_and_respond(
            ctx=ctx,
            gdf=gdf,
            workspace_id=worker_ctx.workspace_id,
            tool_call_id=worker_ctx.tool_call_id,
            title=output_title,
            description=f"Segmented {n_tracks} tracks from {len(tracks_df)} observations",
            summary=(
                f"Created {n_tracks} tracks with {len(tracks_df)} total "
                f"observations. Output is one row per input observation with a "
                f"track_id column appended; every input column is preserved "
                f"under its original name. Columns: {input_cols}, track_id."
            ),
            # Row-derived from the single input: each output row IS an input
            # observation (a filtered subset) with track_id appended, so the
            # input's axes — including a declared identity column, which
            # stays unique over a row subset — propagate on their own terms.
            base_dimensions=dataset.dimensions,
        )


@app.tool(
    name="TagVisits",
    description=dedent("""\
        Tag track observations with hotspot membership and extract visit sequences.

        WHEN TO USE: After both SegmentTracks and FindHotspots. This is the bridge
        between spatial analysis (hotspots) and movement analysis (tracks). It
        determines which hotspots each entity visited, when, and for how long.

        This is a prerequisite for:
        - AnalyzeDwell (how long entities stay at each hotspot)
        - ExtractCorridors (routes between hotspots)
        - BuildODMatrix (flow network between hotspots)
        - FindAnomalousEntities (behavioral anomaly scoring)
        - ProfileEntity (single-entity deep dive)
        - ScoreAnomaly with destination scoring

        OUTPUT: One row per visit with: track_id, entity_id, hotspot_index,
        entry_time, exit_time, dwell_hours, n_pings, visit_order."""),
)
async def tag_visits_tool(
    ctx: Context,
    tracks_dataset: WorkspaceObject = Field(description="SegmentTracks output."),
    hotspots_dataset: WorkspaceObject = Field(description="FindHotspots output."),
    min_pings: int = Field(default=2, description="Minimum pings to count as a visit."),
    entity_id_col: str = Field(description="Entity identifier column name."),
    time_col: str = Field(default="timestamp", description="Timestamp column."),
    lat_col: str = Field(default="latitude", description="Latitude column."),
    lon_col: str = Field(default="longitude", description="Longitude column."),
    output_title: str = Field(description="Title for the output dataset."),
) -> list:
    """Tag visits from tracks and hotspots."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        try:
            tracks_df = await read_dataset(
                storage, tracks_dataset.location, worker_ctx.workspace_id
            )
            hotspots = await load_artifact(
                companion_artifact_uri(
                    storage,
                    hotspots_dataset.id,
                    worker_ctx.workspace_id,
                    ".hotspots.npz",
                ),
                worker_ctx.workspace_id,
            )
        except Exception as e:
            _raise_tool_error(f"Failed to load inputs: {e}", ErrorCode.QUERY_ERROR)

        try:
            visits_df = tag_visits(
                tracks_df,
                hotspots,
                min_pings=min_pings,
                entity_id_col=entity_id_col,
                time_col=time_col,
                lat_col=lat_col,
                lon_col=lon_col,
            )
        except Exception as e:
            _raise_tool_error(f"Visit tagging failed: {e}", ErrorCode.INVOCATION_ERROR)

        if visits_df.empty:
            return storage.empty_result(
                workspace_id=worker_ctx.workspace_id,
                tool_call_id=worker_ctx.tool_call_id,
                title=output_title,
                description="Visits from tracks and hotspots",
                summary="No visits detected.",
            )

        gdf = gpd.GeoDataFrame(visits_df)
        return await storage.persist_and_respond(
            ctx=ctx,
            gdf=gdf,
            workspace_id=worker_ctx.workspace_id,
            tool_call_id=worker_ctx.tool_call_id,
            title=output_title,
            description=f"{len(visits_df)} visits across {visits_df['hotspot_index'].nunique()} hotspots",
            summary=f"Tagged {len(visits_df)} visits by {visits_df['entity_id'].nunique()} entities. Columns: track_id, entity_id, hotspot_index, entry_time, exit_time, dwell_hours, n_pings, visit_order.",
            # Visits are row-derived from the tracks dataset alone (the
            # hotspots artifact is a spatial lookup, not a row source), but
            # each visit aggregates many observations — so the tabular axis
            # is stripped and only spatial/temporal lineage may carry.
            base_dimensions=without_tabular(tracks_dataset.dimensions),
        )


@app.tool(
    name="ExtractCorridors",
    description=dedent("""\
        Extract dominant traffic corridors between hotspot pairs.

        WHEN TO USE: After SegmentTracks and TagVisits, when you want to
        understand the routes entities take between activity areas. Useful for:
        - Mapping shipping lanes, flight paths, or vehicle routes
        - Understanding transit patterns between facilities
        - Establishing baselines for route deviation anomaly scoring

        WHAT IT RETURNS: A spatial dataset of corridor LineStrings, each with:
        - origin/destination hotspot indices
        - entity_count: distinct entities using this route (high = major route)
        - trip_count: total transits (high trip_count / entity_count = repeat traffic)
        - median_transit_hours with p25/p75 (tight IQR = consistent conditions)
        - route geometry: median path across all observed transits

        INTERPRETING RESULTS:
        - High entity_count with low trips = diverse one-off transits
        - High trip_count / entity_count = scheduled/repeat service
        - Tight transit time IQR = consistent conditions (open water, highway)
        - Wide IQR = variable conditions (congestion, weather-dependent)
        - No corridors found = try increasing gap_minutes in SegmentTracks
          or lowering min_entities

        The corridor output is also required for ScoreAnomaly with transit_time
        and route_deviation scoring types."""),
)
async def extract_corridors_tool(
    ctx: Context,
    tracks_dataset: WorkspaceObject = Field(description="SegmentTracks output."),
    visits_dataset: WorkspaceObject = Field(description="TagVisits output."),
    min_entities: int = Field(
        default=2,
        description="Minimum distinct entities to form a corridor.",
    ),
    time_col: str = Field(default="timestamp", description="Timestamp column."),
    lat_col: str = Field(default="latitude", description="Latitude column."),
    lon_col: str = Field(default="longitude", description="Longitude column."),
    speed_col: str = Field(default="speed", description="Speed column."),
    bearing_col: str = Field(default="bearing", description="Bearing column."),
    output_title: str = Field(description="Title for the output dataset."),
) -> list:
    """Extract corridors between hotspot pairs."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        try:
            tracks_df = await read_dataset(
                storage, tracks_dataset.location, worker_ctx.workspace_id
            )
            visits_df = await read_dataset(
                storage, visits_dataset.location, worker_ctx.workspace_id
            )
        except Exception as e:
            _raise_tool_error(f"Failed to load inputs: {e}", ErrorCode.QUERY_ERROR)

        try:
            corridors = extract_corridors(
                tracks_df,
                visits_df,
                min_vessels=min_entities,
                time_col=time_col,
                lat_col=lat_col,
                lon_col=lon_col,
                speed_col=speed_col,
                bearing_col=bearing_col,
            )
        except Exception as e:
            _raise_tool_error(
                f"Corridor extraction failed: {e}", ErrorCode.INVOCATION_ERROR
            )

        if not corridors:
            return storage.empty_result(
                workspace_id=worker_ctx.workspace_id,
                tool_call_id=worker_ctx.tool_call_id,
                title=output_title,
                description="Corridors between hotspot pairs",
                summary="No corridors found.",
            )

        records = []
        geometries = []
        for i, c in enumerate(corridors):
            route = c.get("route_coords", [])
            if route and len(route) >= 2:
                # route is [[lat, lon], ...] — convert to (lon, lat)
                line = LineString([(pt[1], pt[0]) for pt in route])
                geometries.append(line)
            else:
                geometries.append(None)
            records.append({
                "corridor_index": i,
                "origin": c["origin"],
                "destination": c["destination"],
                "entity_count": c["vessel_count"],
                "trip_count": c["trip_count"],
                "median_transit_hours": c["median_transit_hours"],
            })

        gdf = gpd.GeoDataFrame(records, geometry=geometries, crs="EPSG:4326")

        # Save raw corridors for anomaly scoring
        corr_uri = artifact_uri(
            storage.get_output_location(
                worker_ctx.workspace_id,
                worker_ctx.tool_call_id,
            ),
            ".corridors.npz",
        )
        await save_artifact(corr_uri, corridors)

        return await storage.persist_and_respond(
            ctx=ctx,
            gdf=gdf,
            workspace_id=worker_ctx.workspace_id,
            tool_call_id=worker_ctx.tool_call_id,
            title=output_title,
            description=f"Extracted {len(corridors)} corridors",
            summary=f"Found {len(corridors)} corridors. Columns: origin, destination, trip_count, median_transit_hours, median_speed, geometry.",
            crs="EPSG:4326",
            # This tool generates exactly one row per corridor and mints
            # corridor_index (dense 0..n-1) as that row's identity. No
            # base_dimensions: the output aggregates TWO row-source inputs
            # (tracks + visits), so there is no single parent to carry.
            identity_column="corridor_index",
        )


@app.tool(
    name="AnalyzeDwell",
    description=dedent("""\
        Analyze how long entities remain in hotspots (dwell time).

        WHEN TO USE: After TagVisits, when you want to understand the operational
        character of each hotspot. Dwell patterns are strong area discriminators:
        - <0.5h: transit through area (corridor, waypoint)
        - 0.5-3h: short operational stop (pilot boarding, bunkering, pickup)
        - 3-12h: extended stop (anchorage wait, inspection, loading)
        - 12-48h: day/overnight stay (port turnaround, maintenance)
        - >48h: multi-day stay (extended operations, layup, storage)

        WHAT IT RETURNS: Per-hotspot dwell statistics including:
        - total_visits and unique_entities
        - visits_per_entity: >2 indicates repeat visitors (scheduled service)
        - dwell profile with modes (multiple modes = mixed-use area, e.g. a port
          with both quick bunkering stops and multi-day cargo operations)

        INTERPRETING RESULTS: Compare dwell patterns across hotspots to classify
        them. A hotspot with median dwell <1h is likely a transit waypoint. One
        with bimodal dwell (peaks at 2h and 24h) is likely a port with both
        anchorage and berth operations."""),
    annotations=_READONLY,
)
async def analyze_dwell_tool(
    ctx: Context,
    visits_dataset: WorkspaceObject = Field(description="TagVisits output."),
) -> list:
    """Analyze dwell times from visit data."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        try:
            visits_df = await read_dataset(
                storage, visits_dataset.location, worker_ctx.workspace_id
            )
        except Exception as e:
            _raise_tool_error(f"Failed to load visits: {e}", ErrorCode.QUERY_ERROR)

        try:
            results = dwell_analysis(visits_df)
        except Exception as e:
            _raise_tool_error(f"Dwell analysis failed: {e}", ErrorCode.INVOCATION_ERROR)

        # Strip KDE curves to save tokens
        for r in results:
            if r.get("profile"):
                r["profile"] = {
                    k: v for k, v in r["profile"].items() if k not in ("kde_x", "kde_y")
                }

        return text_result({"hotspots": results})


@app.tool(
    name="BuildODMatrix",
    description=dedent("""\
        Build an origin-destination flow matrix and compute network metrics.

        WHEN TO USE: After TagVisits, when you want to understand the overall
        flow structure between hotspots. Answers questions like:
        - Which hotspot pairs have the most traffic?
        - Which hotspots are hubs vs endpoints?
        - Is the network balanced or directional?
        - How connected is the activity network?

        WHAT IT RETURNS:
        - OD matrix: entity flow counts between each hotspot pair (asymmetric —
          A→B may differ from B→A)
        - top_routes: highest-volume hotspot pairs
        - hotspot_stats: per-hotspot inbound/outbound/net flow
          - Positive net_flow = net source (more departures)
          - Negative net_flow = net sink (more arrivals)
          - High inbound + outbound = network hub
        - Network metrics:
          - density: fraction of possible connections that exist (0-1)
          - reciprocity: fraction of edges with return flow (high = bidirectional)
          - mean_asymmetry: 0 = balanced flows, 1 = completely one-directional
          - Per-node betweenness: 0 = endpoint, high = critical transit hub
          - Per-node clustering: 0 = spoke, high = well-connected neighborhood"""),
    annotations=_READONLY,
)
async def build_od_matrix_tool(
    ctx: Context,
    visits_dataset: WorkspaceObject = Field(description="TagVisits output."),
    hotspots_dataset: WorkspaceObject = Field(description="FindHotspots output."),
) -> list:
    """Build OD matrix and network stats."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        try:
            visits_df = await read_dataset(
                storage, visits_dataset.location, worker_ctx.workspace_id
            )
            hs_gdf = await read_dataset(
                storage, hotspots_dataset.location, worker_ctx.workspace_id
            )
        except Exception as e:
            _raise_tool_error(f"Failed to load inputs: {e}", ErrorCode.QUERY_ERROR)

        try:
            n_hotspots = len(hs_gdf)
            od = od_matrix(visits_df, n_hotspots=n_hotspots)
            net = network_stats(np.array(od["matrix"]))
        except Exception as e:
            _raise_tool_error(f"OD matrix failed: {e}", ErrorCode.INVOCATION_ERROR)

        od["top_routes"] = od["top_routes"][:15]
        if n_hotspots > 10:
            od.pop("matrix", None)

        return text_result({"od_matrix": od, "network": net})
