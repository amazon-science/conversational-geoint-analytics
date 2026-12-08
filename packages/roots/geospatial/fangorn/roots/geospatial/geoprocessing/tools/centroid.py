"""Centroid tool."""

from __future__ import annotations

from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.geospatial.geoprocessing.app import app, tool_scope


@app.tool(
    name="Centroid",
    description="""Calculate the centroid (center point) of geometries.

Use this tool to convert polygons or lines to their center points.
Common uses:
- Simplify polygon datasets to points for analysis
- Find center of areas for labeling
- Create point representations of complex geometries

The output is a new dataset with point geometries.""",
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=True,
    ),
)
async def centroid_tool(
    ctx: Context,
    dataset: WorkspaceObject = Field(description="Input dataset"),
    output_title: str = Field(description="Title for the output dataset"),
) -> list:
    """Calculate centroids of geometries."""
    async with tool_scope(ctx) as tc:
        crs = tc.require_crs(dataset)
        description = "Centroids of input geometries"

        logger.info(f"Centroid on {dataset.location}")

        input_gdf = await tc.storage.read_dataset(
            dataset.location, workspace_id=tc.workspace_id
        )

        result_gdf = await tc.compute.centroid(input_gdf)

        return await tc.storage.persist_and_respond(
            ctx=ctx,
            gdf=result_gdf,
            workspace_id=tc.workspace_id,
            tool_call_id=tc.tool_call_id,
            title=output_title,
            description=description,
            summary=f"Created centroid dataset '{output_title}' with {len(result_gdf)} points",
            crs=crs,
            base_dimensions=dataset.dimensions,
        )
