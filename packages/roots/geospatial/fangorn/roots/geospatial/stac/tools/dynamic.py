"""Dynamic per-collection tool registration for STAC.

Registers a closure-based MCP tool for each discovered STAC collection.
Each tool queries its specific collection using the STAC search API and
persists results via incremental Iceberg hydration.
"""

from __future__ import annotations

import geopandas as gpd
from mcp.server.fastmcp import Context
from mcp.types import TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import (
    FangornMCP,
    raise_tool_error,
    read_client_ctx,
    require_request_context,
)
from fangorn.roots.core import geojson_features_to_arrow, validate_coordinates
from fangorn.roots.core.arrow import classify_external_error, describe_external_error
from fangorn.roots.core.storage import BaseStorage
from fangorn.roots.geospatial.stac.clients.stac import StacClient
from fangorn.roots.geospatial.stac.services.tool_registration import (
    StacToolRegistrationManager,
)


def register_collection_tool(
    app: FangornMCP,
    tool_metadata: dict,
    tool_manager: StacToolRegistrationManager,
    stac_client: StacClient,
    storage: BaseStorage,
) -> None:
    """Register a dynamic per-collection query tool on the MCP server.

    Uses a closure to capture the collection_id and shared services so
    that each tool function knows which collection to query at invocation time.

    Args:
        app: The FangornMCP application instance.
        tool_metadata: Dict with 'name', 'description', 'collection_id'.
        tool_manager: Registration manager for runtime lookups.
        stac_client: Shared STAC API client.
        storage: Storage backend for incremental writes.
    """
    tool_name = tool_metadata["name"]
    description = tool_metadata["description"]
    collection_id = tool_metadata["collection_id"]

    @app.tool(
        name=tool_name,
        description=description,
        annotations=MCPToolAnnotations(
            readOnlyHint=False,
            idempotentHint=True,
        ),
    )
    async def dynamic_stac_query(
        ctx: Context,
        output_title: str | None = Field(
            default=None,
            description="Title for the output dataset (default: '<collection> search')",
        ),
        bbox: list[float] | None = Field(
            default=None,
            description=(
                "Bounding box [minLon, minLat, maxLon, maxLat] in WGS84. "
                "Coordinates follow [longitude, latitude] order."
            ),
        ),
        datetime_range: str | None = Field(
            default=None,
            description=(
                "ISO 8601 datetime range. Examples: "
                "'2024-01-01T00:00:00Z/2024-01-31T23:59:59Z', '2024-06-01T00:00:00Z/..', '../2024-12-31T23:59:59Z'"
            ),
        ),
        max_items: int = Field(
            default=100,
            description="Maximum number of items to return (1-500)",
            ge=1,
            le=500,
        ),
    ) -> list[TextContent]:
        """Query a STAC collection and persist results as a geospatial dataset."""
        output_title = output_title or f"{collection_id} search"
        try:
            request_context = require_request_context()
            workspace_id = request_context.workspace_id
        except Exception:
            raise_tool_error(
                "No workspace context. Authentication required.",
                ErrorCode.AUTH_REQUIRED,
            )

        client_meta = read_client_ctx(ctx)
        tool_call = client_meta.get("tool_call", {})
        tool_call_id = tool_call.get("tool_call_id")
        if not tool_call_id:
            raise_tool_error(
                "Missing tool_call_id in request metadata. "
                "Callers must provide _meta.client.tool_call.tool_call_id.",
                ErrorCode.INVOCATION_ERROR,
            )

        if bbox is not None:
            if len(bbox) != 4:
                raise_tool_error(
                    "bbox must have exactly 4 values: [minLon, minLat, maxLon, maxLat]",
                    ErrorCode.INVOCATION_ERROR,
                )
            min_lon, min_lat, max_lon, max_lat = bbox
            if not validate_coordinates(min_lon, min_lat):
                raise_tool_error(
                    f"Invalid SW corner coordinates: lon={min_lon}, lat={min_lat}",
                    ErrorCode.INVOCATION_ERROR,
                )
            if not validate_coordinates(max_lon, max_lat):
                raise_tool_error(
                    f"Invalid NE corner coordinates: lon={max_lon}, lat={max_lat}",
                    ErrorCode.INVOCATION_ERROR,
                )
            if min_lon > max_lon:
                raise_tool_error(
                    f"minLon ({min_lon}) must be <= maxLon ({max_lon})",
                    ErrorCode.INVOCATION_ERROR,
                )
            if min_lat > max_lat:
                raise_tool_error(
                    f"minLat ({min_lat}) must be <= maxLat ({max_lat})",
                    ErrorCode.INVOCATION_ERROR,
                )

        with logger.contextualize(**client_meta):
            logger.info(
                f"STAC query: {tool_name} (collection={collection_id}, "
                f"bbox={bbox}, datetime={datetime_range}, max={max_items})"
            )

            # STAC spec mandates EPSG:4326 for item footprints and search bbox.
            # Individual asset CRSs may differ (e.g., UTM zones for Sentinel-2 bands).
            output_crs = "EPSG:4326"
            dataset_id = tool_call_id
            incremental_started = False

            try:
                result = await stac_client.search(
                    bbox=bbox,
                    datetime_range=datetime_range,
                    collections=[collection_id],
                    limit=max_items,
                )
                features = result.get("features", [])

                if not features:
                    return storage.empty_result(
                        workspace_id=workspace_id,
                        tool_call_id=dataset_id,
                        title=output_title,
                        description=f"STAC query on {collection_id} (no results)",
                        summary=_build_empty_summary(
                            collection_id, bbox, datetime_range
                        ),
                    )

                # Build a single Arrow table from ALL features at once.
                # This unions property keys across heterogeneous items
                # (pa.Table.from_pylist naturally fills missing keys with null),
                # avoiding the schema-lock problem where page 1 drops columns
                # that only appear in later items.
                enriched = _enrich_features(features)
                arrow_table, extent_bounds = geojson_features_to_arrow(enriched)
                total_rows = arrow_table.num_rows

                temporal_min: str | None = None
                temporal_max: str | None = None
                for f in features:
                    dt = f.get("properties", {}).get("datetime")
                    if dt:
                        if temporal_min is None or dt < temporal_min:
                            temporal_min = dt
                        if temporal_max is None or dt > temporal_max:
                            temporal_max = dt

                query_time_window: list[str] | None = None
                if temporal_min and temporal_max:
                    query_time_window = [temporal_min, temporal_max]

                summary = (
                    f"Retrieved {total_rows} items from {collection_id}, "
                    f"saved as dataset"
                )
                description = (
                    f"STAC query results from {collection_id} ({total_rows} items)"
                )

                if storage.supports_incremental:
                    # Iceberg: use incremental API for efficient writes
                    await storage.begin_incremental(
                        workspace_id,
                        dataset_id,
                        arrow_table,
                        crs=output_crs,
                    )
                    incremental_started = True

                    return await storage.finalize_incremental(
                        ctx=ctx,
                        workspace_id=workspace_id,
                        dataset_id=dataset_id,
                        title=output_title,
                        description=description,
                        summary=summary,
                        total_rows=total_rows,
                        crs=output_crs,
                        extent=extent_bounds,
                        query_time_window=query_time_window,
                        columns=[
                            {"name": f.name, "type": str(f.type)}
                            for f in arrow_table.schema
                            if f.name != "geometry"
                        ],
                        geometry_column=(
                            "geometry"
                            if "geometry" in arrow_table.column_names
                            else None
                        ),
                        identity_column="item_id",
                        row_cap=max_items,
                    )
                else:
                    # Parquet fallback: convert to GeoDataFrame and persist
                    gdf = gpd.GeoDataFrame.from_features(enriched, crs=output_crs)
                    return await storage.persist_and_respond(
                        ctx=ctx,
                        gdf=gdf,
                        workspace_id=workspace_id,
                        tool_call_id=dataset_id,
                        title=output_title,
                        description=description,
                        summary=summary,
                        crs=output_crs,
                        query_time_window=query_time_window,
                        identity_column="item_id",
                        row_cap=max_items,
                    )

            except Exception as e:
                if incremental_started:
                    try:
                        await storage.rollback_incremental(workspace_id, dataset_id)
                    except Exception as rollback_err:
                        logger.warning(
                            f"Rollback failed for {dataset_id}: {rollback_err}"
                        )
                logger.error(f"Error executing STAC query {tool_name}: {e}")
                raise_tool_error(describe_external_error(e), classify_external_error(e))

    logger.debug(f"Registered dynamic STAC tool: {tool_name} -> {collection_id}")


