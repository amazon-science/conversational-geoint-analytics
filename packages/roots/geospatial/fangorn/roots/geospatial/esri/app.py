from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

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
from fangorn.heartwood.observability import (
    shutdown_tracing,
)
from fangorn.roots.core import BaseStorage, StorageFactory
from fangorn.roots.core.arrow import (
    classify_external_error,
    describe_external_error,
    stream_pages_to_storage,
)
from fangorn.roots.geospatial.esri.clients import ArcGISHTTPClient
from fangorn.roots.geospatial.esri.models import EsriMCPServerConfig
from fangorn.roots.geospatial.esri.services import (
    EsriQueryService,
    ServiceDiscoveryEngine,
    ToolRegistrationManager,
)

config = EsriMCPServerConfig()
logger.debug(f"Loaded config from environment: server={config.server_name}")


@asynccontextmanager
async def lifespan(app: FangornMCP) -> AsyncIterator[dict]:
    """Server lifespan for startup/shutdown.

    Uses AsyncExitStack for resource cleanup with tracing callback registered
    first (runs last due to LIFO) to ensure spans from cleanup are captured.
    """
    async with AsyncExitStack() as stack:
        # Register tracing shutdown FIRST - runs LAST due to LIFO ordering
        # This ensures spans from resource cleanup are captured before flush
        stack.callback(shutdown_tracing)

        stack.enter_context(logger.contextualize(logger_name=app.config.server_name))

        logger.info("Starting up Esri MCP Server with automatic discovery...")

        arcgis_client = await stack.enter_async_context(
            ArcGISHTTPClient(
                timeout=config.request_timeout,
                rate_limit_delay=config.rate_limit_delay,
            )
        )
        app.state.arcgis_client = arcgis_client

        service = EsriQueryService(
            arcgis_client=arcgis_client, default_max_features=config.max_output
        )
        app.state.service = service

        tool_manager = ToolRegistrationManager(
            max_output=config.max_output,
            default_spatial_reference=config.default_spatial_reference,
            server_id=config.server_name,
        )
        app.state.tool_manager = tool_manager

        # Initialize storage service — Iceberg preferred for incremental writes,
        # Parquet fallback collects all pages then writes a single file.
        storage = StorageFactory.from_config(
            config, source_name="roots-geospatial-esri"
        )
        if not storage.supports_incremental:
            logger.warning(
                "Iceberg not configured — falling back to Parquet storage. "
                "Set ROOTS_ESRI_ICEBERG_CATALOG_URI and "
                "ROOTS_ESRI_ICEBERG_WAREHOUSE for incremental writes."
            )
        app.state.storage = storage

        # Perform service discovery and analysis. When `service_urls` is set,
        # bypass the directory crawl and analyze the explicit list directly —
        # required when the upstream org's Services Directory listing is
        # gated or returns an empty list to anonymous callers, while
        # individual FeatureServer URLs remain publicly readable.
        if config.service_urls:
            logger.info(
                f"Using {len(config.service_urls)} explicit FeatureServer URLs "
                "(directory crawl bypassed)"
            )
        else:
            logger.info(
                f"Discovering and analyzing services from: {config.services_endpoint}"
            )
        discovery_engine = ServiceDiscoveryEngine(
            arcgis_client=arcgis_client,
            max_concurrent_requests=config.max_concurrent_requests,
            rate_limit_delay=config.rate_limit_delay,
            max_services_limit=config.max_services_limit,
        )
        app.state.discovery_engine = discovery_engine

        try:
            if config.service_urls:
                service_metadata_list = await discovery_engine.analyze_service_urls(
                    config.service_urls
                )
            else:
                service_metadata_list = await discovery_engine.discover_and_analyze(
                    config.services_endpoint
                )

            if not service_metadata_list:
                logger.warning(
                    "No Feature Services discovered. Server will start with no tools."
                )
            else:
                logger.info(
                    f"Successfully discovered and analyzed {len(service_metadata_list)} services"
                )

                tool_registrations = tool_manager.create_tool_registration_list(
                    service_metadata_list
                )

                logger.info(f"Generated {len(tool_registrations)} tool registrations")

                for tool_metadata in tool_registrations:
                    register_dynamic_tool(
                        app, tool_metadata, tool_manager, service, storage
                    )

                summary = tool_manager.get_registration_summary()
                logger.info(f"Successfully registered {summary['total_tools']} tools")
                for tool_info in summary["services"]:
                    logger.debug(
                        f"  - {tool_info['tool_name']}: {tool_info['service_name']} "
                        f"({tool_info['layer_count']} layers)"
                    )

        except Exception as e:
            logger.error(f"Error during service discovery: {e}")
            logger.warning("Server will start with no tools due to discovery failure")

        logger.info("Startup complete")

        yield {}

        # Teardown - stack handles cleanup, tracing flushes last
        logger.info("Shutting down...")


