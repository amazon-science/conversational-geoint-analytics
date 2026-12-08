"""Generic OpenSearch MCP server.

Exposes configurable tools for querying any OpenSearch/Elasticsearch
data source. Supports structured search, raw Lucene queries, and
field discovery.

Tools:
    - Search: Structured query with type, date, and geo filters
    - LuceneQuery: Raw Lucene query string execution
    - DiscoverFields: Index mapping introspection
"""

import json
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import NoReturn

import geopandas as gpd
import pandas as pd
from mcp.server.fastmcp import Context
from mcp.shared.exceptions import McpError
from mcp.types import ErrorData
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import (
    FangornMCP,
    WorkerContextError,
    get_worker_context,
    run_server,
)
from fangorn.heartwood.models import WorkspaceObject
from fangorn.heartwood.observability import (
    configure_tracing,
    instrument_http_clients,
    shutdown_tracing,
)
from fangorn.roots.connectors.opensearch.clients.auth import create_auth_provider
from fangorn.roots.connectors.opensearch.clients.opensearch_client import (
    OpenSearchClient,
)
from fangorn.roots.connectors.opensearch.config import OpenSearchConfig
from fangorn.roots.connectors.opensearch.models.exceptions import OpenSearchError
from fangorn.roots.connectors.opensearch.models.record import hits_to_geodataframe
from fangorn.roots.core import BaseStorage, StorageFactory
from fangorn.roots.core.truncation import CAP_TRUNCATION_NOTICE
from fangorn.warden.client import WardenClient

config = OpenSearchConfig()
logger.debug(f"Loaded config: server={config.server_name}")


def _hits_identity_column() -> str | None:
    """The per-row identity of a hits frame, when the source guarantees one.

    Standard OpenSearch guarantees every hit a unique ``_id`` within the
    index, and ``hits_to_geodataframe`` materializes it as the ``record_id``
    column — that is the connector-contract declaration. The ``get_params``
    response format carries no ``_id``; there ``record_id`` falls back to the
    operator-configured id_field, which the source does not guarantee present
    on every entry, so no identity is declared for that format.

    Returns:
        The identity column name, or None when the source cannot guarantee it.
    """
    return "record_id" if config.response_format != "get_params" else None


def _raise_tool_error(message: str, error_code: ErrorCode) -> NoReturn:
    """Raise an MCP error with structured error code."""
    error_payload = json.dumps({
        "error_code": error_code.value,
        "message": message,
    })
    raise McpError(
        ErrorData(
            code=-1,
            message=error_payload,
            data={"error_code": error_code.value},
        )
    )


@asynccontextmanager
async def lifespan(app: FangornMCP) -> AsyncIterator[dict]:
    """Server lifespan for startup/shutdown."""
    async with AsyncExitStack() as stack:
        stack.callback(shutdown_tracing)
        stack.enter_context(logger.contextualize(logger_name=app.config.server_name))

        logger.info(f"Starting {config.display_name} connector...")

        auth_provider = create_auth_provider(config)
        app.state.auth_provider = auth_provider

        os_client = OpenSearchClient(config=config, auth_provider=auth_provider)
        app.state.os_client = os_client

        storage = StorageFactory.from_config(config, source_name=config.server_name)
        app.state.storage = storage

        logger.info(f"{config.display_name} connector ready (auth={config.auth_type})")
        yield {}

        logger.info(f"Shutting down {config.display_name} connector...")
        await os_client.close()


app = FangornMCP(
    name=config.server_name,
    instructions=config.instructions,
    config=config,
    lifespan=lifespan,
)


# The schema is bounded by the server's own ceiling, so the number a caller asks
# for is the number the fetch runs under — which is what makes it the right
# `row_cap` to report. The client keeps its own clamp as a backstop.
_MAX_RESULTS = config.max_results
_MAX_RESULTS_DESCRIPTION = (
    f"Maximum records to return (1-{_MAX_RESULTS}). {CAP_TRUNCATION_NOTICE}"
)


