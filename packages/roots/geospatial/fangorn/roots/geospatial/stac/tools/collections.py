"""ListCollections and GetCollection tools."""

from __future__ import annotations

from textwrap import dedent

from mcp.server.fastmcp import Context
from mcp.types import TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.roots.geospatial.stac.app import app, tool_scope
from fangorn.roots.geospatial.stac.models.stac import StacCollectionSummary
from fangorn.roots.geospatial.stac.services.formatting import (
    format_collection_detail,
    format_collections,
)


@app.tool(
    name="ListCollections",
    description=dedent("""
        List available collections in the STAC catalog.

        Collections represent groups of related geospatial datasets. Use this
        to discover what data sources are available. Each collection has a
        corresponding query tool for fetching items.

        Returns collection IDs, titles, descriptions, spatial/temporal extents,
        and keywords.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=True,
        idempotentHint=True,
    ),
)
async def list_collections(
    ctx: Context,
    limit: int = Field(
        default=50,
        description="Maximum number of collections to return",
        ge=1,
        le=200,
    ),
) -> list[TextContent]:
    """List collections available in the catalog."""
    async with tool_scope(ctx) as tc:
        raw_collections = await tc.stac.list_collections(limit=limit)
        summaries = [StacCollectionSummary.from_stac(c) for c in raw_collections]
        text = format_collections(summaries)
        return tc.text_response(text)


@app.tool(
    name="GetCollection",
    description=dedent("""
        Get detailed metadata for a specific STAC collection.

        Returns the collection's full description, spatial and temporal extent,
        available asset types, band information, summaries (platforms, instruments),
        and other metadata useful for understanding what data a collection contains.

        Use after ListCollections to inspect a collection of interest.
    """),
    annotations=MCPToolAnnotations(
        readOnlyHint=True,
        idempotentHint=True,
    ),
)
async def get_collection(
    ctx: Context,
    collection_id: str = Field(
        description="The collection ID (from ListCollections results)"
    ),
) -> list[TextContent]:
    """Get detailed collection metadata."""
    async with tool_scope(ctx) as tc:
        raw = await tc.stac.get_collection(collection_id)
        summary = StacCollectionSummary.from_stac(raw)
        text = format_collection_detail(summary, raw)
        return tc.text_response(text)