def register_dynamic_tool(
    app: FangornMCP,
    tool_metadata: dict,
    tool_manager: ToolRegistrationManager,
    service: EsriQueryService,
    storage: BaseStorage,
):
    """Register a dynamic tool with the MCP server.

    Dataset lifecycle is managed by the gateway - workers just write to S3
    and return WorkspaceObject. The gateway creates PENDING before invoking
    and updates to COMPLETE when it receives the WorkspaceObject response.

    Args:
        app: The FangornMCP application
        tool_metadata: Tool metadata including name, description, and parameters
        tool_manager: Tool registration manager
        service: Esri query service
        storage: Dataset storage service for S3 writes
    """
    tool_name = tool_metadata["name"]
    tool_title = tool_metadata.get("title")
    description = tool_metadata["description"]
    params = tool_metadata["parameters"]

    mcp_annotations = None
    if "annotations" in tool_metadata and tool_metadata["annotations"]:
        hw_annotations = tool_metadata["annotations"]
        mcp_annotations = MCPToolAnnotations(
            readOnlyHint=hw_annotations.read_only_hint,
            destructiveHint=hw_annotations.destructive_hint,
            idempotentHint=hw_annotations.idempotent_hint,
            openWorldHint=hw_annotations.open_world_hint,
        )

    @app.tool(
        name=tool_name,
        title=tool_title,
        description=description,
        annotations=mcp_annotations,
    )
    async def dynamic_query_tool(
        ctx: Context,
        layer: int = Field(
            default=params["layer"]["default"],
            description=params["layer"]["description"],
        ),
        location: str = Field(
            default=params["location"]["default"],
            description=params["location"]["description"],
        ),
        where_clause: str | None = Field(
            default="1=1", description=params["where_clause"]["description"]
        ),
        result_name: str | None = Field(
            default=None,
            description="Human-readable name for the result dataset (e.g., 'DC Fire Stations'). Provide a descriptive name that describes what the data represents.",
        ),
    ) -> list[TextContent]:
        """Dynamically generated tool to query an Esri Feature Server.

        Args:
            ctx: Request context
            layer: The layer ID to query
            location: The location in WKT format
            where_clause: SQL WHERE clause for filtering
            result_name: Human-readable name for the result dataset

        Returns:
            Query results as list of TextContent with WorkspaceObject
        """
        # Coerce an explicit null filter back to the "match all" default. The
        # Field default only applies when the arg is absent; plan replay
        # (ExecutePlan) re-sends captured node params with where_clause=None
        # explicitly, which would otherwise fail downstream string handling.
        if where_clause is None:
            where_clause = "1=1"

        try:
            request_context = require_request_context()
            workspace_id = request_context.workspace_id
        except Exception:
            raise_tool_error(
                "No workspace context. Authentication required.",
                ErrorCode.AUTH_REQUIRED,
            )

        service_url = tool_manager.get_service_url(tool_name)
        spatial_reference = tool_manager.get_spatial_reference(tool_name)
        # Output CRS — retrieve_pages() transforms all geometries to WGS84,
        # but we derive the string from the discovered spatial reference so
        # the CRS flows from metadata rather than being assumed.
        output_crs = "EPSG:4326"

        if not service_url:
            logger.error(f"Service URL not found for tool {tool_name}")
            raise_tool_error(
                f"Service configuration not found for {tool_name}",
                ErrorCode.CAPABILITY_UNAVAILABLE,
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

        # Create progress callback to keep MCP connection alive during pagination
        async def report_progress(
            progress: float, total: float | None, message: str | None
        ) -> None:
            """Report pagination progress via MCP."""
            await ctx.report_progress(progress, total, message)

        with logger.contextualize(**client_meta):
            logger.info(
                f"Running Esri feature retrieval tool: {tool_name} "
                f"(layer={layer}, where={where_clause[:50]}...)"
            )

            title = result_name or f"ESRI Query: {tool_name} layer {layer}"

            try:
                return await stream_pages_to_storage(
                    storage=storage,
                    pages=service.retrieve_pages(
                        url=service_url,
                        spatial_reference=spatial_reference,
                        layer=layer,
                        location=location,
                        where_clause=where_clause,
                        max_features=tool_manager.max_output,
                        progress_callback=report_progress,
                    ),
                    ctx=ctx,
                    workspace_id=workspace_id,
                    dataset_id=tool_call_id,
                    title=title,
                    description=f"Query from {tool_name} with filter: {where_clause}",
                    summary_template=(
                        "Retrieved {total_rows} features from "
                        f"{tool_name} (layer {layer}), saved as dataset"
                    ),
                    crs=output_crs,
                    query_extent=location,
                    identity_column=tool_manager.get_object_id_field(tool_name, layer),
                    # So a result that lands exactly on the cap says it is a
                    # truncated slice instead of reading as the whole layer.
                    row_cap=tool_manager.max_output,
                )

            except Exception as e:
                logger.error(f"Error executing tool {tool_name}: {e}")
                raise_tool_error(describe_external_error(e), classify_external_error(e))

    logger.debug(f"Registered dynamic tool: {tool_name}")


app = FangornMCP(
    name=config.server_name,
    instructions=config.instructions,
    config=config,
    lifespan=lifespan,
)
