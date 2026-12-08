"""OptimizeWaypoints tool."""

from __future__ import annotations

from textwrap import dedent

import geopandas as gpd
from mcp.server.fastmcp import Context
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field
from shapely.geometry import LineString, Point

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.geospatial.location.app import app, tool_scope
from fangorn.roots.geospatial.location.tools._errors import (
    require_location,
    translate_location_error,
)


@app.tool(
    name="OptimizeWaypoints",
    description=dedent("""
        Optimize the ordering of waypoints for the most efficient route.

        Use this tool to find the best order to visit multiple stops.
        Common uses:
        - Optimize a delivery route with multiple stops
        - Find the most efficient order to visit locations
        - Minimize total travel distance or time

        Returns optimized route geometry and waypoints as a spatial dataset
        (parquet) for map display and downstream geospatial operations.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=False,
        idempotentHint=True,
    ),
)
async def optimize_waypoints_tool(
    ctx: Context,
    origin_longitude: float = Field(description="Start point longitude"),
    origin_latitude: float = Field(description="Start point latitude"),
    destination_longitude: float = Field(description="End point longitude"),
    destination_latitude: float = Field(description="End point latitude"),
    waypoints: list[list[float]] = Field(
        description="Waypoints to optimize as [[lon, lat], ...]"
    ),
    output_title: str = Field(description="Title for the output dataset"),
    travel_mode: str = Field(
        default="Car",
        description="Travel mode: Car, Truck, Walking, or Scooter",
    ),
) -> list:
    """Optimize waypoint ordering for a route."""
    async with tool_scope(ctx) as tc:
        location = require_location(tc)
        with logger.contextualize(**tc.log_context()):
            logger.info(
                f"OptimizeWaypoints: {len(waypoints)} waypoints, mode={travel_mode}"
            )

            if len(waypoints) < 2:
                return WorkspaceObject.error_response(
                    "At least 2 waypoints are required for optimization."
                )

            try:
                response = await location.optimize_waypoints(
                    origin=[origin_longitude, origin_latitude],
                    destination=[destination_longitude, destination_latitude],
                    waypoints=waypoints,
                    travel_mode=travel_mode,
                )

                optimized = response.get("OptimizedWaypoints", [])
                connections = response.get("Connections", [])

                total_distance = sum(c.get("Distance", 0) for c in connections) * 1000
                total_duration = sum(c.get("Duration", 0) for c in connections)

                # Build multi-row GeoDataFrame with route line and waypoints
                rows = []
                geometries = []

                route_coords = [[origin_longitude, origin_latitude]]
                for wp in optimized:
                    pos = wp.get("Position", [0.0, 0.0])
                    route_coords.append(pos)
                route_coords.append([destination_longitude, destination_latitude])

                rows.append({
                    "feature_type": "route",
                    "distance_meters": total_distance,
                    "duration_seconds": total_duration,
                    "travel_mode": travel_mode,
                    "stop_order": None,
                    "original_index": None,
                })
                geometries.append(LineString(route_coords))

                for i, wp in enumerate(optimized):
                    pos = wp.get("Position", [0.0, 0.0])
                    original_idx = wp.get("OriginalPosition", wp.get("Id", i))
                    rows.append({
                        "feature_type": "waypoint",
                        "distance_meters": None,
                        "duration_seconds": None,
                        "travel_mode": travel_mode,
                        "stop_order": i + 1,
                        "original_index": original_idx,
                    })
                    geometries.append(Point(pos))

                gdf = gpd.GeoDataFrame(rows, geometry=geometries, crs="EPSG:4326")

                km = total_distance / 1000
                # No identity declared: this frame mixes two row kinds — one
                # "route" row plus one "waypoint" row per stop — so stop_order
                # and original_index are both null on the route row. Nor is
                # original_index source-guaranteed: it falls back through
                # OriginalPosition, Id, then the loop counter.
                return await tc.storage.persist_and_respond(
                    ctx=ctx,
                    gdf=gdf,
                    workspace_id=tc.workspace_id,
                    tool_call_id=tc.tool_call_id,
                    title=output_title,
                    description=(
                        f"Optimized route with {len(optimized)} stops ({travel_mode})"
                    ),
                    summary=(
                        f"Optimized route: {km:.1f} km with {len(optimized)} stops, "
                        f"saved as '{output_title}'"
                    ),
                )

            except Exception as e:
                translate_location_error(tc, e, "OptimizeWaypoints")