@app.tool(
    name="Search",
    description=f"""Search {config.display_name} using structured filters.

Use this tool to query the data source with type, date range, and
geographic bounding box filters. Results are returned as a geospatial
dataset for map display and downstream analysis.

Supports filtering by:
- keyword: Free-text search (Lucene syntax supported)
- type_filter: Exact match on product/collection type
- date_from/date_to: Temporal range (ISO format or relative like 'now-7d')
- bbox: Geographic bounding box [minLon, minLat, maxLon, maxLat]

Data source: {config.display_name} ({config.endpoint_url})""",
    annotations=MCPToolAnnotations(readOnlyHint=False, idempotentHint=True),
)
async def search_tool(
    ctx: Context,
    output_title: str = Field(description="Title for the output dataset"),
    keyword: str = Field(
        default="",
        description="Free-text search query (supports Lucene syntax). Leave empty for all records.",
    ),
    type_filter: str = Field(
        default="",
        description="Filter by type/category (exact match on the type field).",
    ),
    date_from: str = Field(
        default="",
        description="Start date filter (ISO format or ES syntax like 'now-7d').",
    ),
    date_to: str = Field(
        default="",
        description="End date filter (ISO format or ES syntax like 'now').",
    ),
    bbox_min_lon: float = Field(default=0.0, description="Bounding box min longitude."),
    bbox_min_lat: float = Field(default=0.0, description="Bounding box min latitude."),
    bbox_max_lon: float = Field(default=0.0, description="Bounding box max longitude."),
    bbox_max_lat: float = Field(default=0.0, description="Bounding box max latitude."),
    max_results: int = Field(
        default=_MAX_RESULTS,
        description=_MAX_RESULTS_DESCRIPTION,
        ge=1,
        le=_MAX_RESULTS,
    ),
) -> list:
    """Search the data source with structured filters."""
    try:
        worker_ctx = get_worker_context(ctx)
    except WorkerContextError as e:
        return WorkspaceObject.error_response(str(e))

    os_client: OpenSearchClient = app.state.os_client
    storage: BaseStorage = app.state.storage

    with logger.contextualize(**worker_ctx.log_context()):
        logger.info(
            f"Search: keyword={keyword or 'none'}, type={type_filter or 'all'}, "
            f"date={date_from or '*'} to {date_to or '*'}"
        )

        try:
            bbox = None
            if any([bbox_min_lon, bbox_min_lat, bbox_max_lon, bbox_max_lat]):
                bbox = [bbox_min_lon, bbox_min_lat, bbox_max_lon, bbox_max_lat]

            query = os_client.build_query(
                keyword=keyword or None,
                type_filter=type_filter or None,
                date_from=date_from or None,
                date_to=date_to or None,
                bbox=bbox,
            )

            response = await os_client.search(query, size=max_results)

            hits = _extract_hits(response)

            if not hits:
                return storage.empty_result(
                    workspace_id=worker_ctx.workspace_id,
                    tool_call_id=worker_ctx.tool_call_id,
                    title=output_title,
                    description=f"{config.display_name} search",
                    summary="No records found matching the query.",
                )

            gdf = hits_to_geodataframe(
                hits=hits,
                geo_field=config.geo_field,
                time_field=config.time_field,
                type_field=config.type_field,
                id_field=config.id_field,
            )

            return await storage.persist_and_respond(
                ctx=ctx,
                gdf=gdf,
                workspace_id=worker_ctx.workspace_id,
                tool_call_id=worker_ctx.tool_call_id,
                title=output_title,
                description=f"{config.display_name} search results",
                summary=f"Found {len(gdf)} records, saved as '{output_title}'",
                crs="EPSG:4326",
                identity_column=_hits_identity_column(),
                row_cap=max_results,
            )

        except OpenSearchError as e:
            logger.exception(f"Search failed: {e}")
            _raise_tool_error(f"Search failed: {e}", ErrorCode.INVOCATION_ERROR)
        except Exception as e:
            logger.exception(f"Search failed: {e}")
            _raise_tool_error(f"Search failed: {e}", ErrorCode.INVOCATION_ERROR)


@app.tool(
    name="LuceneQuery",
    description=f"""Execute a raw Lucene query against {config.display_name}.

Use this tool for complex queries that the structured Search tool can't express.
Supports full Apache Lucene query syntax including:
- Field queries: fieldName:value
- Boolean: AND, OR, NOT
- Wildcards: field:val*
- Ranges: field:[min TO max]
- Phrases: field:"exact phrase"

Data source: {config.display_name} ({config.endpoint_url})""",
    annotations=MCPToolAnnotations(readOnlyHint=False, idempotentHint=True),
)
async def lucene_query_tool(
    ctx: Context,
    output_title: str = Field(description="Title for the output dataset"),
    query: str = Field(description="Lucene query string"),
    max_results: int = Field(
        default=_MAX_RESULTS,
        description=_MAX_RESULTS_DESCRIPTION,
        ge=1,
        le=_MAX_RESULTS,
    ),
) -> list:
    """Execute a raw Lucene query."""
    try:
        worker_ctx = get_worker_context(ctx)
    except WorkerContextError as e:
        return WorkspaceObject.error_response(str(e))

    os_client: OpenSearchClient = app.state.os_client
    storage: BaseStorage = app.state.storage

    with logger.contextualize(**worker_ctx.log_context()):
        logger.info(f"LuceneQuery: {query[:100]}")

        try:
            response = await os_client.search_raw_lucene(query, size=max_results)
            hits = _extract_hits(response)

            if not hits:
                return storage.empty_result(
                    workspace_id=worker_ctx.workspace_id,
                    tool_call_id=worker_ctx.tool_call_id,
                    title=output_title,
                    description=f"{config.display_name} Lucene query",
                    summary=f"No records found for query: {query}",
                )

            gdf = hits_to_geodataframe(
                hits=hits,
                geo_field=config.geo_field,
                time_field=config.time_field,
                type_field=config.type_field,
                id_field=config.id_field,
            )

            return await storage.persist_and_respond(
                ctx=ctx,
                gdf=gdf,
                workspace_id=worker_ctx.workspace_id,
                tool_call_id=worker_ctx.tool_call_id,
                title=output_title,
                description=f"{config.display_name} Lucene query: {query[:50]}",
                summary=f"Found {len(gdf)} records for query '{query}', saved as '{output_title}'",
                crs="EPSG:4326",
                identity_column=_hits_identity_column(),
                row_cap=max_results,
            )

        except OpenSearchError as e:
            logger.exception(f"LuceneQuery failed: {e}")
            _raise_tool_error(f"LuceneQuery failed: {e}", ErrorCode.INVOCATION_ERROR)
        except Exception as e:
            logger.exception(f"LuceneQuery failed: {e}")
            _raise_tool_error(f"LuceneQuery failed: {e}", ErrorCode.INVOCATION_ERROR)


