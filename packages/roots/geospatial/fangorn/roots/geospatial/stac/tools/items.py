"""ListItems and GetItem tools."""

from __future__ import annotations

from textwrap import dedent

from mcp.server.fastmcp import Context
from mcp.types import TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.roots.geospatial.stac.app import app, tool_scope
from fangorn.roots.geospatial.stac.models.stac import StacItemSummary
from fangorn.roots.geospatial.stac.services.formatting import (
    format_item_detail,
    format_items,
)


@app.tool(
    name="ListItems",
    description=dedent("""
        List items (scenes/features) within a specific collection.

        Items represent individual acquisitions — a single satellite scene,
        one aerial photo, etc. Each item has a geometry, datetime, and links
        to downloadable assets (GeoTIFFs, COGs, thumbnails).

        Optionally filter by bounding box and/or datetime range.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=True,
        idempotentHint=True,
    ),
)
async def list_items(
    ctx: Context,
    collection_id: str = Field(description="Collection ID to list items from"),
    limit: int = Field(
        default=20,
        description="Maximum number of items to return",
        ge=1,
        le=100,
    ),
    bbox: list[float] | None = Field(
        default=None,
        description="Bounding box filter [minLon, minLat, maxLon, maxLat]",
    ),
    datetime_range: str | None = Field(
        default=None,
        description="ISO 8601 datetime range filter (e.g. '2024-01-01/2024-01-31')",
    ),
) -> list[TextContent]:
    """List items in a collection."""
    async with tool_scope(ctx) as tc:
        features = await tc.stac.list_items(
            collection_id=collection_id,
            limit=limit,
            bbox=bbox,
            datetime_range=datetime_range,
        )
        items = [StacItemSummary.from_feature(f) for f in features]
        text = format_items(items, collection_id)
        return tc.text_response(text)


@app.tool(
    name="GetItem",
    description=dedent("""
        Get full metadata for a specific STAC item.

        Returns the item's properties (datetime, platform, cloud cover, etc.),
        geometry, bounding box, and all available assets with their media types
        and roles. Use this to inspect a specific scene before deciding to
        download or analyze it.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=True,
        idempotentHint=True,
    ),
)
async def get_item(
    ctx: Context,
    collection_id: str = Field(description="Collection ID the item belongs to"),
    item_id: str = Field(description="Item ID to retrieve"),
) -> list[TextContent]:
    """Get detailed item metadata."""
    async with tool_scope(ctx) as tc:
        feature = await tc.stac.get_item(collection_id, item_id)
        text = format_item_detail(feature)
        return tc.text_response(text)
