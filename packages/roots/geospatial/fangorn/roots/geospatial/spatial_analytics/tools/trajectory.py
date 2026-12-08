"""Trajectory prediction tools: BuildTransitionTable, PredictTrajectory."""

from __future__ import annotations

import asyncio
from textwrap import dedent

import geopandas as gpd
import pandas as pd
from mcp.server.fastmcp import Context
from pydantic import Field
from shapely.geometry import LineString

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.geospatial.common.dimensions import without_tabular
from fangorn.roots.geospatial.science.prediction import (
    RouteDeviationRecord,
    TransitionTable,
    TransitionTableCache,
    evaluate_route_deviations,
    extract_transitions,
    predict_beam,
    predict_diverse,
)
from fangorn.roots.geospatial.science.schema import resolve_cols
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
)

# A population model needs a population. Two is the minimum that can express
# "what others do"; deliberately permissive, since the real question is whether
# the count is representative of the area - surfaced in the summary so the
# caller can judge that.
_MIN_ENTITIES_FOR_TRANSITION_TABLE = 2

_transition_table_cache: TransitionTableCache | None = None


def _get_cache() -> TransitionTableCache:
    """Get or initialize the transition table cache from app config."""
    global _transition_table_cache
    if _transition_table_cache is None:
        config = app.state.config
        _transition_table_cache = TransitionTableCache(
            max_size=config.cache_max_size,
            ttl_seconds=config.cache_ttl_seconds,
        )
    return _transition_table_cache


