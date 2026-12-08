"""ReverseGeocode tool."""

from __future__ import annotations

from textwrap import dedent

import geopandas as gpd
from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field
from shapely.geometry import Point

from fangorn.heartwood.logging import logger
from fangorn.roots.geospatial.location.app import app, tool_scope
from fangorn.roots.geospatial.location.models import (
    GeocodeResult,
    place_identity_column,
)
from fangorn.roots.geospatial.location.tools._errors import (
    require_location,
    translate_location_error,
)


@app.tool(
    name="ReverseGeocode",
    description=dedent("""
        Convert geographic coordinates to a street address.

        Use this tool to find the address at a given location.
        Common uses:
        - Identify what is at a set of coordinates
        - Get the street address for a point on a map
        - Verify a location by its address

        Returns the nearest address and location details as a spatial dataset
        (parquet) for map display and downstream geospatial operations.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=True,
    ),
)
async def reverse_geocode_tool(
    ctx: Context,
    longitude: float = Field(description="Longitude (X coordinate)"),
    latitude: float = Field(description="Latitude (Y coordinate)"),
    output_title: str = Field(description="Title for the output dataset"),
    max_results: int = Field(
        default=5,
        description="Maximum number of results (1-20)",
        ge=1,
        le=20,
    ),
) -> list:
    """Reverse geocode coordinates to an address."""
    async with tool_scope(ctx) as tc:
        location = require_location(tc)
        with logger.contextualize(**tc.log_context()):
            logger.info(f"ReverseGeocode: [{longitude}, {latitude}]")

            try:
                response = await location.reverse_geocode(
                    position=[longitude, latitude],
                    max_results=max_results,
                )

                results = [
                    GeocodeResult.from_api_item(item)
                    for item in response.get("ResultItems", [])
                ]

                qe = Point(longitude, latitude).wkt

                if not results:
                    return tc.storage.empty_result(
                        workspace_id=tc.workspace_id,
                        tool_call_id=tc.tool_call_id,
                        title=output_title,
                        description=f"Reverse geocode at [{longitude}, {latitude}]",
                        summary=f"No address found at [{longitude}, {latitude}].",
                        query_extent=qe,
                    )

                gdf = gpd.GeoDataFrame(
                    [
                        {
                            "address": r.address.label,
                            "relevance": r.relevance,
                            "place_id": r.place_id,
                            "longitude": r.longitude,
                            "latitude": r.latitude,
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
                    description=f"Reverse geocode at [{longitude}, {latitude}]",
                    summary=(
                        f"Found {len(gdf)} results at [{longitude}, {latitude}], "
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
                translate_location_error(tc, e, "ReverseGeocode")