def _enrich_features(features: list[dict]) -> list[dict]:
    """Enrich STAC features with asset hrefs as properties.

    Flattens all properties from each feature and adds asset download
    links as additional columns. The geometry is preserved for Arrow
    conversion.

    Computes a union of all property keys across features so that
    pa.Table.from_pylist produces columns for every key (heterogeneous
    items won't lose columns that only appear in some items).

    Returns new feature dicts suitable for geojson_features_to_arrow().
    """
    # First pass: build enriched property dicts per feature
    enriched_props: list[dict] = []
    all_keys: set[str] = set()

    for feature in features:
        props = dict(feature.get("properties", {}))
        props["item_id"] = feature.get("id", "")
        props["collection"] = feature.get("collection") or props.get("collection", "")

        assets = feature.get("assets", {})
        for asset_key, asset_val in assets.items():
            href = asset_val.get("href", "")
            if href:
                safe_key = asset_key.replace("-", "_").replace(".", "_")
                props[f"asset_{safe_key}_href"] = href
                # Media type lets the agent choose LoadVectorAsset (vector /
                # tabular) vs DownloadAsset (raster) without a GetItem call.
                if asset_val.get("type"):
                    props[f"asset_{safe_key}_type"] = asset_val["type"]

        all_keys.update(props.keys())
        enriched_props.append(props)

    # Second pass: ensure every row has all keys (None for missing)
    enriched: list[dict] = []
    for i, feature in enumerate(features):
        props = enriched_props[i]
        for key in all_keys:
            if key not in props:
                props[key] = None

        enriched.append({
            "type": "Feature",
            "geometry": feature.get("geometry"),
            "properties": props,
        })
    return enriched


def _build_empty_summary(
    collection_id: str,
    bbox: list[float] | None,
    datetime_range: str | None,
) -> str:
    """Build a human-readable summary for empty search results."""
    parts = [f"No items matched in collection '{collection_id}'."]
    if bbox:
        parts.append(f"Bbox: [{', '.join(f'{v:.2f}' for v in bbox)}]")
    if datetime_range:
        parts.append(f"Time: {datetime_range}")
    return " ".join(parts)
