"""Union tool."""

from __future__ import annotations

from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.geospatial.common.dimensions import without_tabular
from fangorn.roots.geospatial.geoprocessing.app import app, tool_scope


@app.tool(
    name="Union",
    description="""Merge geometries into a single geometry or dissolve by attribute.

Use this tool to combine multiple geometries.
Common uses:
- Merge adjacent polygons into one
- Dissolve boundaries by a grouping attribute
- Create a single outline from multiple features

If group_by is specified, geometries are merged within each group.""",
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=True,
    ),
)
async def union_tool(
    ctx: Context,
    dataset: WorkspaceObject = Field(description="Input dataset"),
    output_title: str = Field(description="Title for the output dataset"),
    group_by: str | None = Field(
        default=None,
        description="Optional column name to group by before merging",
    ),
) -> list:
    """Merge geometries, optionally grouped by attribute."""
    async with tool_scope(ctx) as tc:
        crs = tc.require_crs(dataset)

        description = "Union of geometries"
        if group_by:
            description += f" grouped by {group_by}"

        logger.info(f"Union on {dataset.location}, group_by={group_by}")

        input_gdf = await tc.storage.read_dataset(
            dataset.location, workspace_id=tc.workspace_id
        )

        result_gdf = await tc.compute.union(input_gdf, group_by)

        return await tc.storage.persist_and_respond(
            ctx=ctx,
            gdf=result_gdf,
            workspace_id=tc.workspace_id,
            tool_call_id=tc.tool_call_id,
            title=output_title,
            description=description,
            summary=f"Merged into {len(result_gdf)} geometries, saved as '{output_title}'",
            crs=crs,
            # Grouped dissolve keeps attribute columns via aggfunc="first":
            # a merged group would claim an arbitrary source row's identity,
            # so strip the tabular axis when grouping. Ungrouped union keeps
            # only the geometry column, so no identity can survive anyway —
            # the base passes through and the axis drops naturally.
            base_dimensions=(
                without_tabular(dataset.dimensions) if group_by else dataset.dimensions
            ),
        )