@app.tool(
    name="BuildTransitionTable",
    description=dedent("""\
        Build a transition table for trajectory prediction from historical AIS data.

        WHEN TO USE:
        - User asks "where is a vessel going?" or "predict the route"
        - User wants to detect route deviations or anomalous paths
        - User asks about expected vessel behavior based on historical patterns
        - Prerequisite for PredictTrajectory and DetectRouteDeviations

        INPUT MUST BE THE POPULATION, NOT ONE ENTITY. This learns what movement is
        *normal* by observing many entities moving through the same area, so pass
        every entity in the area of interest and filter spatially or temporally —
        never down to the single entity you are asking about. A table built from
        one entity learns that entity's own path and then predicts it will follow
        its own path, which is circular and cannot establish whether a route is
        normal. Building from a single entity is rejected.

        This is the setup step — it learns typical movement patterns from
        historical data so that predictions and deviation detection can work.
        Build once from the population, then use PredictTrajectory or
        DetectRouteDeviations many times for individual entities.

        WHAT IT DOES: Auto-detects the natural observation frequency, resamples all
        tracks to uniform time intervals, splits at large gaps, then pairs each
        resampled observation with the one step_offset positions later. Each
        transition represents exactly step_offset × detected_interval minutes of
        real time. Builds a spatial index for efficient state-conditioned neighbor
        lookup.

        RETURNS: A summary dataset with transition table metadata including the
        number of entities and transitions it learned from, the detected sampling
        interval and step duration. Check the entity count is representative of
        the area before trusting downstream predictions. The fitted table is
        stored as a companion artifact for downstream tools.
    """),
)
async def build_transition_table(
    ctx: Context,
    dataset: WorkspaceObject = Field(description="Input AIS dataset."),
    sampling_interval_min: float | None = Field(
        default=None,
        description="Resample interval in minutes. If omitted, auto-detected from median observation gaps. Override only if you know the data's native frequency.",
    ),
    step_offset: int = Field(
        default=6,
        description="Steps between current and next position in resampled data. Step duration = step_offset × sampling_interval.",
    ),
    bandwidth_km: float = Field(
        default=5.0, description="Spatial kernel bandwidth in km."
    ),
    max_transitions: int = Field(
        default=150_000,
        description="Max transitions to retain (subsampled if exceeded).",
    ),
    entity_id_col: str = Field(
        description="Column holding the entity/track identifier — the value that "
        "distinguishes one moving thing from another (vessel, aircraft, vehicle, "
        "device). Required: inspect the dataset schema and pass the actual name."
    ),
    time_col: str = Field(
        description="Column holding the observation timestamp. Required: inspect "
        "the dataset schema and pass the actual name."
    ),
    lat_col: str = Field(
        description="Column holding latitude in degrees. Required: inspect the "
        "dataset schema and pass the actual name."
    ),
    lon_col: str = Field(
        description="Column holding longitude in degrees. Required: inspect the "
        "dataset schema and pass the actual name."
    ),
    speed_col: str = Field(
        description="Column holding speed over ground in knots (may be named "
        "sog, spd, speed_knots, velocity, …). Required: inspect the dataset "
        "schema and pass the actual name."
    ),
    bearing_col: str = Field(
        description="Column holding heading/course over ground in degrees (may "
        "be named cog, course, brg, heading, …). Required: inspect the dataset "
        "schema and pass the actual name."
    ),
    output_title: str = Field(description="Title for the output dataset."),
) -> list:
    """Build a TransitionTable and persist to S3."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        try:
            df = await read_dataset(storage, dataset.location, worker_ctx.workspace_id)
        except Exception as e:
            _raise_tool_error(f"Failed to read dataset: {e}", ErrorCode.QUERY_ERROR)

        _cols = resolve_cols(
            df,
            {
                "entity_id_col": entity_id_col,
                "time_col": time_col,
                "lat_col": lat_col,
                "lon_col": lon_col,
                "speed_col": speed_col,
                "bearing_col": bearing_col,
            },
        )
        entity_id_col = _cols["entity_id_col"]
        time_col = _cols["time_col"]
        lat_col = _cols["lat_col"]
        lon_col = _cols["lon_col"]
        speed_col = _cols["speed_col"]
        bearing_col = _cols["bearing_col"]

        # A transition table is a population model: it learns what movement is
        # normal by observing many entities crossing the same area. Built from a
        # single entity it learns that entity's own path, then predicts the entity
        # will follow its own path — circular, and unable to answer the question
        # the table exists for, which is whether a route is normal relative to
        # what others do.
        #
        # Checked before the work below, and outside the try, so the caller fails
        # fast and the message is not re-wrapped as a build failure. Observed in
        # practice: a table built from one vessel's 28 positions produced a
        # 12-hour prediction implying 26 knots for a vessel moving at 16, and
        # reported success.
        n_entities = df[entity_id_col].nunique()
        if n_entities < _MIN_ENTITIES_FOR_TRANSITION_TABLE:
            _raise_tool_error(
                f"A transition table needs observations from multiple entities, but "
                f"column {entity_id_col!r} holds only {n_entities}. This tool learns "
                f"what movement is normal across a population; one entity cannot "
                f"establish a norm, so predictions from such a table are circular. "
                f"Rebuild from all entities in the area of interest - filter the "
                f"dataset spatially or temporally, not down to one entity - then "
                f"call PredictTrajectory for the entity you care about.",
                ErrorCode.SCHEMA_MISMATCH,
            )

        try:
            transitions = extract_transitions(
                df,
                step_offset=step_offset,
                sampling_interval_min=sampling_interval_min,
                max_transitions=max_transitions,
                entity_id_col=entity_id_col,
                time_col=time_col,
                lat_col=lat_col,
                lon_col=lon_col,
                speed_col=speed_col,
                bearing_col=bearing_col,
            )

            table = TransitionTable.build(
                transitions, bandwidth_km=bandwidth_km, step_offset=step_offset
            )

            detected_interval = transitions["_sampling_interval_min"]
            step_duration_hours = detected_interval * step_offset / 60.0
            info = {
                "n_transitions": table.n_transitions,
                "n_entities": n_entities,
                "n_observations": len(df),
                "step_offset": step_offset,
                "sampling_interval_min": detected_interval,
                "step_duration_hours": step_duration_hours,
                "bandwidth_km": bandwidth_km,
                "lat_range": [
                    float(transitions["curr_lat"].min()),
                    float(transitions["curr_lat"].max()),
                ],
                "lon_range": [
                    float(transitions["curr_lon"].min()),
                    float(transitions["curr_lon"].max()),
                ],
            }
            logger.info(
                f"Built transition table: {table.n_transitions} transitions from {n_entities} entities"
            )
        except Exception as e:
            _raise_tool_error(
                f"Failed to build transition table: {e}", ErrorCode.INVOCATION_ERROR
            )

        try:
            summary_df = pd.DataFrame([info])
            gdf = gpd.GeoDataFrame(summary_df)

            # No identity and no base_dimensions: this one-row frame is model
            # metadata about the fitted table, not row-derived data — the
            # input's axes describe its observations, not this summary.
            result = await storage.persist_and_respond(
                ctx=ctx,
                gdf=gdf,
                workspace_id=worker_ctx.workspace_id,
                tool_call_id=worker_ctx.tool_call_id,
                title=output_title,
                description=f"Transition table: {table.n_transitions} transitions, bandwidth={bandwidth_km}km",
                summary=f"Built transition table from {n_entities} entities, {table.n_transitions} transitions",
            )

            parquet_loc = storage.get_output_location(
                worker_ctx.workspace_id,
                worker_ctx.tool_call_id,
            )
            table_uri = artifact_uri(parquet_loc, ".transition_table.npz")
            await save_artifact(table_uri, table)

            return result
        except Exception as e:
            _raise_tool_error(
                f"Failed to persist transition table: {e}", ErrorCode.INVOCATION_ERROR
            )


@app.tool(
    name="PredictTrajectory",
    description=dedent("""\
        Predict future trajectory from a current vessel state using historical patterns.

        WHEN TO USE:
        - User asks "where is this vessel going?" or "what route will it take?"
        - User wants to see multiple plausible future paths from a given position
        - You need predicted routes to compare against actual behavior
        - After BuildTransitionTable has been run on the relevant dataset

        MODES:
        - diverse: Generates spatially diverse branches covering different possible
          routes. Best for "what are all the places this vessel might go?"
        - beam: Beam search for the single most likely path. Best for "what is the
          most probable trajectory?"

        RETURNS: A spatial dataset with predicted trajectory branches as LineStrings,
        ranked by log-density (confidence). Higher log-density = more likely route.

        IMPORTANT: Predictions are most reliable for 1-15 hours. Beyond ~20 hours,
        errors compound and predictions lose meaning. For long-term route analysis,
        use DetectRouteDeviations which evaluates short-horizon predictions at many
        points along a track.
    """),
)
async def predict_trajectory(
    ctx: Context,
    transition_table_dataset: WorkspaceObject = Field(
        description="BuildTransitionTable output dataset."
    ),
    lat: float = Field(description="Starting latitude."),
    lon: float = Field(description="Starting longitude."),
    speed: float = Field(description="Starting speed (knots)."),
    bearing: float = Field(description="Starting bearing (degrees)."),
    prediction_horizon_hours: float = Field(
        default=6.0,
        description="How far ahead to predict, in hours. Converted to steps internally using the transition table's sampling interval.",
    ),
    n_steps: int | None = Field(
        default=None,
        description="Override: explicit number of prediction steps. If provided, takes precedence over prediction_horizon_hours.",
    ),
    n_branches: int = Field(
        default=8, description="Number of trajectory branches to generate."
    ),
    mode: str = Field(
        default="diverse",
        description="Prediction mode: 'diverse' (multi-modal coverage) or 'beam' (highest likelihood).",
    ),
    hour: float | None = Field(
        default=None, description="Hour of day (0-24) for temporal conditioning."
    ),
    dow: float | None = Field(
        default=None,
        description="Day of week (0=Mon, 6=Sun) for temporal conditioning.",
    ),
    output_title: str = Field(description="Title for the output dataset."),
) -> list:
    """Predict trajectory branches from a fitted transition table."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        try:
            table = await load_artifact(
                companion_artifact_uri(
                    storage,
                    transition_table_dataset.id,
                    worker_ctx.workspace_id,
                    ".transition_table.npz",
                ),
                worker_ctx.workspace_id,
            )
        except Exception as e:
            _raise_tool_error(
                f"Failed to load transition table: {e}", ErrorCode.QUERY_ERROR
            )

        resolved_n_steps = table.resolve_n_steps(prediction_horizon_hours, n_steps)
        step_duration_hours = table.step_duration_hours

        try:
            if mode == "beam":
                branches = predict_beam(
                    table,
                    lat,
                    lon,
                    speed,
                    bearing,
                    n_steps=resolved_n_steps,
                    beam_width=n_branches,
                    hour=hour,
                    dow=dow,
                    step_duration_hours=step_duration_hours,
                )
            else:
                branches = predict_diverse(
                    table,
                    lat,
                    lon,
                    speed,
                    bearing,
                    n_steps=resolved_n_steps,
                    n_branches=n_branches,
                    hour=hour,
                    dow=dow,
                    step_duration_hours=step_duration_hours,
                )

            logger.info(
                f"Generated {len(branches)} trajectory branches "
                f"({mode} mode, {resolved_n_steps} steps = {resolved_n_steps * step_duration_hours:.1f}h)"
            )
        except Exception as e:
            _raise_tool_error(f"Prediction failed: {e}", ErrorCode.INVOCATION_ERROR)

        try:
            rows = []
            for i, branch in enumerate(branches):
                rows.append({
                    "branch_id": i,
                    "rank": i + 1,
                    "log_density": branch.log_density,
                    "n_steps": len(branch.positions) - 1,
                    "start_lat": branch.positions[0][0],
                    "start_lon": branch.positions[0][1],
                    "end_lat": branch.positions[-1][0],
                    "end_lon": branch.positions[-1][1],
                    "geometry": LineString([(p[1], p[0]) for p in branch.positions]),
                })

            gdf = gpd.GeoDataFrame(rows, geometry="geometry", crs="EPSG:4326")

            horizon_desc = f"{resolved_n_steps * step_duration_hours:.1f}h ({resolved_n_steps} steps)"
            return await storage.persist_and_respond(
                ctx=ctx,
                gdf=gdf,
                workspace_id=worker_ctx.workspace_id,
                tool_call_id=worker_ctx.tool_call_id,
                title=output_title,
                description=f"{len(branches)} predicted branches ({mode} mode, {horizon_desc} from [{lat:.3f}, {lon:.3f}])",
                summary=(
                    f"Predicted {len(branches)} trajectory branches over {horizon_desc}. "
                    f"Top branch log-density: {branches[0].log_density:.2f}. "
                    f"Start: ({lat:.4f}, {lon:.4f}), speed={speed:.1f}kn, bearing={bearing:.0f}°."
                ),
                # This tool generates exactly one row per predicted branch
                # and mints branch_id (dense 0..n-1) as that row's identity.
                # No base_dimensions: the input is a model artifact, not a
                # row source.
                identity_column="branch_id",
            )
        except Exception as e:
            _raise_tool_error(
                f"Failed to persist predictions: {e}", ErrorCode.INVOCATION_ERROR
            )