@app.tool(
    name="DiscoverFields",
    description=f"""Discover available fields in {config.display_name}.

Use this tool to learn what fields are available for querying.
Returns field names and types from the index mapping.""",
    annotations=MCPToolAnnotations(readOnlyHint=True, idempotentHint=True),
)
async def discover_fields_tool(
    ctx: Context,
    output_title: str = Field(description="Title for the output"),
) -> list:
    """Discover available fields in the data source."""
    try:
        worker_ctx = get_worker_context(ctx)
    except WorkerContextError as e:
        return WorkspaceObject.error_response(str(e))

    os_client: OpenSearchClient = app.state.os_client
    storage: BaseStorage = app.state.storage

    with logger.contextualize(**worker_ctx.log_context()):
        logger.info("DiscoverFields")

        try:
            mapping = await os_client.get_mapping()

            if not mapping:
                # Fallback: return configured field info
                fields_info = [
                    {
                        "field": config.geo_field,
                        "role": "geometry",
                        "type": "geo_shape",
                    },
                    {"field": config.time_field, "role": "temporal", "type": "date"},
                    {
                        "field": config.type_field,
                        "role": "type/category",
                        "type": "keyword",
                    },
                    {"field": config.id_field, "role": "identifier", "type": "keyword"},
                ]

                gdf = gpd.GeoDataFrame(pd.DataFrame(fields_info))
                # No identity declared: this is an introspection listing of
                # the connector's configured field roles, not per-document
                # rows — the same field name can serve multiple roles.
                return await storage.persist_and_respond(
                    ctx=ctx,
                    gdf=gdf,
                    workspace_id=worker_ctx.workspace_id,
                    tool_call_id=worker_ctx.tool_call_id,
                    title=output_title,
                    description=f"{config.display_name} field configuration",
                    summary=f"Configured fields for {config.display_name}: geo={config.geo_field}, time={config.time_field}, type={config.type_field}",
                )

            fields = _flatten_mapping(mapping)
            gdf = gpd.GeoDataFrame(pd.DataFrame(fields))

            # No identity declared: a flattened index mapping is metadata
            # about fields, not documents — there is no source-guaranteed
            # per-row identity to declare.
            return await storage.persist_and_respond(
                ctx=ctx,
                gdf=gdf,
                workspace_id=worker_ctx.workspace_id,
                tool_call_id=worker_ctx.tool_call_id,
                title=output_title,
                description=f"{config.display_name} index mapping",
                summary=f"Found {len(fields)} fields in {config.display_name}",
            )

        except Exception as e:
            logger.exception(f"DiscoverFields failed: {e}")
            _raise_tool_error(f"DiscoverFields failed: {e}", ErrorCode.INVOCATION_ERROR)


def _extract_hits(response: dict) -> list[dict]:
    """Extract hit documents from an API response.

    Handles both standard OpenSearch format and GET-params format.
    """
    if config.response_format == "get_params":
        # GET-params format returns {"feed": {"entry": [...]}}
        feed = response.get("feed", {})
        return feed.get("entry", [])

    # Standard OpenSearch: {"hits": {"hits": [...]}}
    return response.get("hits", {}).get("hits", [])


def _flatten_mapping(mapping: dict) -> list[dict]:
    """Flatten an OpenSearch mapping into a list of field dicts."""
    fields = []

    def _recurse(properties: dict, prefix: str = ""):
        for name, info in properties.items():
            full_name = f"{prefix}{name}" if not prefix else f"{prefix}.{name}"
            field_type = info.get("type", "object")
            fields.append({"field": full_name, "type": field_type})
            if "properties" in info:
                _recurse(info["properties"], full_name)

    # Handle various mapping response structures
    for index_name, index_mapping in mapping.items():
        props = (
            index_mapping.get("mappings", {}).get("properties", {})
            if isinstance(index_mapping, dict)
            else {}
        )
        if props:
            _recurse(props)
            break  # Only process first index

    return fields


def create_app():
    """Create the Starlette app for uvicorn factory mode."""
    configure_tracing(service_name=config.server_name)
    instrument_http_clients()

    logger.info(f"Starting with platform auth (Warden: {config.warden_url})")
    warden_client = WardenClient(base_url=config.warden_url)
    return app.create_platform_app(warden_client=warden_client)


def main() -> None:
    """Run the OpenSearch MCP server."""
    run_server(
        "fangorn.roots.connectors.opensearch.server:create_app", config, factory=True
    )


if __name__ == "__main__":
    main()
