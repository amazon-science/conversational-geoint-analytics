"""SearchNearby tool."""

from __future__ import annotations

from textwrap import dedent

import geopandas as gpd
from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field
from shapely.geometry import Point

from fangorn.heartwood.logging import logger
from fangorn.roots.core import point_radius_to_wkt
from fangorn.roots.geospatial.location.app import app, tool_scope
from fangorn.roots.geospatial.location.models import PlaceResult, place_identity_column
from fangorn.roots.geospatial.location.tools._errors import (
    require_location,
    translate_location_error,
)


@app.tool(
    name="SearchNearby",
    description=dedent("""
        Search for places near a geographic location, returning spatial features.

        Use this tool for proximity-based place discovery.
        Common uses:
        - Find gas stations within 5km of a point
        - Discover amenities near coordinates
        - Identify nearby infrastructure

        Returns results as a spatial dataset (parquet) for map display and
        downstream geospatial operations.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=True,
    ),
)
async def search_nearby_tool(
    ctx: Context,
    longitude: float = Field(description="Center point longitude (X)"),
    latitude: float = Field(description="Center point latitude (Y)"),
    radius_meters: int = Field(
        description="Search radius in meters",
        ge=1,
        le=50000,
    ),
    output_title: str = Field(description="Title for the output dataset"),
    max_results: int = Field(
        default=50,
        description="Maximum number of results (1-100)",
        ge=1,
        le=100,
    ),
) -> list:
    """Search for places near a location."""
    async with tool_scope(ctx) as tc:
        location = require_location(tc)
        with logger.contextualize(**tc.log_context()):
            logger.info(
                f"SearchNearby: [{longitude}, {latitude}], radius={radius_meters}m"
            )

            try:
                response = await location.search_nearby(
                    position=[longitude, latitude],
                    radius_meters=radius_meters,
                    max_results=max_results,
                )

                results = [
                    PlaceResult.from_api_item(item)
                    for item in response.get("ResultItems", [])
                ]

                qe = point_radius_to_wkt(longitude, latitude, radius_meters)

                if not results:
                    return tc.storage.empty_result(
                        workspace_id=tc.workspace_id,
                        tool_call_id=tc.tool_call_id,
                        title=output_title,
                        description=(
                            f"Nearby search within {radius_meters}m of "
                            f"[{longitude}, {latitude}]"
                        ),
                        summary=(
                            f"No places found within {radius_meters}m of "
                            f"[{longitude}, {latitude}]."
                        ),
                        query_extent=qe,
                    )

                gdf = gpd.GeoDataFrame(
                    [
                        {
                            "title": r.title,
                            "address": r.address.label,
                            "categories": ", ".join(r.categories),
                            "place_id": r.place_id,
                            "longitude": r.longitude,
                            "latitude": r.latitude,
                            "distance_meters": r.distance_meters,
                        }
                        for r in results
                    ],
                    geometry=[Point(r.longitude, r.latitude) for r in results],
                    crs="EPSG:4326",
                )

                return await tc.storage.persist_and_respond(
                    ctx=ctx,
                    gdf=gdf,
                    workspace_id=tc.workspace_id,
                    tool_call_id=tc.tool_call_id,
                    title=output_title,
                    description=(
                        f"Nearby search within {radius_meters}m of "
                        f"[{longitude}, {latitude}]"
                    ),
                    summary=(
                        f"Found {len(gdf)} places within {radius_meters}m, "
                        f"saved as '{output_title}'"
                    ),
                    query_extent=qe,
                    row_cap=max_results,
                    # place_id is Amazon Location's own PlaceId; the guard
                    # withholds the declaration unless every emitted row
                    # carries a distinct, non-empty one.
                    identity_column=place_identity_column(results),
                )

            except Exception as e:
                translate_location_error(tc, e, "SearchNearby")
