"""Location MCP application instance and tool scope.

Same pattern as esri/app.py — holds the FangornMCP instance, lifespan,
context builder, and tool_scope. Tool files import from here.
"""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from mcp.server.fastmcp import Context

from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import FangornMCP, WorkerContext, create_tool_scope
from fangorn.heartwood.observability import shutdown_tracing
from fangorn.roots.core import StorageFactory
from fangorn.roots.geospatial.location.clients import LocationClient
from fangorn.roots.geospatial.location.config import LocationWorkerConfig
from fangorn.roots.geospatial.location.context import LocationToolContext

config = LocationWorkerConfig()
logger.debug(f"Loaded config: server={config.server_name}, bucket={config.s3_bucket}")


@asynccontextmanager
async def lifespan(app: FangornMCP) -> AsyncIterator[dict]:
    """Server lifespan for startup/shutdown.

    Uses AsyncExitStack for resource cleanup with tracing callback registered
    first (runs last due to LIFO) to ensure spans from cleanup are captured.
    """
    async with AsyncExitStack() as stack:
        stack.callback(shutdown_tracing)
        stack.enter_context(logger.contextualize(logger_name=app.config.server_name))

        logger.info("Starting Roots Location worker...")

        try:
            location_client = LocationClient(region=config.aws_region)
            app.state.location_client = location_client
        except Exception as e:
            logger.error(f"Failed to initialize LocationClient: {e}")
            app.state.location_client = None

        storage = StorageFactory.from_config(
            config, source_name="roots-geospatial-location"
        )
        app.state.storage = storage

        logger.info("Roots Location worker ready")
        yield {}

        # Teardown - stack handles cleanup, tracing flushes last
        logger.info("Shutting down Roots Location worker...")


app = FangornMCP(
    name=config.server_name,
    instructions=config.instructions,
    config=config,
    lifespan=lifespan,
)


def _build_context(ctx: Context, worker: WorkerContext) -> LocationToolContext:
    return LocationToolContext(
        ctx=ctx,
        worker=worker,
        location=app.state.location_client,
        storage=app.state.storage,
        config=config,
    )


tool_scope = create_tool_scope(_build_context)
