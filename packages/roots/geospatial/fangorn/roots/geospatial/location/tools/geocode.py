"""Geocode tool."""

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
    name="Geocode",
    description=dedent("""
        Convert an address or place name to geographic coordinates.

        Use this tool to find the latitude and longitude of a location.
        Common uses:
        - Convert a street address to coordinates
        - Find the location of a landmark or city
        - Get coordinates for a named place

        Returns coordinates and address details as a spatial dataset (parquet)
        for map display and downstream geospatial operations.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=True,
    ),
)
async def geocode_tool(
    ctx: Context,
    query_text: str = Field(
        description="Address or place name to geocode (e.g., '1600 Pennsylvania Ave, Washington DC')"
    ),
    output_title: str = Field(description="Title for the output dataset"),
    bias_position: list[float] | None = Field(
        default=None,
        description="Optional [longitude, latitude] to bias results toward",
    ),
    max_results: int = Field(
        default=5,
        description="Maximum number of results (1-20)",
        ge=1,
        le=20,
    ),
) -> list:
    """Geocode an address to coordinates."""
    async with tool_scope(ctx) as tc:
        location = require_location(tc)
        with logger.contextualize(**tc.log_context()):
            logger.info(f"Geocode: {query_text}")

            try:
                response = await location.geocode(
                    query_text=query_text,
                    bias_position=bias_position,
                    max_results=max_results,
                )

                results = [
                    GeocodeResult.from_api_item(item)
                    for item in response.get("ResultItems", [])
                ]

                qe = (
                    Point(bias_position[0], bias_position[1]).wkt
                    if bias_position
                    else None
                )

                if not results:
                    return tc.storage.empty_result(
                        workspace_id=tc.workspace_id,
                        tool_call_id=tc.tool_call_id,
                        title=output_title,
                        description=f"Geocode: {query_text}",
                        summary=f"No results found for '{query_text}'.",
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
                    description=f"Geocode: {query_text}",
                    summary=(
                        f"Found {len(gdf)} results for '{query_text}', "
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
                translate_location_error(tc, e, "Geocode")
