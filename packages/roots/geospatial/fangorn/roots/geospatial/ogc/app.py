"""OGC MCP server entry point.

This module provides the main entry point for the OGC MCP server,
implementing WFS service discovery and dynamic tool registration
following the ESRI integration pattern.
"""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import FangornMCP
from fangorn.heartwood.observability import (
    shutdown_tracing,
)
from fangorn.roots.core import StorageFactory
from fangorn.roots.geospatial.ogc.clients.http import OGCHTTPClient
from fangorn.roots.geospatial.ogc.clients.wfs.factory import WFSClientFactory
from fangorn.roots.geospatial.ogc.models import OGCMCPServerConfig
from fangorn.roots.geospatial.ogc.models.exceptions import WFSDiscoveryError
from fangorn.roots.geospatial.ogc.services.tool_manager import ToolRegistrationManager
from fangorn.roots.geospatial.ogc.services.wfs.discovery import (
    WFSServiceDiscoveryEngine,
)
from fangorn.roots.geospatial.ogc.services.wfs.query import WFSQueryService

config = OGCMCPServerConfig()
logger.debug(f"Loaded config from environment: server={config.server_name}")


@asynccontextmanager
async def lifespan(app: FangornMCP) -> AsyncIterator[dict]:
    """Server lifespan for startup/shutdown.

    Uses AsyncExitStack for resource cleanup with tracing callback registered
    first (runs last due to LIFO) to ensure spans from cleanup are captured.

    Args:
        app: The FangornMCP application instance.

    Yields:
        Empty dict (state is stored on app.state).
    """
    async with AsyncExitStack() as stack:
        # Register tracing shutdown FIRST - runs LAST due to LIFO ordering
        # This ensures spans from resource cleanup are captured before flush
        stack.callback(shutdown_tracing)

        stack.enter_context(logger.contextualize(logger_name=app.config.server_name))

        logger.info("Starting up OGC MCP Server with automatic discovery...")

        http_client = await stack.enter_async_context(
            OGCHTTPClient(
                timeout=config.wfs_timeout,
                bypass_cdn_cache=config.wfs_bypass_cdn_cache,
            )
        )
        app.state.http_client = http_client

        # Initialize storage service — Iceberg preferred for incremental writes,
        # Parquet fallback collects all pages then writes a single file.
        storage = StorageFactory.from_config(config, source_name="roots-geospatial-ogc")
        if not storage.supports_incremental:
            logger.warning(
                "Iceberg not configured — falling back to Parquet storage. "
                "Set ROOTS_OGC_ICEBERG_CATALOG_URI and "
                "ROOTS_OGC_ICEBERG_WAREHOUSE for incremental writes."
            )
        app.state.storage = storage

        tool_manager = ToolRegistrationManager(
            max_output=config.max_output,
            default_srs=config.wfs_srs_name,
            server_id=config.server_name,
        )
        app.state.tool_manager = tool_manager

        logger.info(f"Discovering WFS service at: {config.wfs_url}")
        discovery_engine = WFSServiceDiscoveryEngine(
            http_client=http_client,
            max_concurrent_requests=10,
            fetch_schemas=True,
            default_srs=config.wfs_srs_name,
            supports_cql=config.wfs_supports_cql,
        )
        app.state.discovery_engine = discovery_engine

        # Discovery is a launch-critical dependency. Retry transient failures
        # with backoff, validate the result, and FAIL STARTUP (unhealthy) rather
        # than serve an empty toolset: a bricked-but-"Ready" replica silently
        # answers tools/list with [], and with >1 replica that becomes a
        # load-balancer coin-flip. Failing to launch keeps it out of the Service
        # and lets k8s restart it until discovery succeeds.
        service_metadata = await discovery_engine.discover_and_analyze_with_retry(
            wfs_url=config.wfs_url,
            version=config.wfs_version,
            max_attempts=config.discovery_max_attempts,
            base_delay_seconds=config.discovery_retry_base_delay,
        )
        app.state.service_metadata = service_metadata
        logger.info(f"Successfully discovered {len(service_metadata.layers)} layers")

        wfs_client = await WFSClientFactory.create(
            url=config.wfs_url,
            http_client=http_client,
            version=service_metadata.version,
            default_srs=config.wfs_srs_name,
            supports_cql=config.wfs_supports_cql,
            output_format_override=config.wfs_output_format,
        )
        app.state.wfs_client = wfs_client

        query_service = WFSQueryService(
            wfs_client=wfs_client,
            default_max_features=config.max_output,
            default_page_size=100,
            spatial_predicate=config.wfs_spatial_predicate,
            page_vertex_target=config.page_vertex_target,
            max_page_bytes=config.max_page_bytes,
        )
        app.state.query_service = query_service

        registered = tool_manager.register_tools(
            app=app,
            service_metadata=service_metadata,
            query_service=query_service,
            storage=storage,
            mode=config.tool_mode,
        )
        # DQ: a usable toolset needs at least one queryable tool beyond the
        # always-registered GetLayerInfo. registered == 1 means every per-layer
        # registration failed despite a non-empty discovery — a degenerate,
        # tool-less server we must not bring up healthy. (Search mode always
        # registers GetFeatures + ListLayers + GetLayerInfo, so this can't
        # false-trip there.)
        if registered <= 1:
            raise WFSDiscoveryError(
                f"WFS discovery registered no queryable tools for "
                f"{config.wfs_url} (only GetLayerInfo); failing startup"
            )

        logger.info(
            f"OGC MCP Server ready with {len(service_metadata.layers)} layers "
            f"and {registered} tools"
        )

        logger.info("Startup complete")

        yield {}

        # Teardown - stack handles cleanup, tracing flushes last
        logger.info("Shutting down OGC MCP Server...")


app = FangornMCP(
    name=config.server_name,
    instructions=config.instructions,
    config=config,
    lifespan=lifespan,
)
