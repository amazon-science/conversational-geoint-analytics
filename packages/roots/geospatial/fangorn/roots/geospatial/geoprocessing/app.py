"""Geospatial MCP application instance and tool scope.

Same pattern as esri/app.py — holds the FangornMCP instance, lifespan,
context builder, and tool_scope. Tool files import from here.
"""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from mcp.server.fastmcp import Context

from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import FangornMCP, WorkerContext, create_tool_scope
from fangorn.heartwood.observability import shutdown_tracing
from fangorn.roots.core import DocumentStorage, StorageFactory
from fangorn.roots.geospatial.geoprocessing.config import GeospatialWorkerConfig
from fangorn.roots.geospatial.geoprocessing.context import GeospatialToolContext
from fangorn.roots.geospatial.geoprocessing.services.compute import GeospatialCompute

config = GeospatialWorkerConfig()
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

        logger.info("Starting Roots Geospatial worker...")

        storage = StorageFactory.from_config(
            config, source_name="roots-geospatial-geoprocessing"
        )
        app.state.storage = storage

        compute = GeospatialCompute(memory_limit=config.duckdb_memory_limit)
        app.state.compute = compute

        # Rendered imagery (SVG) is an UNSTRUCTURED workspace object,
        # so it needs the document seam rather than the parquet dataset one.
        app.state.documents = DocumentStorage(
            bucket=config.s3_bucket,
            prefix=config.s3_prefix,
            source_name="roots-geospatial-geoprocessing",
        )

        logger.info("Roots Geospatial worker ready")
        yield {}

        # Teardown - stack handles cleanup, tracing flushes last
        logger.info("Shutting down Roots Geospatial worker...")


app = FangornMCP(
    name=config.server_name,
    instructions=config.instructions,
    config=config,
    lifespan=lifespan,
)


def _build_context(ctx: Context, worker: WorkerContext) -> GeospatialToolContext:
    return GeospatialToolContext(
        ctx=ctx,
        worker=worker,
        storage=app.state.storage,
        documents=app.state.documents,
        compute=app.state.compute,
        config=config,
    )


tool_scope = create_tool_scope(_build_context)
