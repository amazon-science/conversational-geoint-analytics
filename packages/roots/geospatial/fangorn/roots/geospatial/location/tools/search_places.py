"""SearchPlaces tool."""

from __future__ import annotations

from textwrap import dedent

import geopandas as gpd
from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field
from shapely.geometry import Point

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.core import bbox_to_wkt
from fangorn.roots.geospatial.location.app import app, tool_scope
from fangorn.roots.geospatial.location.models import PlaceResult, place_identity_column
from fangorn.roots.geospatial.location.tools._errors import (
    require_location,
    translate_location_error,
)


@app.tool(
    name="SearchPlaces",
    description=dedent("""
        Search for places by text query, returning spatial features.

        Use this tool to find places matching a text description.
        Common uses:
        - Find all hospitals in an area
        - Search for restaurants near a location
        - Locate government buildings in a city

        Returns results as a spatial dataset (parquet) for map display and
        downstream geospatial operations.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=True,
    ),
)
async def search_places_tool(
    ctx: Context,
    query_text: str = Field(
        description="Text to search for (e.g., 'hospitals in Arlington, VA')"
    ),
    output_title: str = Field(description="Title for the output dataset"),
    bias_position: list[float] | None = Field(
        default=None,
        description=(
            "[longitude, latitude] to bias results toward. "
            "Either bias_position or filter_bounding_box is REQUIRED."
        ),
    ),
    filter_bounding_box: list[float] | None = Field(
        default=None,
        description=(
            "Bounding box [minLon, minLat, maxLon, maxLat] to restrict results. "
            "Either bias_position or filter_bounding_box is REQUIRED."
        ),
    ),
    max_results: int = Field(
        default=50,
        description="Maximum number of results (1-100)",
        ge=1,
        le=100,
    ),
) -> list:
    """Search for places by text query."""
    if not bias_position and not filter_bounding_box:
        return WorkspaceObject.error_response(
            "SearchPlaces requires either bias_position ([longitude, latitude]) "
            "or filter_bounding_box ([minLon, minLat, maxLon, maxLat])."
        )

    async with tool_scope(ctx) as tc:
        location = require_location(tc)
        with logger.contextualize(**tc.log_context()):
            logger.info(f"SearchPlaces: {query_text}")

            try:
                response = await location.search_text(
                    query_text=query_text,
                    bias_position=bias_position,
                    filter_bounding_box=filter_bounding_box,
                    max_results=max_results,
                )

                results = [
                    PlaceResult.from_api_item(item)
                    for item in response.get("ResultItems", [])
                ]

                if filter_bounding_box:
                    qe = bbox_to_wkt(filter_bounding_box)
                elif bias_position:
                    qe = Point(bias_position[0], bias_position[1]).wkt
                else:
                    qe = None

                if not results:
                    return tc.storage.empty_result(
                        workspace_id=tc.workspace_id,
                        tool_call_id=tc.tool_call_id,
                        title=output_title,
                        description=f"Place search: {query_text}",
                        summary=f"No places found for '{query_text}'.",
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
                    description=f"Place search: {query_text}",
                    summary=(
                        f"Found {len(gdf)} places for '{query_text}', "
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
                translate_location_error(tc, e, "SearchPlaces")
