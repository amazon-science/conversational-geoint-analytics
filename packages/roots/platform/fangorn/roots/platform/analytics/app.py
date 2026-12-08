"""Analytics MCP application instance and tool scope.

Holds the FangornMCP instance, lifespan, context builder, and tool_scope.
Tool files import from here.
"""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from mcp.server.fastmcp import Context

from fangorn.heartwood.duckdb import AsyncDuckDBPool
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import FangornMCP, WorkerContext, create_tool_scope
from fangorn.heartwood.observability import shutdown_tracing
from fangorn.roots.core import StorageFactory
from fangorn.roots.platform.analytics.config import AnalyticsWorkerConfig
from fangorn.roots.platform.analytics.context import AnalyticsToolContext
from fangorn.roots.platform.analytics.services import InspectionService, QueryService

config = AnalyticsWorkerConfig()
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

        logger.info("Starting Roots Analytics worker...")

        duckdb_pool = AsyncDuckDBPool(
            memory_limit_gb=config.duckdb_memory_limit_gb,
            pool_size=config.duckdb_pool_size,
            thread_limit=config.duckdb_thread_limit,
            s3_region=config.duckdb_s3_region,
            s3_endpoint=config.duckdb_s3_endpoint,
            s3_use_ssl=config.duckdb_s3_use_ssl,
            s3_ca_cert_file=config.ca_bundle_path,
        )
        app.state.duckdb_pool = duckdb_pool
        stack.push_async_callback(duckdb_pool.shutdown)

        query_service = QueryService(pool=duckdb_pool)
        app.state.query_service = query_service

        inspection_service = InspectionService(
            pool=duckdb_pool,
            top_values_max_distinct=config.summarize_top_values_max_distinct,
            top_values_limit=config.summarize_top_values_limit,
        )
        app.state.inspection_service = inspection_service

        storage = StorageFactory.from_config(
            config, source_name="roots-platform-analytics"
        )
        app.state.storage = storage

        logger.info("Roots Analytics worker ready")
        yield {}

        logger.info("Shutting down Roots Analytics worker...")


app = FangornMCP(
    name=config.server_name,
    instructions=config.instructions,
    config=config,
    lifespan=lifespan,
)


def _build_context(ctx: Context, worker: WorkerContext) -> AnalyticsToolContext:
    return AnalyticsToolContext(
        ctx=ctx,
        worker=worker,
        query_service=app.state.query_service,
        inspection_service=app.state.inspection_service,
        storage=app.state.storage,
        config=config,
    )


tool_scope = create_tool_scope(_build_context, require_tool_call_meta=False)
