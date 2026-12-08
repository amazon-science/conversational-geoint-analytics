"""Artifacts MCP application instance and tool scope.

Same pattern as kserve/app.py — holds the FangornMCP instance, lifespan,
context builder, and tool_scope. Tool files import from here.
"""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from mcp.server.fastmcp import Context

from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import FangornMCP, WorkerContext, create_tool_scope
from fangorn.heartwood.observability import shutdown_tracing
from fangorn.roots.core.storage import DocumentStorage
from fangorn.roots.platform.artifacts.config import ArtifactServerConfig
from fangorn.roots.platform.artifacts.context import ArtifactsToolContext
from fangorn.roots.platform.artifacts.xylem import XylemConnection

config = ArtifactServerConfig()
logger.debug(f"Loaded config: server={config.server_name}, bucket={config.s3_bucket}")


@asynccontextmanager
async def lifespan(app: FangornMCP) -> AsyncIterator[dict]:
    """Server lifespan for startup/shutdown."""
    async with AsyncExitStack() as stack:
        stack.callback(shutdown_tracing)
        stack.enter_context(logger.contextualize(logger_name=app.config.server_name))

        logger.info("Starting Roots Artifacts server...")

        storage = DocumentStorage(
            bucket=config.s3_bucket,
            prefix=config.s3_prefix,
            source_name="roots-platform-artifacts",
        )
        app.state.storage = storage

        xylem = XylemConnection.from_config(config)
        app.state.xylem = xylem
        stack.push_async_callback(xylem.aclose)

        logger.info("Roots Artifacts server ready")
        yield {}
        logger.info("Shutting down Roots Artifacts server...")


app = FangornMCP(
    name=config.server_name,
    instructions=config.instructions,
    config=config,
    lifespan=lifespan,
)


def _build_context(ctx: Context, worker: WorkerContext) -> ArtifactsToolContext:
    return ArtifactsToolContext(
        ctx=ctx,
        worker=worker,
        storage=app.state.storage,
        xylem=app.state.xylem,
        warden=getattr(app.state, "warden", None),
    )


tool_scope = create_tool_scope(_build_context)
