"""Spatial Analytics MCP application instance.

Holds the FangornMCP instance and lifespan. Tool files import ``app``
from here to register their ``@app.tool`` handlers.

Note: spatial_analytics tools use a local ``get_ctx()`` helper (in
``tools/_helpers.py``) rather than the shared ``tool_scope`` context
manager. It does the same thing (extract worker context, return storage)
inline rather than via an async-with block.
"""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fangorn.heartwood.duckdb import AsyncDuckDBPool
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import FangornMCP
from fangorn.heartwood.observability import shutdown_tracing
from fangorn.roots.core import StorageFactory
from fangorn.roots.geospatial.spatial_analytics.config import (
    SpatialAnalyticsWorkerConfig,
)
from fangorn.roots.geospatial.spatial_analytics.services.correlation import (
    CorrelationService,
)

config = SpatialAnalyticsWorkerConfig()


@asynccontextmanager
async def lifespan(app: FangornMCP) -> AsyncIterator[dict]:
    """Server lifespan for startup/shutdown."""
    async with AsyncExitStack() as stack:
        stack.callback(shutdown_tracing)
        stack.enter_context(logger.contextualize(logger_name=app.config.server_name))

        logger.info("Starting Roots Spatial Analytics worker...")

        storage = StorageFactory.from_config(
            config, source_name="roots-geospatial-spatial-analytics"
        )
        app.state.storage = storage
        app.state.config = config

        duckdb_pool = AsyncDuckDBPool(memory_limit_gb=config.duckdb_memory_limit_gb)
        stack.push_async_callback(duckdb_pool.shutdown)
        app.state.duckdb_pool = duckdb_pool
        app.state.correlation_service = CorrelationService(duckdb_pool=duckdb_pool)

        logger.info("Roots Spatial Analytics worker ready")
        yield {}
        logger.info("Shutting down Roots Spatial Analytics worker...")


app = FangornMCP(
    name=config.server_name,
    instructions=config.instructions,
    config=config,
    lifespan=lifespan,
)
