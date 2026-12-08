"""Distance tool."""

from __future__ import annotations

from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.geospatial.common.dimensions import without_tabular
from fangorn.roots.geospatial.geoprocessing.app import app, tool_scope


@app.tool(
    name="Distance",
    description="""Calculate distances between features in two datasets.

Use this tool to find nearest features and measure distances.
Common uses:
- Find nearest facility to each point
- Calculate distance to reference locations
- Proximity analysis between datasets

The output includes features from the first dataset with the nearest
feature from the second dataset and the distance in meters.""",
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=True,
    ),
)
async def distance_tool(
    ctx: Context,
    dataset_a: WorkspaceObject = Field(description="Source dataset"),
    dataset_b: WorkspaceObject = Field(
        description="Target dataset (to measure distance to)"
    ),
    output_title: str = Field(description="Title for the output dataset"),
    max_distance_meters: float | None = Field(
        default=None,
        description="Optional maximum distance filter in meters",
    ),
) -> list:
    """Calculate distances between features in two datasets."""
    async with tool_scope(ctx) as tc:
        crs = tc.require_crs(dataset_a)

        description = "Distance calculation to nearest features"
        if max_distance_meters:
            description += f" (max {max_distance_meters}m)"

        logger.info(
            f"Distance: {dataset_a.location} to {dataset_b.location}, "
            f"max={max_distance_meters}"
        )

        gdf_a = await tc.storage.read_dataset(
            dataset_a.location, workspace_id=tc.workspace_id
        )
        gdf_b = await tc.storage.read_dataset(
            dataset_b.location, workspace_id=tc.workspace_id
        )

        result_gdf = await tc.compute.distance(gdf_a, gdf_b, max_distance_meters)

        if result_gdf.empty:
            return tc.storage.empty_result(
                workspace_id=tc.workspace_id,
                tool_call_id=tc.tool_call_id,
                title=output_title,
                description=description,
                summary="No features found within the specified distance.",
            )

        return await tc.storage.persist_and_respond(
            ctx=ctx,
            gdf=result_gdf,
            workspace_id=tc.workspace_id,
            tool_call_id=tc.tool_call_id,
            title=output_title,
            description=description,
            summary=(
                f"Calculated distances for {len(result_gdf)} features, "
                f"saved as '{output_title}'"
            ),
            crs=crs,
            # sjoin_nearest is pairwise: a row of A can match multiple
            # equidistant rows of B, so A's identity is not per-row unique
            # in the output — strip the tabular axis.
            base_dimensions=without_tabular(dataset_a.dimensions),
        )
