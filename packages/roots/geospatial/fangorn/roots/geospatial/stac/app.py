"""STAC MCP application instance and tool scope.

The ``FangornMCP`` app, its lifespan (which initialises the STAC HTTP
client, runs collection discovery, and registers dynamic per-collection
tools), the context builder, and the ``tool_scope`` context manager.
Tool files import ``app`` and ``tool_scope`` from here.
"""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from mcp.server.fastmcp import Context

from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import (
    FangornMCP,
    WorkerContext,
    create_tool_scope,
)
from fangorn.heartwood.observability import shutdown_tracing
from fangorn.roots.core.storage import StorageFactory
from fangorn.roots.geospatial.stac.clients.stac import StacClient
from fangorn.roots.geospatial.stac.config import StacConfig
from fangorn.roots.geospatial.stac.context import StacToolContext
from fangorn.roots.geospatial.stac.services.discovery import StacCatalogDiscovery
from fangorn.roots.geospatial.stac.services.tool_registration import (
    StacToolRegistrationManager,
)
from fangorn.roots.geospatial.stac.tools.download import register_download_tool
from fangorn.roots.geospatial.stac.tools.dynamic import register_collection_tool
from fangorn.roots.geospatial.stac.tools.vector_asset import register_vector_asset_tool

config = StacConfig()


@asynccontextmanager
async def lifespan(app: FangornMCP) -> AsyncIterator[dict]:
    """Server lifespan: initialise client, discover collections, register tools.

    Uses AsyncExitStack for resource cleanup with tracing callback registered
    first (runs last due to LIFO) to ensure spans from cleanup are captured.
    """
    async with AsyncExitStack() as stack:
        stack.callback(shutdown_tracing)
        stack.enter_context(logger.contextualize(logger_name=app.config.server_name))

        logger.info("Starting Roots STAC server...")

        try:
            cert = config.mtls_cert()
        except ValueError as exc:
            logger.error(f"TLS material invalid: {exc}")
            raise
        stac_client = StacClient(
            catalog_url=config.catalog_url,
            timeout=config.request_timeout,
            cert=cert,
        )
        stack.push_async_callback(stac_client.close)
        app.state.stac_client = stac_client

        # Initialize storage — Iceberg preferred for incremental writes
        storage = StorageFactory.from_config(
            config, source_name="roots-geospatial-stac"
        )
        if not storage.supports_incremental:
            logger.warning(
                "Iceberg not configured — falling back to Parquet storage. "
                "Dynamic collection tools will buffer all pages in memory."
            )
        app.state.storage = storage

        logger.info(f"STAC catalog: {config.catalog_url}")
        logger.info(f"Tool mode: {config.tool_mode}")

        # DownloadAsset is registered unconditionally, before the tool_mode
        # branch — the harvest capability exists regardless of how discovery
        # tools are exposed. Registered inside a branch it would be absent
        # from the default (per-collection) config.
        register_download_tool(app)
        register_vector_asset_tool(app)

        if config.tool_mode == "per-collection":
            tool_manager = StacToolRegistrationManager()
            app.state.tool_manager = tool_manager

            discovery = StacCatalogDiscovery(stac_client)

            try:
                collection_metadata_list = await discovery.discover_collections()

                if not collection_metadata_list:
                    logger.warning(
                        "No collections discovered. "
                        "Server will start with no query tools."
                    )
                else:
                    logger.info(
                        f"Discovered {len(collection_metadata_list)} collections, "
                        "generating dynamic tools..."
                    )

                    tool_registrations = tool_manager.create_tool_registration_list(
                        collection_metadata_list
                    )

                    for tool_metadata in tool_registrations:
                        register_collection_tool(
                            app, tool_metadata, tool_manager, stac_client, storage
                        )

                    summary = tool_manager.get_registration_summary()
                    logger.info(
                        f"Registered {summary['total_tools']} dynamic collection tools"
                    )
                    for entry in summary["collections"]:
                        logger.debug(
                            f"  - {entry['tool_name']}: "
                            f"{entry['collection_id']} "
                            f"({entry.get('title') or 'no title'})"
                        )

            except Exception as e:
                logger.error(f"Error during collection discovery: {e}")
                logger.warning(
                    "Server will start with no query tools due to discovery failure"
                )

        else:
            import importlib  # noqa: PLC0415

            importlib.import_module("fangorn.roots.geospatial.stac.tools.collections")
            importlib.import_module("fangorn.roots.geospatial.stac.tools.items")
            logger.info(
                "Registered static discovery tools "
                "(ListCollections, GetCollection, ListItems, GetItem)"
            )

        logger.info("Roots STAC server ready")
        yield {}
        logger.info("Shutting down Roots STAC server...")


app = FangornMCP(
    name=config.server_name,
    instructions=config.instructions,
    config=config,
    lifespan=lifespan,
)


def _build_context(ctx: Context, worker: WorkerContext) -> StacToolContext:
    return StacToolContext(
        ctx=ctx,
        worker=worker,
        stac=app.state.stac_client,
        storage=app.state.storage,
        config=config,
    )


tool_scope = create_tool_scope(_build_context)
