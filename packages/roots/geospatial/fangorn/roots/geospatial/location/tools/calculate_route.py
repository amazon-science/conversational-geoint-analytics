"""CalculateRoute tool."""

from __future__ import annotations

from textwrap import dedent

import geopandas as gpd
from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field
from shapely.geometry import LineString, Point

from fangorn.heartwood.logging import logger
from fangorn.roots.geospatial.location.app import app, tool_scope
from fangorn.roots.geospatial.location.models import RouteResult
from fangorn.roots.geospatial.location.tools._errors import (
    require_location,
    translate_location_error,
)


@app.tool(
    name="CalculateRoute",
    description=dedent("""
        Calculate a route between two points with distance and duration.

        Use this tool to get driving directions and travel estimates.
        Common uses:
        - Get distance and travel time between locations
        - Calculate routes with intermediate waypoints
        - Compare different travel modes (Car, Truck, Walking, Scooter)

        Returns route geometry and waypoints as a spatial dataset (parquet)
        for map display and downstream geospatial operations.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=True,
    ),
)
async def calculate_route_tool(
    ctx: Context,
    origin_longitude: float = Field(description="Start point longitude"),
    origin_latitude: float = Field(description="Start point latitude"),
    destination_longitude: float = Field(description="End point longitude"),
    destination_latitude: float = Field(description="End point latitude"),
    output_title: str = Field(description="Title for the output dataset"),
    travel_mode: str = Field(
        default="Car",
        description="Travel mode: Car, Truck, Walking, or Scooter",
    ),
    waypoints: list[list[float]] | None = Field(
        default=None,
        description="Optional intermediate waypoints as [[lon, lat], ...]",
    ),
) -> list:
    """Calculate a route between two points."""
    async with tool_scope(ctx) as tc:
        location = require_location(tc)
        with logger.contextualize(**tc.log_context()):
            logger.info(
                f"CalculateRoute: [{origin_longitude}, {origin_latitude}] -> "
                f"[{destination_longitude}, {destination_latitude}], "
                f"mode={travel_mode}"
            )

            try:
                response = await location.calculate_route(
                    origin=[origin_longitude, origin_latitude],
                    destination=[destination_longitude, destination_latitude],
                    travel_mode=travel_mode,
                    waypoints=waypoints,
                )

                route = RouteResult.from_api_response(response)

                if route.distance_meters == 0 and route.duration_seconds == 0:
                    return tc.storage.empty_result(
                        workspace_id=tc.workspace_id,
                        tool_call_id=tc.tool_call_id,
                        title=output_title,
                        description=(
                            f"Route from [{origin_longitude}, {origin_latitude}] to "
                            f"[{destination_longitude}, {destination_latitude}] "
                            f"({travel_mode})"
                        ),
                        summary=(
                            f"No route found from "
                            f"[{origin_longitude}, {origin_latitude}] to "
                            f"[{destination_longitude}, {destination_latitude}]."
                        ),
                    )

                # Build multi-row GeoDataFrame with route line and waypoints
                rows = []
                geometries = []

                route_coords = []
                for leg in route.legs:
                    if not route_coords:
                        route_coords.append(leg.start_position)
                    route_coords.append(leg.end_position)

                if not route_coords:
                    # Fallback if no legs: direct line origin->destination
                    route_coords = [
                        [origin_longitude, origin_latitude],
                        [destination_longitude, destination_latitude],
                    ]

                rows.append({
                    "feature_type": "route",
                    "distance_meters": route.distance_meters,
                    "duration_seconds": route.duration_seconds,
                    "travel_mode": travel_mode,
                    "leg_index": None,
                })
                geometries.append(LineString(route_coords))

                for i, leg in enumerate(route.legs):
                    rows.append({
                        "feature_type": "waypoint",
                        "distance_meters": leg.distance_meters,
                        "duration_seconds": leg.duration_seconds,
                        "travel_mode": travel_mode,
                        "leg_index": i,
                    })
                    geometries.append(Point(leg.end_position))

                gdf = gpd.GeoDataFrame(rows, geometry=geometries, crs="EPSG:4326")

                km = route.distance_meters / 1000
                # No identity declared: this frame mixes two row kinds — one
                # "route" row plus one "waypoint" row per leg — and leg_index
                # is null on the route row, so it is not a per-row key. The
                # Routes API returns no id for a leg either. Absence is the
                # honest state.
                return await tc.storage.persist_and_respond(
                    ctx=ctx,
                    gdf=gdf,
                    workspace_id=tc.workspace_id,
                    tool_call_id=tc.tool_call_id,
                    title=output_title,
                    description=(
                        f"Route from [{origin_longitude}, {origin_latitude}] to "
                        f"[{destination_longitude}, {destination_latitude}] "
                        f"({travel_mode})"
                    ),
                    summary=(
                        f"Route: {km:.1f} km with {len(route.legs)} legs, "
                        f"saved as '{output_title}'"
                    ),
                )

            except Exception as e:
                translate_location_error(tc, e, "CalculateRoute")
