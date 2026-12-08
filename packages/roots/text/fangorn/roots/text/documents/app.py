"""Text Analysis MCP application instance and tool scope.

Same pattern as location/app.py — holds the FangornMCP instance, lifespan,
context builder, and tool_scope. Tool files import from here.
"""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from mcp.server.fastmcp import Context

from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import FangornMCP, WorkerContext, create_tool_scope
from fangorn.heartwood.observability import shutdown_tracing
from fangorn.roots.core import StorageFactory
from fangorn.roots.text.documents.clients import TextractClient
from fangorn.roots.text.documents.config import TextAnalysisWorkerConfig
from fangorn.roots.text.documents.context import TextAnalysisToolContext

config = TextAnalysisWorkerConfig()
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

        logger.info("Starting Roots Text Analysis worker...")

        try:
            # Entered on the stack so the one long-lived Textract client is
            # released on shutdown; tools reuse its connection pool.
            app.state.textract_client = await stack.enter_async_context(
                TextractClient(
                    region=config.aws_region,
                    max_retries=config.aws_max_retries,
                    max_concurrent_analyses=config.analyze_concurrency,
                )
            )
        except Exception as e:
            logger.error(f"Failed to initialize TextractClient: {e}")
            app.state.textract_client = None

        storage = StorageFactory.from_config(config, source_name="roots-text-documents")
        app.state.storage = storage

        logger.info("Roots Text Analysis worker ready")
        yield {}

        # Teardown - stack handles cleanup, tracing flushes last
        logger.info("Shutting down Roots Text Analysis worker...")


app = FangornMCP(
    name=config.server_name,
    instructions=config.instructions,
    config=config,
    lifespan=lifespan,
)


def _build_context(ctx: Context, worker: WorkerContext) -> TextAnalysisToolContext:
    return TextAnalysisToolContext(
        ctx=ctx,
        worker=worker,
        textract=app.state.textract_client,
        storage=app.state.storage,
        config=config,
    )


tool_scope = create_tool_scope(_build_context)
