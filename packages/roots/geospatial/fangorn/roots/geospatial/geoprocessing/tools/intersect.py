"""Intersect tool."""

from __future__ import annotations

from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.geospatial.common.dimensions import without_tabular
from fangorn.roots.geospatial.geoprocessing.app import app, tool_scope


@app.tool(
    name="Intersect",
    description="""Find features that spatially intersect between two datasets.

Use this tool to identify overlapping features.
Common uses:
- Find points within polygons
- Identify overlapping areas between datasets
- Spatial filtering based on another dataset

The output contains features from the first dataset that intersect
with features in the second dataset, with attributes from both.""",
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=True,
    ),
)
async def intersect_tool(
    ctx: Context,
    dataset_a: WorkspaceObject = Field(description="First dataset (features to keep)"),
    dataset_b: WorkspaceObject = Field(
        description="Second dataset (filter geometries)"
    ),
    output_title: str = Field(description="Title for the output dataset"),
) -> list:
    """Find intersecting features between two datasets."""
    async with tool_scope(ctx) as tc:
        crs = tc.require_crs(dataset_a)
        description = "Intersecting features from spatial join"

        logger.info(f"Intersect: {dataset_a.location} with {dataset_b.location}")

        gdf_a = await tc.storage.read_dataset(
            dataset_a.location, workspace_id=tc.workspace_id
        )
        gdf_b = await tc.storage.read_dataset(
            dataset_b.location, workspace_id=tc.workspace_id
        )

        result_gdf = await tc.compute.intersect(gdf_a, gdf_b)

        if result_gdf.empty:
            return tc.storage.empty_result(
                workspace_id=tc.workspace_id,
                tool_call_id=tc.tool_call_id,
                title=output_title,
                description=description,
                summary="No intersecting features found between the datasets.",
            )

        return await tc.storage.persist_and_respond(
            ctx=ctx,
            gdf=result_gdf,
            workspace_id=tc.workspace_id,
            tool_call_id=tc.tool_call_id,
            title=output_title,
            description=description,
            summary=f"Found {len(result_gdf)} intersecting features, saved as '{output_title}'",
            crs=crs,
            # Inner sjoin fans out: one row of A matching N rows of B yields
            # N output rows sharing A's identity value — the identity column
            # survives in the schema but is no longer unique, so the tabular
            # axis must not propagate.
            base_dimensions=without_tabular(dataset_a.dimensions),
        )