@app.tool(
    name="DetectRouteDeviations",
    description=dedent("""\
        Find vessels whose actual routes deviate from predicted/expected behavior.

        SCOPE IT WHEN THE QUESTION NAMES ENTITIES. Pass entity_ids to score only
        the entities asked about. Without it this returns a ranking truncated to
        n_anomalies, so an entity that does not appear cannot be distinguished
        from one that did not deviate — raising n_anomalies to hunt for a specific
        entity is the wrong move and can produce a false negative. The baseline is
        still learned from the whole dataset either way. Scoring a few entities is
        cheap, so scope first and then use a fine eval_interval_hours.

        WHEN TO USE:
        - User asks "which vessels are behaving anomalously?"
        - User asks "find vessels deviating from expected routes"
        - User asks "identify suspicious movement patterns"
        - User asks about route deviations, unexpected behavior, or anomalous paths
        - User asks "where should this vessel be going?"
        - ANY question about route/path anomalies, projected routes, or whether
          a vessel is going somewhere unexpected

        DO NOT use ScoreAnomaly for route-based questions — use THIS tool instead.
        ScoreAnomaly handles presence (unusual location) and destination (unusual
        endpoint). This tool handles route behavior: is the vessel's actual path
        consistent with what similar vessels do from the same state?

        HOW IT WORKS: Uses rolling trajectory prediction along each vessel's track.
        At regular intervals, predicts prediction_horizon_hours forward and compares
        against the actual future positions. eval_interval_hours sets that stride,
        and therefore the shortest deviation that can be seen at all — a two-hour
        diversion is invisible at a six-hour stride. Aggregates deviation scores across ALL
        evaluation points to produce a robust mean and max deviation per vessel.

        TRAIN/TEST WORKFLOW: For temporal anomaly detection (learn from history,
        detect in new data), first call BuildTransitionTable on training data,
        then pass the result as transition_table_dataset here along with the
        test data as dataset. This separates what is "normal" (training period)
        from what is being evaluated (test period).

        If transition_table_dataset is omitted, the tool builds the transition
        table internally from the input dataset (single-dataset mode).

        RETURNS: A dataset of the top-N most anomalous vessels with their deviation
        scores, actual vs predicted positions, and track geometries.
    """),
)
async def detect_route_deviations(
    ctx: Context,
    dataset: WorkspaceObject = Field(description="Input AIS dataset to score."),
    transition_table_dataset: WorkspaceObject | None = Field(
        default=None,
        description="Optional: a pre-built transition table from BuildTransitionTable. "
        "If provided, uses the learned patterns from this table instead of building "
        "one from the input dataset. Use this for train/test separation: build from "
        "historical data, then detect deviations in new data.",
    ),
    n_anomalies: int = Field(
        default=5, description="Number of top anomalous vessels to return."
    ),
    entity_ids: list[str] | None = Field(
        default=None,
        description="Optional: score only these entities, identified by their "
        "entity_id_col value. The baseline is still learned from every entity in "
        "the dataset — only the scoring is narrowed. Use this whenever the "
        "question is about specific entities ('has vessel X deviated?') rather "
        "than a ranking ('which vessels are deviating?'). Without it you must "
        "raise n_anomalies and hope the entity ranks highly, and an entity that "
        "does not appear is indistinguishable from one that did not deviate. "
        "Scoring a handful of entities is also cheap, so a fine "
        "eval_interval_hours becomes affordable.",
    ),
    prediction_horizon_hours: float = Field(
        default=6.0,
        description="How far ahead to predict at each evaluation point, in hours. Converted to steps internally using the detected sampling interval.",
    ),
    n_steps: int | None = Field(
        default=None,
        description="Override: explicit number of prediction steps. If provided, takes precedence over prediction_horizon_hours.",
    ),
    step_offset: int = Field(
        default=6,
        description="Steps between transitions. At 10-min sampling, 6 = 1 hour.",
    ),
    bandwidth_km: float = Field(
        default=5.0, description="Spatial kernel bandwidth in km."
    ),
    eval_interval_hours: float | None = Field(
        default=None,
        description="Time interval between evaluation points in hours. Controls how frequently along each track the model tests predictions. If None, defaults to step_offset observations apart. Use shorter intervals (1-2h) for tactical analysis, longer (12-24h) for multi-year datasets.",
    ),
    entity_id_col: str = Field(
        description="Column holding the entity/track identifier — the value that "
        "distinguishes one moving thing from another (vessel, aircraft, vehicle, "
        "device). Required: inspect the dataset schema and pass the actual name."
    ),
    time_col: str = Field(
        description="Column holding the observation timestamp. Required: inspect "
        "the dataset schema and pass the actual name."
    ),
    lat_col: str = Field(
        description="Column holding latitude in degrees. Required: inspect the "
        "dataset schema and pass the actual name."
    ),
    lon_col: str = Field(
        description="Column holding longitude in degrees. Required: inspect the "
        "dataset schema and pass the actual name."
    ),
    speed_col: str = Field(
        description="Column holding speed over ground in knots (may be named "
        "sog, spd, speed_knots, velocity, …). Required: inspect the dataset "
        "schema and pass the actual name."
    ),
    bearing_col: str = Field(
        description="Column holding heading/course over ground in degrees (may "
        "be named cog, course, brg, heading, …). Required: inspect the dataset "
        "schema and pass the actual name."
    ),
    output_title: str = Field(description="Title for the output dataset."),
) -> list:
    """Detect vessels deviating from expected routes using trajectory prediction."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        try:
            df = await read_dataset(storage, dataset.location, worker_ctx.workspace_id)
        except Exception as e:
            _raise_tool_error(f"Failed to read dataset: {e}", ErrorCode.QUERY_ERROR)

        _cols = resolve_cols(
            df,
            {
                "entity_id_col": entity_id_col,
                "time_col": time_col,
                "lat_col": lat_col,
                "lon_col": lon_col,
                "speed_col": speed_col,
                "bearing_col": bearing_col,
            },
        )
        entity_id_col = _cols["entity_id_col"]
        time_col = _cols["time_col"]
        lat_col = _cols["lat_col"]
        lon_col = _cols["lon_col"]
        speed_col = _cols["speed_col"]
        bearing_col = _cols["bearing_col"]

        # A transition table is a population model: it learns what movement is
        # normal by observing many entities crossing the same area. Built from a
        # single entity it learns that entity's own path, then predicts the entity
        # will follow its own path — circular, and unable to answer the question
        # the table exists for, which is whether a route is normal relative to
        # what others do.
        #
        # Checked before the work below, and outside the try, so the caller fails
        # fast and the message is not re-wrapped as a build failure. Observed in
        # practice: a table built from one vessel's 28 positions produced a
        # 12-hour prediction implying 26 knots for a vessel moving at 16, and
        # reported success.
        if transition_table_dataset is None:
            n_entities = df[entity_id_col].nunique()
            if n_entities < _MIN_ENTITIES_FOR_TRANSITION_TABLE:
                _raise_tool_error(
                    f"Without a pre-built transition_table_dataset this tool learns "
                    f"the baseline from the input, which needs multiple entities, but "
                    f"column {entity_id_col!r} holds only {n_entities}. Deviation is "
                    f"measured against what comparable entities do, so one entity "
                    f"cannot establish the baseline. Either pass every entity in the "
                    f"area, or supply transition_table_dataset from a population-wide "
                    f"BuildTransitionTable and score this entity against it.",
                    ErrorCode.SCHEMA_MISMATCH,
                )

        try:
            if transition_table_dataset is not None:
                try:
                    table = await load_artifact(
                        companion_artifact_uri(
                            storage,
                            transition_table_dataset.id,
                            worker_ctx.workspace_id,
                            ".transition_table.npz",
                        ),
                        worker_ctx.workspace_id,
                    )
                    logger.info(
                        f"Loaded pre-built transition table:"
                        f" {table.n_transitions} transitions"
                    )
                except Exception as e:
                    _raise_tool_error(
                        f"Failed to load transition table: {e}",
                        ErrorCode.QUERY_ERROR,
                    )
            else:
                cache_key = TransitionTableCache.cache_key(
                    dataset.location, step_offset, bandwidth_km
                )
                table = _get_cache().get(cache_key)

                if table is None:
                    # Table construction is CPU-bound (BallTree fitting) — run off
                    # the event loop to keep the MCP server responsive.
                    def _build_table():
                        transitions = extract_transitions(
                            df,
                            step_offset=step_offset,
                            entity_id_col=entity_id_col,
                            time_col=time_col,
                            lat_col=lat_col,
                            lon_col=lon_col,
                            speed_col=speed_col,
                            bearing_col=bearing_col,
                        )
                        return TransitionTable.build(
                            transitions,
                            bandwidth_km=bandwidth_km,
                            step_offset=step_offset,
                        )

                    table = await asyncio.to_thread(_build_table)
                    _get_cache().put(cache_key, table)
                    logger.info(
                        f"Built transition table: {table.n_transitions} transitions"
                    )
                else:
                    logger.info(
                        f"Reusing cached transition table:"
                        f" {table.n_transitions} transitions"
                    )
        except Exception as e:
            if "McpError" in type(e).__name__:
                raise
            _raise_tool_error(
                f"Failed to build transition table: {e}",
                ErrorCode.INVOCATION_ERROR,
            )

        resolved_n_steps = table.resolve_n_steps(prediction_horizon_hours, n_steps)

        # Narrow scoring to the requested entities, but only *after* the table has
        # been built. Filtering earlier would learn the baseline from the same
        # entities being scored, which is the circular setup the multi-entity guard
        # above exists to prevent: an entity would be compared against its own
        # behaviour and could not be found unusual.
        # Normalise to a plain list: only a real, non-empty sequence narrows the
        # scoring. A direct call that omits the argument leaves the raw FieldInfo
        # default behind, so guard on the type rather than on truthiness.
        wanted_entities = (
            [str(e) for e in entity_ids]
            if isinstance(entity_ids, (list, tuple, set))
            else []
        )

        n_all_entities = df[entity_id_col].nunique()
        scored_df = df
        if wanted_entities:
            wanted = set(wanted_entities)
            scored_df = df[df[entity_id_col].astype(str).isin(wanted)]
            found = set(scored_df[entity_id_col].astype(str).unique())
            missing = sorted(wanted - found)
            if scored_df.empty:
                _raise_tool_error(
                    f"None of the requested entity_ids are present in column "
                    f"{entity_id_col!r}. Requested: {sorted(wanted)}. Check the "
                    f"identifiers against the dataset before retrying.",
                    ErrorCode.QUERY_ERROR,
                )
            if missing:
                logger.warning(
                    f"entity_ids not present in the dataset, skipped: {missing}"
                )
            logger.info(
                f"Scoring {len(found)} requested entities against a baseline "
                f"learned from {df[entity_id_col].nunique()}"
            )

        try:
            # Run in a thread to avoid blocking the MCP event loop — this is
            # CPU-bound and can take minutes on large datasets.
            deviations = await asyncio.to_thread(
                evaluate_route_deviations,
                table,
                scored_df,
                entity_id_col=entity_id_col,
                time_col=time_col,
                lat_col=lat_col,
                lon_col=lon_col,
                speed_col=speed_col,
                bearing_col=bearing_col,
                n_steps=resolved_n_steps,
                step_offset=step_offset,
                eval_interval_hours=eval_interval_hours,
                max_workers=app.state.config.deviation_max_workers,
            )
        except Exception as e:
            _raise_tool_error(
                f"Deviation analysis failed: {e}", ErrorCode.INVOCATION_ERROR
            )

        # Empty result is a user-facing condition, not an internal failure — raise
        # it outside the try above so it is not re-wrapped as a generic error.
        if not deviations:
            _raise_tool_error(
                "No entities with sufficient data for deviation analysis. An "
                "entity needs step_offset * (n_steps + 2) observations to be "
                "scored at all; a coarse eval_interval_hours reduces this further. "
                "Try a finer eval_interval_hours, a shorter horizon, or check the "
                "entity's track is continuous.",
                ErrorCode.INVOCATION_ERROR,
            )

        # Deviations are already ranked by mean deviation — take top N.
        top = deviations[:n_anomalies]

        horizon_desc = f"{resolved_n_steps * table.step_duration_hours:.1f}h ({resolved_n_steps} steps)"

        # State the scope and the baseline explicitly. A caller who scoped to a few
        # entities should not have to infer it, and a baseline learned from the
        # scored data is a caveat that belongs with the number rather than in docs.
        scope_note = (
            f"Scored {len(deviations)} of the {n_all_entities} entities in the "
            f"dataset, as requested via entity_ids. "
            if wanted_entities
            else ""
        )
        baseline_note = (
            "Baseline learned from every entity in this dataset, including the "
            "ones scored — treat scores as relative within this population "
            "rather than against an independent norm. Pass "
            "transition_table_dataset for train/test separation. "
            if transition_table_dataset is None
            else "Baseline learned from a separate transition table. "
        )
        logger.info(
            f"Found {len(deviations)} entities with deviations. "
            f"Top: {top[0].entity_id} mean={top[0].mean_deviation_km:.1f}km "
            f"max={top[0].max_deviation_km:.1f}km"
        )

        try:
            gdf = RouteDeviationRecord.to_geodataframe(top)

            return await storage.persist_and_respond(
                ctx=ctx,
                gdf=gdf,
                workspace_id=worker_ctx.workspace_id,
                tool_call_id=worker_ctx.tool_call_id,
                title=output_title,
                description=(
                    f"Top {len(top)} route deviations (rolling {horizon_desc} evaluation). "
                    f"Max mean deviation: {top[0].mean_deviation_km:.1f} km."
                ),
                summary=(
                    f"Analyzed {len(deviations)} entities using rolling prediction "
                    f"({horizon_desc} horizon at {top[0].n_eval_points} evaluation points per track). "
                    f"{scope_note}{baseline_note}"
                    f"Top {len(top)} anomalies:\n"
                    + "\n".join(
                        f"  {d.entity_id}: mean={d.mean_deviation_km:.1f}km, "
                        f"max={d.max_deviation_km:.1f}km "
                        f"(evaluated at {d.n_eval_points} points)"
                        for d in top
                    )
                ),
                # evaluate_route_deviations produces exactly one record per
                # scored entity, so entity_id is unique per row. Lineage
                # carries from the single row-source input (the optional
                # transition table is a model artifact), minus the tabular
                # axis — each row aggregates a whole track.
                identity_column="entity_id",
                base_dimensions=without_tabular(dataset.dimensions),
            )
        except Exception as e:
            _raise_tool_error(
                f"Failed to persist results: {e}", ErrorCode.INVOCATION_ERROR
            )
