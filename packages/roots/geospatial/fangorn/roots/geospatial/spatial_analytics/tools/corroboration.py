"""Space-time corroboration tool: H3 binning + temporal thresholding."""

from __future__ import annotations

from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode, ScopedStorageUnavailableError
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.geospatial.spatial_analytics.app import app
from fangorn.roots.geospatial.spatial_analytics.services.correlation import (
    CorrelationService,
    correlation_input_error,
)
from fangorn.roots.geospatial.spatial_analytics.tools._helpers import (
    _raise_tool_error,
    get_ctx,
)


@app.tool(
    name="SpaceTimeCorroboration",
    description="""\
Find spatial-temporal overlaps across multiple datasets using H3 hexagonal binning.

Use this tool to identify areas where data from different sources co-occur within
specified distance and time thresholds.

Common uses:
- Find locations where multiple sensor types detected activity
- Identify spatial-temporal clusters across different data sources
- Correlate events from different collection systems

The tool:
1. Bins geometries into H3 hexagonal cells based on the distance threshold
2. Finds pairs of records from different datasets in the same cell within the time threshold
3. Returns H3 cells where at least min_sources datasets have overlapping data

Output includes:
- H3 hexagon geometries
- Counts per source dataset
- First/last seen timestamps
- Total record count and unique source count

Important:
- Requires at least 2 datasets
- Every dataset must carry a geometry column; latitude/longitude columns alone
  are not enough (build a geometry with RunSQLQuery first)
- All datasets must have the same CRS
- min_sources cannot exceed the number of datasets""",
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=True,
    ),
)
async def space_time_corroboration_tool(
    ctx: Context,
    datasets: list[WorkspaceObject] = Field(
        description="Datasets to correlate. Each must have location (S3 URI), crs, table_name, and title."
    ),
    within_meters: int = Field(
        default=1000,
        description="Spatial correlation threshold in meters. Determines H3 resolution.",
    ),
    within_seconds: int = Field(
        default=3600,
        description="Temporal correlation threshold in seconds.",
    ),
    min_sources: int = Field(
        default=2,
        ge=2,
        description="Minimum number of different datasets that must have data in an H3 cell.",
    ),
    output_title: str = Field(
        description="Title for the output correlation dataset",
    ),
) -> list:
    """Find areas where multiple datasets have spatial-temporal overlap."""
    worker_ctx, storage = get_ctx(ctx)
    correlation_service: CorrelationService = app.state.correlation_service

    with logger.contextualize(**worker_ctx.log_context()):
        logger.info(
            f"SpaceTimeCorroboration: {len(datasets)} datasets, "
            f"within_meters={within_meters}, within_seconds={within_seconds}, "
            f"min_sources={min_sources}"
        )

        if len(datasets) < 2:
            _raise_tool_error(
                "At least 2 datasets are required for correlation.",
                ErrorCode.QUERY_ERROR,
            )

        # The schema's ``ge=2`` rejects this at the MCP boundary; the guard
        # covers direct calls, which would otherwise reach the service's
        # ValueError and surface as an INVOCATION_ERROR.
        if min_sources < 2:
            _raise_tool_error(
                f"min_sources ({min_sources}) must be at least 2.",
                ErrorCode.QUERY_ERROR,
            )

        if min_sources > len(datasets):
            _raise_tool_error(
                f"min_sources ({min_sources}) cannot exceed the number of "
                f"datasets ({len(datasets)}).",
                ErrorCode.QUERY_ERROR,
            )

        for dataset in datasets:
            problem = correlation_input_error(dataset)
            if problem:
                _raise_tool_error(problem, ErrorCode.QUERY_ERROR)

        crs = datasets[0].dimensions.spatial.crs
        for dataset in datasets:
            ds_crs = dataset.dimensions.spatial.crs
            if ds_crs != crs:
                _raise_tool_error(
                    f"All datasets must have the same CRS. "
                    f"Dataset '{dataset.title}' has CRS {ds_crs}, expected {crs}.",
                    ErrorCode.QUERY_ERROR,
                )

        description = (
            f"Space-time correlation between {[d.title for d in datasets]} "
            f"within {within_meters}m and {within_seconds}s"
        )

        try:
            result_gdf = await correlation_service.correlate(
                datasets=datasets,
                min_sources=min_sources,
                within_meters=within_meters,
                within_seconds=within_seconds,
                workspace_id=worker_ctx.workspace_id,
            )
        except ScopedStorageUnavailableError as e:
            _raise_tool_error(str(e), e.error_code)
        except Exception as e:
            if "McpError" in type(e).__name__:
                raise
            _raise_tool_error(
                f"Correlation operation failed: {e}",
                ErrorCode.INVOCATION_ERROR,
            )

        if result_gdf is None or result_gdf.empty:
            return storage.empty_result(
                workspace_id=worker_ctx.workspace_id,
                tool_call_id=worker_ctx.tool_call_id,
                title=output_title,
                description=description,
                summary=(
                    f"No correlations found between {[d.title for d in datasets]} "
                    f"within {within_meters}m and {within_seconds} seconds."
                ),
            )

        unique_sources = (
            result_gdf["unique_sources"].max()
            if "unique_sources" in result_gdf.columns
            else min_sources
        )
        summary = (
            f"Found {len(result_gdf)} H3 cells with correlations from up to "
            f"{unique_sources} sources, saved as '{output_title}'"
        )

        return await storage.persist_and_respond(
            ctx=ctx,
            gdf=result_gdf,
            workspace_id=worker_ctx.workspace_id,
            tool_call_id=worker_ctx.tool_call_id,
            title=output_title,
            description=description,
            summary=summary,
            crs=crs,
            # CorrelationService mints ``id`` from its own group keys (H3
            # cell + window/first-seen timestamp), so it is unique per output
            # row by construction. No base_dimensions: this aggregates
            # multiple datasets, so there is no single parent to carry.
            identity_column="id",
        )
