"""Buffer tool."""

from __future__ import annotations

import geopandas as gpd
from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import BaseModel, Field
from shapely.geometry import Point

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.core.geometry import WGS84
from fangorn.roots.geospatial.geoprocessing.app import app, tool_scope


class BufferPoint(BaseModel):
    """A lon/lat point to buffer, when there is no dataset to buffer."""

    lon: float = Field(description="Longitude in EPSG:4326")
    lat: float = Field(description="Latitude in EPSG:4326")


@app.tool(
    name="Buffer",
    description="""Create a buffer around geometries in a dataset, or around a \
single lon/lat point (`point`) when there is no dataset to buffer yet.

Use this tool to expand geometries by a specified distance in meters.
Common uses:
- Create search areas around points of interest
- Expand polygons for proximity analysis
- Generate buffer zones for spatial queries
- Buffer a bare lon/lat point when no dataset exists yet (pass `point`)

The output is a new dataset with buffered geometries.""",
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=True,
    ),
)
async def buffer_tool(
    ctx: Context,
    distance_meters: float = Field(description="Buffer distance in meters"),
    output_title: str = Field(description="Title for the output dataset"),
    dataset: WorkspaceObject | None = Field(
        default=None, description="Input dataset. Omit when passing `point`."
    ),
    point: BufferPoint | None = Field(
        default=None,
        description=(
            "A lon/lat point to buffer instead of a dataset — for 'buffer around "
            "these coordinates', where there is no dataset to buffer yet."
        ),
    ),
) -> list:
    """Buffer geometries by a distance in meters."""
    async with tool_scope(ctx) as tc:
        # Called directly from Python (tests, local bridge), an omitted Field
        # argument arrives as a FieldInfo, not None; normalize before branching.
        dataset = dataset if isinstance(dataset, WorkspaceObject) else None
        point = point if isinstance(point, BufferPoint) else None

        if dataset is None and point is None:
            tc.raise_error(
                "Buffer needs either `dataset` or `point`.",
                ErrorCode.INVOCATION_ERROR,
            )

        # Both is ambiguous and the point silently wins below, so the caller
        # would get a buffer around a point while believing they buffered their
        # dataset. Checked here rather than only in the SDK verb because
        # tools.call and any other MCP client reach this boundary directly.
        if dataset is not None and point is not None:
            tc.raise_error(
                "Buffer got both `dataset` and `point`; pass one.",
                ErrorCode.INVOCATION_ERROR,
            )

        # ``ComputeService.buffer`` returns the input unchanged for a non-positive
        # distance, so accepting one here would persist a dataset titled as a
        # buffer that holds the unbuffered input, and report success.
        if distance_meters <= 0:
            tc.raise_error(
                f"Buffer needs a positive `distance_meters`; got {distance_meters}.",
                ErrorCode.INVOCATION_ERROR,
            )

        if point is not None:
            # A bare lon/lat point is WGS84 by definition (repo-wide GeoJSON
            # coordinate convention).
            crs = WGS84
            description = (
                f"Buffer of {distance_meters}m around ({point.lon}, {point.lat})"
            )
            logger.info(f"Buffer: {distance_meters}m around a point")
            input_gdf = gpd.GeoDataFrame(
                {"name": [output_title]},
                geometry=[Point(point.lon, point.lat)],
                crs=crs,
            )
            base_dimensions = None
        else:
            crs = tc.require_crs(dataset)
            description = f"Buffer of {distance_meters}m around input geometries"
            logger.info(f"Buffer: {distance_meters}m on {dataset.location}")
            input_gdf = await tc.storage.read_dataset(
                dataset.location, workspace_id=tc.workspace_id
            )
            base_dimensions = dataset.dimensions

        result_gdf = await tc.compute.buffer(input_gdf, distance_meters, crs)

        return await tc.storage.persist_and_respond(
            ctx=ctx,
            gdf=result_gdf,
            workspace_id=tc.workspace_id,
            tool_call_id=tc.tool_call_id,
            title=output_title,
            description=description,
            summary=f"Created buffer dataset '{output_title}' with {len(result_gdf)} features",
            crs=crs,
            base_dimensions=base_dimensions,
        )
