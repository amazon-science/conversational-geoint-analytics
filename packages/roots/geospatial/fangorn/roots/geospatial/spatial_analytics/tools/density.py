"""Density estimation tools: AnalyzeSignal, BuildKDE, FindHotspots, EvaluateDensity."""

from __future__ import annotations

import asyncio
from textwrap import dedent

import geopandas as gpd
import numpy as np
import pandas as pd
from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field
from shapely.geometry import Polygon

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.core.inline_data import build_data_block
from fangorn.roots.geospatial.science import signal
from fangorn.roots.geospatial.science.cells import compute_cell_counts
from fangorn.roots.geospatial.science.density import (
    build_grid,
    find_hotspots,
    grid_resolvable_bandwidth_km,
    kde_grid_bounds,
)
from fangorn.roots.geospatial.science.kde import (
    CompositeCyclicDecayKernel,
    CyclicKernel,
    DecayKernel,
    GaussianKernel,
    ProductKDE,
    SpatialKernel,
    VonMisesKernel,
)
from fangorn.roots.geospatial.science.schema import resolve_col  # noqa: F811
from fangorn.roots.geospatial.science.signal import analyze_cell_periodicity
from fangorn.roots.geospatial.science.spatial.h3 import assign_h3_cells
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
    name="AnalyzeSignal",
    description=dedent("""\
        Analyze a dimension of spatial-temporal data to characterize its
        structure and produce kernel parameters for KDE construction.

        WHEN TO USE: Always run this before BuildKDE. The diagnostics tell you
        which kernels to combine and what bandwidth to use. Without this step
        you are guessing at KDE parameters.

        DIMENSIONS AND WHAT THEY REVEAL:
        - "periodicity": FFT-based cycle detection with permutation-test p-values.
          Use when you suspect repeating patterns (daily schedules, tidal cycles,
          weekly rhythms). Returns dominant periods with statistical significance.
          If total_cycle_power > 0.3 and dominant period has pvalue < 0.05, use
          "spatial,cyclic" kernels in BuildKDE.
        - "spatial": Nearest-neighbor bandwidth estimation. Always run this —
          it tells you the right bandwidth_km for BuildKDE. High density_cv (>1.5)
          means clustered data → use adaptive=True. The returned bandwidth_km is
          data-driven and should replace the default 80km. Check
          bandwidth_clamped: when true the value is a bound rather than a
          measurement of your data, and bandwidth_km_derived shows what the data
          implied. extent_km is the scale to read both against — a bandwidth
          approaching the extent will smooth the whole scene into one blob.
        - "distribution": Skewness/kurtosis of a scalar column (typically speed).
          Reveals whether data is heavy-tailed (log_transform=True) or normal.
          Use when building a KDE with a "speed" kernel.
        - "circular": Directional concentration of bearing/course data. High R1
          (>0.5) means strong directional preference. Low R1 with high R2 means
          bidirectional flow (e.g. a shipping lane). Use when building a KDE
          with a "bearing" kernel.
        - "trend": Monotonic trend detection over time. High slope_pct_month
          means activity is increasing or decreasing. If |slope| > 10%, use
          "spatial,decay" kernels in BuildKDE to weight recent data more.

        TYPICAL WORKFLOW:
        1. AnalyzeSignal(spatial) → get bandwidth_km and adaptive flag
        2. AnalyzeSignal(periodicity) → check for temporal cycles
        3. BuildKDE with informed kernel choice and bandwidth"""),
    annotations=_READONLY,
)
async def analyze_signal(
    ctx: Context,
    dataset: WorkspaceObject = Field(description="Dataset to analyze."),
    dimension: str = Field(
        description="One of: periodicity, spatial, distribution, circular, trend.",
    ),
    lat_col: str = Field(default="latitude", description="Latitude column."),
    lon_col: str = Field(default="longitude", description="Longitude column."),
    time_col: str = Field(default="timestamp", description="Timestamp column."),
    speed_col: str = Field(default="speed", description="Speed column."),
    bearing_col: str = Field(default="bearing", description="Bearing/course column."),
    entity_id_col: str | None = Field(
        default=None,
        description="Column identifying each distinct entity (e.g. mmsi, craft_id, "
        "vessel_id, device_id). REQUIRED for the 'trend' and 'periodicity' "
        "dimensions, which count distinct entities per cell over time; ignored by "
        "the others. Inspect the dataset schema and pass the actual name.",
    ),
    stride_hours: float = Field(default=3.0, description="Time bin width in hours."),
    h3_resolution: int = Field(default=4, description="H3 resolution (3-6)."),
) -> list:
    """Run signal analysis on a dataset dimension."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        try:
            df = await read_dataset(storage, dataset.location, worker_ctx.workspace_id)
        except Exception as e:
            _raise_tool_error(f"Failed to read dataset: {e}", ErrorCode.QUERY_ERROR)

        # Resolve columns lazily — each dimension consumes a different subset,
        # so resolving only what a dimension uses lets a dataset that lacks an
        # unrelated column (e.g. no bearing for a spatial signal) still run,
        # while a genuinely missing column raises a descriptive error.
        try:
            if dimension == "spatial":
                lat_col = resolve_col(df, lat_col)
                lon_col = resolve_col(df, lon_col)
                result = signal.analyze_spatial(
                    df[lat_col].values,
                    df[lon_col].values,
                )
            elif dimension == "circular":
                bearing_col = resolve_col(df, bearing_col)
                result = signal.analyze_circular(df[bearing_col].values)
            elif dimension == "distribution":
                speed_col = resolve_col(df, speed_col)
                result = signal.analyze_distribution(df[speed_col].values)
            elif dimension == "trend":
                lat_col = resolve_col(df, lat_col)
                lon_col = resolve_col(df, lon_col)
                time_col = resolve_col(df, time_col)
                df_h3 = assign_h3_cells(df, lat_col, lon_col, h3_resolution)
                cc = compute_cell_counts(
                    df_h3,
                    entity_id_col=_require_entity_col(
                        df, entity_id_col, needed_for="The 'trend' dimension"
                    ),
                    time_col=time_col,
                    stride=pd.Timedelta(hours=stride_hours),
                )
                vals = (
                    cc.groupby("timestamp")["entity_count"].sum().values.astype(float)
                )
                result = signal.analyze_trend(vals, stride_hours=stride_hours)
            elif dimension == "periodicity":
                lat_col = resolve_col(df, lat_col)
                lon_col = resolve_col(df, lon_col)
                time_col = resolve_col(df, time_col)
                df_h3 = assign_h3_cells(df, lat_col, lon_col, h3_resolution)
                cc = compute_cell_counts(
                    df_h3,
                    entity_id_col=_require_entity_col(
                        df, entity_id_col, needed_for="The 'periodicity' dimension"
                    ),
                    time_col=time_col,
                    stride=pd.Timedelta(hours=stride_hours),
                )
                vals = (
                    cc.groupby("timestamp")["entity_count"].sum().values.astype(float)
                )
                result = signal.analyze_periodicity(vals, stride_hours=stride_hours)
            else:
                _raise_tool_error(
                    f"Unknown dimension '{dimension}'",
                    ErrorCode.QUERY_ERROR,
                )
        except Exception as e:
            if "McpError" in type(e).__name__:
                raise
            _raise_tool_error(f"Analysis failed: {e}", ErrorCode.INVOCATION_ERROR)

        # Clean DataFrames from result for JSON serialization
        cleaned = {}
        for k, v in result.items():
            if isinstance(v, pd.DataFrame):
                cleaned[k] = v.to_dict(orient="records")
            else:
                cleaned[k] = v
        return text_result(cleaned)


@app.tool(
    name="BuildKDE",
    description=dedent("""\
        Build a kernel density estimate from spatial-temporal observation data.

        WHEN TO USE: After AnalyzeSignal has characterized the data. This is the
        foundation for hotspot detection (FindHotspots), density queries
        (EvaluateDensity), and presence anomaly scoring (ScoreAnomaly).

        KERNEL SELECTION GUIDE (based on AnalyzeSignal results):
        - "spatial" alone: No significant temporal structure. Good baseline for
          understanding where activity concentrates regardless of time.
        - "spatial,cyclic": Strong periodicity detected (total_cycle_power > 0.3,
          dominant period pvalue < 0.05). Time is treated as a repeating phase —
          an observation from months ago at noon is as relevant as yesterday at
          noon. The KDE will shift based on query time, revealing how activity
          patterns change through the cycle (e.g., day vs night, weekday vs weekend).
        - "spatial,decay": Trending data (|slope_pct_month| > 10%). Time is
          treated as a one-way arrow — recent observations matter more because
          the situation is changing. Good for evolving situations like growing
          ports, shifting routes, or expanding conflict zones.
        - "spatial,cyclic,decay": Both periodicity AND trend detected. Combines
          phase-aware weighting with recency bias — e.g., a port with daily
          operational cycles that is also growing year-over-year.
        - "spatial,speed": Joint spatial-speed density. Reveals where fast vs
          slow activity concentrates. Useful for distinguishing transit zones
          from stationary areas.
        - "spatial,bearing": Joint spatial-directional density. Reveals
          directional traffic patterns. Useful for identifying shipping lanes
          and approach corridors.

        BANDWIDTH: Use the bandwidth_km from AnalyzeSignal(spatial). Smaller
        bandwidth = finer detail but noisier. Larger = smoother but may merge
        distinct clusters. The data-driven estimate is usually best — but check
        bandwidth_clamped first: when true you are being handed a bound, not a
        measurement. Read the value against extent_km, not in absolute terms. A
        10km bandwidth is fine across a coastline and covers a third of a 33km
        harbour, which collapses the harbour into one blob.

        ADAPTIVE BANDWIDTH: Use adaptive=True when density_cv > 1.5 (from
        AnalyzeSignal spatial). This uses wider bandwidth in sparse areas and
        narrower in dense areas, preventing over-smoothing of clusters. It is not
        a substitute for choosing a bandwidth: its pilot radius IS the bandwidth
        you pass, and it is bounded to a factor of clamp_factor (default 4) around
        it. Given a bandwidth far too large for the scene, almost every point has
        thousands of neighbours, the local correction is about 1, and adaptive is
        blind to structure it has already smoothed over — measured, a 10km
        bandwidth on a 35km harbour gave per-point bandwidths of 8.1-40km, while
        the 0.26km the data implied gave 0.1-1.05km and distinguished tight
        terminals from a diffuse anchorage."""),
)
async def build_kde(
    ctx: Context,
    dataset: WorkspaceObject = Field(description="Input dataset with observations."),
    kernels: str = Field(
        default="spatial",
        description="Comma-separated kernel specs: spatial, cyclic, decay, speed, bearing.",
    ),
    bandwidth_km: float = Field(default=80.0, description="Spatial bandwidth in km."),
    adaptive: bool = Field(default=True, description="Use adaptive spatial bandwidth."),
    lat_col: str = Field(default="latitude", description="Latitude column."),
    lon_col: str = Field(default="longitude", description="Longitude column."),
    time_col: str = Field(default="timestamp", description="Timestamp column."),
    speed_col: str = Field(default="speed", description="Speed column."),
    bearing_col: str = Field(default="bearing", description="Bearing column."),
    entity_id_col: str | None = Field(
        default=None,
        description="Column identifying each distinct entity (e.g. mmsi, craft_id, "
        "vessel_id, device_id). REQUIRED when 'cyclic' is among the kernels, "
        "which counts distinct entities per cell over time; ignored otherwise. "
        "Inspect the dataset schema and pass the actual name.",
    ),
    h3_resolution: int = Field(
        default=4, description="H3 resolution for cyclic kernel."
    ),
    output_title: str = Field(description="Title for the output dataset."),
) -> list:
    """Build a ProductKDE and persist to S3."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        try:
            df = await read_dataset(storage, dataset.location, worker_ctx.workspace_id)
        except Exception as e:
            _raise_tool_error(f"Failed to read dataset: {e}", ErrorCode.QUERY_ERROR)

        max_obs = app.state.config.max_kde_observations
        if len(df) > max_obs:
            df = df.sample(n=max_obs, random_state=42)
            logger.info(f"Downsampled to {max_obs} observations for KDE fitting")

        kernel_names = [k.strip() for k in kernels.split(",")]
        kde_kernels = {}
        kde_data = {}
        info = {"kernels": kernel_names, "n_observations": len(df)}

        # Resolve columns lazily inside each kernel branch — a "spatial" KDE
        # needs only lat/lon, so a dataset without a speed/bearing column must
        # not fail before those kernels are even requested. A genuinely missing
        # required column still raises a descriptive error at the point of use.
        try:
            _pending_cyclic = None
            _pending_decay = None

            for name in kernel_names:
                if name == "spatial":
                    lat_col = resolve_col(df, lat_col)
                    lon_col = resolve_col(df, lon_col)
                    sp = signal.analyze_spatial(df[lat_col].values, df[lon_col].values)
                    kp = sp["kernel_params"]
                    kp["bandwidth_km"] = bandwidth_km
                    kp["adaptive"] = adaptive
                    sk = SpatialKernel(**kp)
                    lats = df[lat_col].values
                    lons = df[lon_col].values
                    sk.fit(lats, lons)
                    kde_kernels["space"] = sk
                    kde_data["space"] = np.column_stack([lats, lons])
                    info["spatial"] = {
                        "bandwidth_km": bandwidth_km,
                        "adaptive": adaptive,
                    }
                elif name == "cyclic":
                    lat_col = resolve_col(df, lat_col)
                    lon_col = resolve_col(df, lon_col)
                    time_col = resolve_col(df, time_col)
                    df_h3 = assign_h3_cells(df, lat_col, lon_col, h3_resolution)
                    entity_id_col = _require_entity_col(
                        df, entity_id_col, needed_for="The 'cyclic' kernel"
                    )
                    cc = compute_cell_counts(
                        df_h3,
                        entity_id_col=entity_id_col,
                        time_col=time_col,
                    )
                    cp = analyze_cell_periodicity(cc)
                    cell_periods = cp["cell_periods"]
                    obs_groups = df_h3["h3_cell"].values
                    _pending_cyclic = CyclicKernel(
                        cell_periods=cell_periods,
                        obs_groups=obs_groups,
                    )
                    kde_data["time"] = df[time_col].values
                    info["cyclic"] = {
                        "cells_with_cycles": cp["n_cells_with_cycles"],
                        "cycle_coverage": cp["cycle_coverage"],
                    }
                elif name == "decay":
                    time_col = resolve_col(df, time_col)
                    ts = pd.to_datetime(df[time_col])
                    tr = signal.analyze_trend(
                        ts.groupby(ts.dt.floor("3h")).count().values.astype(float),
                        stride_hours=3.0,
                    )
                    kp = tr["kernel_params"]
                    _pending_decay = DecayKernel(**kp)
                    kde_data["time"] = df[time_col].values
                    info["decay"] = kp
                elif name == "speed":
                    speed_col = resolve_col(df, speed_col)
                    diag = signal.analyze_distribution(df[speed_col].values)
                    kp = diag["kernel_params"]
                    if "speed" in kde_kernels:
                        _raise_tool_error(
                            "Duplicate kernel key 'speed'",
                            ErrorCode.QUERY_ERROR,
                        )
                    kde_kernels["speed"] = GaussianKernel(**kp)
                    kde_data["speed"] = df[speed_col].values
                    info["speed"] = kp
                elif name == "bearing":
                    bearing_col = resolve_col(df, bearing_col)
                    diag = signal.analyze_circular(df[bearing_col].values)
                    kp = diag["kernel_params"]
                    if "bearing" in kde_kernels:
                        _raise_tool_error(
                            "Duplicate kernel key 'bearing'",
                            ErrorCode.QUERY_ERROR,
                        )
                    kde_kernels["bearing"] = VonMisesKernel(**kp)
                    kde_data["bearing"] = df[bearing_col].values
                    info["bearing"] = kp
                else:
                    _raise_tool_error(
                        f"Unknown kernel '{name}'",
                        ErrorCode.QUERY_ERROR,
                    )

            if _pending_cyclic and _pending_decay:
                kde_kernels["time"] = CompositeCyclicDecayKernel(
                    cyclic=_pending_cyclic,
                    decay=_pending_decay,
                )
            elif _pending_cyclic:
                kde_kernels["time"] = _pending_cyclic
            elif _pending_decay:
                kde_kernels["time"] = _pending_decay

            kde = ProductKDE(kernels=kde_kernels, data=kde_data)
        except Exception as e:
            if "McpError" in type(e).__name__:
                raise
            _raise_tool_error(f"KDE build failed: {e}", ErrorCode.INVOCATION_ERROR)

        # Bounds describe the spatial extent the grid is built over, so they only
        # exist for a KDE with a spatial kernel. Computed *before* anything is
        # persisted: this step used to run after persist_and_respond and read
        # df[lat_col] unconditionally, so a speed-only KDE over a frame with no
        # coordinates left the summary dataset in the workspace and then reported
        # "Failed to persist KDE: 'latitude'" — blaming persistence for a missing
        # column.
        bounds = None
        if "space" in kde_kernels:
            try:
                bounds = kde_grid_bounds(df[lat_col].values, df[lon_col].values)
            except Exception as e:
                _raise_tool_error(
                    f"Could not compute spatial bounds for the grid: {e}",
                    ErrorCode.SCHEMA_MISMATCH,
                )

        # Persist: save a summary parquet + companion artifact of the fitted KDE
        try:
            summary_df = pd.DataFrame([info])
            gdf = gpd.GeoDataFrame(summary_df)

            # No identity and no base_dimensions: this one-row frame is model
            # metadata about the fitted KDE, not row-derived data — the
            # input's axes describe its observations, not this summary.
            result = await storage.persist_and_respond(
                ctx=ctx,
                gdf=gdf,
                workspace_id=worker_ctx.workspace_id,
                tool_call_id=worker_ctx.tool_call_id,
                title=output_title,
                description=f"KDE with kernels: {kernels}",
                summary=f"Built KDE with {len(df)} observations, kernels: {kernels}",
            )

            parquet_loc = storage.get_output_location(
                worker_ctx.workspace_id,
                worker_ctx.tool_call_id,
            )
            kde_uri = artifact_uri(parquet_loc, ".kde.npz")
            await save_artifact(kde_uri, kde)

            # Grid bounds, for FindHotspots. Absent for a non-spatial KDE, which
            # cannot be gridded — FindHotspots rejects that case by name.
            if bounds is not None:
                bounds_uri = artifact_uri(parquet_loc, ".bounds.npz")
                await save_artifact(bounds_uri, bounds)

            return result
        except Exception as e:
            _raise_tool_error(f"Failed to persist KDE: {e}", ErrorCode.INVOCATION_ERROR)


def _resolve_kde_to_grid(
    kde: ProductKDE, avg_cell_km: float
) -> tuple[ProductKDE, dict | None]:
    """Widen a KDE's spatial kernel to what a grid of this cell size can carry.

    Returns the KDE to evaluate, plus a description of the change when the
    bandwidth had to be raised so the caller can report it rather than silently
    analysing a different surface than the one that was asked for. Returns the
    KDE untouched when the grid already resolves the kernel.
    """
    sk = kde.kernels.get("space")
    coords = kde.data.get("space")
    if sk is None or coords is None:
        return kde, None

    requested = float(sk.bandwidth_km)
    resolvable = grid_resolvable_bandwidth_km(requested, avg_cell_km)
    if resolvable <= requested:
        return kde, None

    widened = SpatialKernel(
        bandwidth_km=resolvable,
        adaptive=sk.adaptive,
        clamp_factor=sk.clamp_factor,
        kernel=sk.kernel,
    ).fit(coords[:, 0], coords[:, 1])

    return (
        ProductKDE(kernels={**kde.kernels, "space": widened}, data=kde.data),
        {
            "requested_bandwidth_km": requested,
            "effective_bandwidth_km": resolvable,
            "avg_cell_km": float(avg_cell_km),
        },
    )


@app.tool(
    name="FindHotspots",
    description=dedent("""\
        Identify areas of concentrated activity using KDE + watershed segmentation.

        WHEN TO USE: After BuildKDE, when you need to identify distinct areas of
        concentrated activity. This is a prerequisite for TagVisits (which assigns
        observations to hotspots), and therefore for all downstream track analysis
        (corridors, OD matrix, dwell, entity profiling).

        WHAT IT RETURNS: A spatial dataset of hotspot polygons, each with:
        - centroid: density-weighted center (lat, lon)
        - peak_density: activity intensity at the peak
        - prominence: how distinct from neighbors (peak minus saddle density).
          High prominence = well-separated cluster. Low = merged with neighbor.
        - total_obs: count of the observations the KDE was fitted on that fall
          inside the boundary. Note BuildKDE downsamples above its observation
          cap, so this is a count of what was modelled, not of the source dataset.
        - area_cells: spatial extent (small = compact port/facility, large = spread corridor)
        - boundary polygon: visualizable on the map, used by TagVisits for membership

        TUNING:
        - min_distance_km: Omit it and the separation is derived from the analysis
          extent, which is usually what you want — "distinct clusters" means
          something different across a harbour and across a coastline. Set it only
          to override: increase to merge nearby peaks, decrease to separate
          adjacent berths. It no longer affects which parts of the map are
          searched; peaks at the edge of your data are found at any value.
        - min_prominence: Increase to keep only the most distinct hotspots.
          Decrease to include subtle secondary clusters.
        - grid_resolution: Higher = finer boundaries but slower. 100 is usually sufficient.
          A bandwidth narrower than one grid cell cannot be represented by the
          grid, so hotspots are cut at an effective bandwidth of two cells and the
          summary says so. Raise grid_resolution to resolve finer structure — this
          is the knob for a tight cluster inside a wide extent, where the
          bandwidth AnalyzeSignal derives from ping spacing is far below the cell.

        INTERPRETING RESULTS:
        - 0 hotspots: Data may be too sparse or too uniform. Try lower min_prominence
          or larger bandwidth_km in BuildKDE.
        - Many small hotspots: May need larger min_distance_km to merge.
        - One giant hotspot: May need smaller bandwidth_km in BuildKDE. Check
          whether AnalyzeSignal(spatial) reported bandwidth_clamped — if so the
          bandwidth you used was a bound, not a measurement of your data.
        - Only the densest cluster: a much denser cluster elsewhere can push the
          others below min_peak_fraction (5% of the global maximum). Lower it to
          recover diffuse anchorages alongside tight terminals."""),
)
async def find_hotspots_tool(
    ctx: Context,
    kde_dataset: WorkspaceObject = Field(description="BuildKDE output dataset."),
    min_distance_km: float | None = Field(
        default=None,
        description="Minimum separation between hotspot peaks. Omit to derive it "
        "from the analysis extent (5% of the grid width), which is usually right: "
        "a separation that suits a coastline is wider than a harbour. A fixed 30km "
        "exceeded the whole grid at harbour scale and returned zero hotspots.",
    ),
    min_prominence: float = Field(
        default=0.1,
        description="Minimum prominence as fraction of peak density.",
    ),
    min_peak_fraction: float = Field(
        default=0.05,
        description="Minimum peak density as a fraction of the global maximum. "
        "Rejects near-zero-density peaks (e.g. transiting pings lingering at a "
        "route waypoint) that would otherwise register as spurious hotspots. "
        "Set to 0 to disable.",
    ),
    grid_resolution: int = Field(
        default=100,
        description="Grid resolution (points per axis).",
    ),
    query_time: str | None = Field(
        default=None,
        description="ISO timestamp for temporal kernels (cyclic/decay). "
        "Required if KDE includes temporal kernels. Defaults to median observation time.",
    ),
    output_title: str = Field(description="Title for the output dataset."),
) -> list:
    """Find hotspots from a fitted KDE."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        try:
            kde = await load_artifact(
                companion_artifact_uri(
                    storage, kde_dataset.id, worker_ctx.workspace_id, ".kde.npz"
                ),
                worker_ctx.workspace_id,
            )
        except Exception as e:
            _raise_tool_error(
                f"Failed to load KDE artifact: {e}",
                ErrorCode.QUERY_ERROR,
            )

        # Hotspots are cut from a spatial grid, so a KDE without a spatial kernel
        # cannot produce them. Say so by name: the bounds artifact is simply absent
        # for such a KDE, and reporting that as a failed artifact load would
        # send the caller looking for a storage problem. Point at the tool that
        # does answer "where are the modes in this dimension", because that is
        # usually what a caller who built a speed KDE was after.
        if "space" not in kde.kernels:
            _raise_tool_error(
                f"This KDE has no spatial dimension (kernels: "
                f"{', '.join(kde.kernels) or 'none'}), and hotspots are polygons "
                f"cut from a lat/lon grid. For modes in a non-spatial dimension — "
                f"speed regimes, heading modes — use ProfileRegion, which reports "
                f"each mode's value and density. For hotspots, rebuild the KDE "
                f"with the 'spatial' kernel included.",
                ErrorCode.SCHEMA_MISMATCH,
            )

        try:
            bounds = await load_artifact(
                companion_artifact_uri(
                    storage, kde_dataset.id, worker_ctx.workspace_id, ".bounds.npz"
                ),
                worker_ctx.workspace_id,
            )
        except Exception as e:
            _raise_tool_error(
                f"Failed to load KDE artifact: {e}",
                ErrorCode.QUERY_ERROR,
            )

        try:
            grid = build_grid(bounds, grid_res=grid_resolution)
            grid_lats = grid["grid_lats"]
            grid_lons = grid["grid_lons"]

            # Hotspots are cut from a gridded surface, so the kernel has to be
            # something this grid can represent. A bandwidth narrower than a cell
            # aliases: peak heights become an artefact of where grid nodes fall
            # rather than a measurement, and min_peak_fraction then culls real
            # clusters whose peak node landed off-centre. AnalyzeSignal recommends
            # a bandwidth from nearest-neighbour spacing, knowing nothing about
            # the grid it will be sampled on, and grid_resolution is chosen
            # knowing nothing about the bandwidth — this is the only place both
            # numbers exist, so it is the only place they can be reconciled.
            kde, smoothed_to_grid = _resolve_kde_to_grid(kde, grid["avg_cell_km"])

            grid_data = kde.precompute_grid(grid_lats, grid_lons)

            query = {}
            for name in kde.kernels:
                if name == kde._spatial_key:
                    continue
                if name == "time":
                    if query_time is not None:
                        query["time"] = pd.Timestamp(query_time)
                    else:
                        dti = pd.to_datetime(kde.data["time"])
                        # Compute median via int64 using the index's own
                        # resolution unit (pandas 3.x uses microseconds,
                        # not nanoseconds).
                        median_int = int(np.median(dti.astype(np.int64)))
                        query["time"] = pd.Timestamp(median_int, unit=dti.unit)
                elif name in kde.data:
                    query[name] = float(np.median(kde.data[name]))

            density_flat = kde.evaluate_grid(grid_data, query)
            density = density_flat.reshape(grid_resolution, grid_resolution)

            # total_obs is advertised as a count, so it needs the observations to
            # count. Without them find_hotspots reports 0 for every hotspot, which
            # reads as "an area of concentrated activity containing nothing" —
            # self-contradictory evidence for anything downstream that has to
            # explain the result. The KDE carries the coordinates it was fitted
            # on, which is the right population to attribute: these are the
            # observations that produced the density being segmented.
            spatial_obs = kde.data.get("space")
            obs_frame = (
                pd.DataFrame({"LAT": spatial_obs[:, 0], "LON": spatial_obs[:, 1]})
                if spatial_obs is not None
                else None
            )

            hotspots = find_hotspots(
                density,
                grid_lats,
                grid_lons,
                df=obs_frame,
                min_distance_km=min_distance_km,
                min_prominence=min_prominence,
                min_peak_fraction=min_peak_fraction,
            )
        except Exception as e:
            _raise_tool_error(
                f"Hotspot detection failed: {e}",
                ErrorCode.INVOCATION_ERROR,
            )

        # Say when the surface analysed was not the one the KDE describes, so a
        # caller comparing this against BuildKDE's bandwidth is not left guessing.
        if smoothed_to_grid:
            smoothing_note = (
                f" The KDE's {smoothed_to_grid['requested_bandwidth_km']:.3g}km "
                f"bandwidth is narrower than this grid's "
                f"{smoothed_to_grid['avg_cell_km']:.3g}km cell, which cannot "
                f"represent it, so hotspots were cut at an effective bandwidth of "
                f"{smoothed_to_grid['effective_bandwidth_km']:.3g}km. Raise "
                f"grid_resolution to resolve finer structure."
            )
        else:
            smoothing_note = ""

        if not hotspots:
            return storage.empty_result(
                workspace_id=worker_ctx.workspace_id,
                tool_call_id=worker_ctx.tool_call_id,
                title=output_title,
                description="Activity hotspots from KDE",
                summary=(
                    f"No hotspots detected with current parameters.{smoothing_note}"
                ),
            )

        records = []
        geometries = []
        for i, hs in enumerate(hotspots):
            boundary = hs.get("boundary", [])
            if boundary and len(boundary) >= 3:
                # boundary is [(lat, lon), ...] — convert to (lon, lat) for Shapely
                poly = Polygon([(lon, lat) for lat, lon in boundary])
                geometries.append(poly)
            else:
                geometries.append(None)
            records.append({
                "hotspot_index": i,
                "label": hs.get("label", f"Hotspot {i}"),
                "centroid_lat": hs["centroid"][0],
                "centroid_lon": hs["centroid"][1],
                "peak_density": hs["peak_density"],
                "prominence": hs["prominence"],
                "total_obs": hs.get("total_obs", 0),
                "area_cells": hs["area_cells"],
            })

        gdf = gpd.GeoDataFrame(records, geometry=geometries, crs="EPSG:4326")

        # Also save the raw hotspot dicts for downstream tools
        hs_uri = artifact_uri(
            storage.get_output_location(
                worker_ctx.workspace_id,
                worker_ctx.tool_call_id,
            ),
            ".hotspots.npz",
        )
        await save_artifact(hs_uri, hotspots)

        # Serialize off the shared event loop; to_thread (not run_in_executor)
        # keeps build_data_block's trace context on its size logs.
        data_block = await asyncio.to_thread(
            build_data_block,
            gdf,
            max_bytes=app.state.config.max_inline_result_bytes,
            drop_geometry=True,
        )
        geom_col = getattr(gdf, "_geometry_column_name", None)
        attr_cols = ", ".join(str(c) for c in gdf.columns if c != geom_col)

        # The prose has to match what is actually attached. On the chat path the
        # DATA block is stripped from the model's view, so this sentence is all
        # the agent has — promising inline rows the fuse withheld would send it
        # looking for data that is not there.
        rows_note = (
            f"Attribute columns ({attr_cols}) are returned inline; geometry "
            f"stays on the handle."
            if data_block is not None
            else f"Columns ({attr_cols}) are on the handle — the result was too "
            f"large to return inline; query it to read the rows."
        )

        response = await storage.persist_and_respond(
            ctx=ctx,
            gdf=gdf,
            workspace_id=worker_ctx.workspace_id,
            tool_call_id=worker_ctx.tool_call_id,
            title=output_title,
            description=f"Found {len(hotspots)} activity hotspots",
            summary=f"Detected {len(hotspots)} hotspots. {rows_note}{smoothing_note}",
            crs="EPSG:4326",
            # This tool generates exactly one row per hotspot and mints
            # hotspot_index (dense 0..n-1) as that row's identity. No
            # base_dimensions: the input is a KDE model artifact, not a row
            # source.
            identity_column="hotspot_index",
        )
        if data_block is not None:
            response.append(data_block)
        return response


@app.tool(
    name="EvaluateDensity",
    description=dedent("""\
        Evaluate density at specific points using a fitted KDE.

        WHEN TO USE: When you need to know how much activity is concentrated at
        specific locations or times. Useful for:
        - Comparing activity levels between locations ("Is point A busier than B?")
        - Checking temporal variation at one location ("Is this port busier at night?")
        - Validating whether a reported location is in a high-activity area

        INTERPRETING RESULTS: Density values are relative — compare them to each
        other rather than interpreting absolute magnitudes. A density of 0.001 at
        point A vs 0.0001 at point B means A has ~10x more concentrated activity.
        Zero density means no historical activity within the KDE bandwidth.

        For temporal KDEs (built with cyclic or decay kernels), provide timestamps
        to see how density varies over time at the same location."""),
    annotations=_READONLY,
)
async def evaluate_density(
    ctx: Context,
    kde_dataset: WorkspaceObject = Field(description="BuildKDE output dataset."),
    latitudes: str = Field(description="Comma-separated latitudes."),
    longitudes: str = Field(description="Comma-separated longitudes."),
    timestamps: str = Field(
        default="",
        description="Comma-separated ISO timestamps (for temporal KDEs).",
    ),
) -> list:
    """Evaluate density at query points."""
    worker_ctx, storage = get_ctx(ctx)
    with logger.contextualize(**worker_ctx.log_context()):
        try:
            kde = await load_artifact(
                companion_artifact_uri(
                    storage, kde_dataset.id, worker_ctx.workspace_id, ".kde.npz"
                ),
                worker_ctx.workspace_id,
            )
        except Exception as e:
            _raise_tool_error(f"Failed to load KDE: {e}", ErrorCode.QUERY_ERROR)

        has_time_kernel = any(
            name == "time" for name in kde.kernels if name != kde._spatial_key
        )
        points = parse_query_points(
            latitudes, longitudes, timestamps, has_time_kernel=has_time_kernel
        )

        # Default values for non-temporal, non-spatial dimensions (speed, bearing)
        defaults: dict = {}
        for name in kde.kernels:
            if name == kde._spatial_key or name == "time":
                continue
            if name in kde.data:
                defaults[name] = float(np.median(kde.data[name]))

        results = []
        for lat, lon, t in points:
            q: dict = {**defaults, "space": (lat, lon)}
            if t is not None:
                q["time"] = t
            d = kde.evaluate(q)
            results.append({"lat": lat, "lon": lon, "density": d})

        return text_result({"points": results})


def _require_entity_col(
    df: pd.DataFrame, entity_id_col: str | None, *, needed_for: str
) -> str:
    """Resolve the entity column for a code path that groups by entity.

    This column decides which observations belong to the same moving thing, so
    choosing it wrongly does not fail — it returns a confident wrong answer.
    Counting "distinct entities per cell" grouped by, say, a port name or a
    cargo type produces plausible numbers that mean nothing. That is why this
    raises instead of guessing from candidate names or picking the first string
    column: no name pattern reliably identifies which column carries entity
    identity, and a silent wrong grouping is the worst available outcome.

    Only some dimensions/kernels group by entity, so the parameter is optional
    at the signature level and required here, at the point of use.

    Args:
        df: Frame whose columns to resolve against.
        entity_id_col: Caller-supplied column name, or None.
        needed_for: The dimension or kernel requiring it, named in the error.

    Returns:
        The resolved (actual) column name.

    Raises:
        ToolError: If the caller did not supply the column.
    """
    if not entity_id_col:
        _raise_tool_error(
            f"{needed_for} groups observations by entity, but entity_id_col was "
            f"not provided. Inspect the dataset schema and pass entity_id_col "
            f"with the column that identifies each distinct entity (e.g. mmsi, "
            f"craft_id, vessel_id, device_id). Available columns: "
            f"[{', '.join(map(str, df.columns))}].",
            ErrorCode.INVOCATION_ERROR,
        )
    return resolve_col(df, entity_id_col)
