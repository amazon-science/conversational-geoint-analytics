"""KServe MCP application instance and tool scope.

Same pattern as mlops/app.py — holds the FangornMCP instance, lifespan,
context builder, and tool_scope. Tool files import from here.
"""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from mcp.server.fastmcp import Context

from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import FangornMCP, WorkerContext, create_tool_scope
from fangorn.heartwood.observability import shutdown_tracing
from fangorn.roots.mlops.kserve.clients.kserve import KServeInferenceClient
from fangorn.roots.mlops.kserve.config import KServeConfig
from fangorn.roots.mlops.kserve.context import KserveToolContext

config = KServeConfig()
logger.debug(f"Loaded config: server={config.server_name}, bucket={config.s3_bucket}")


@asynccontextmanager
async def lifespan(app: FangornMCP) -> AsyncIterator[dict]:
    async with AsyncExitStack() as stack:
        stack.callback(shutdown_tracing)
        stack.enter_context(logger.contextualize(logger_name=app.config.server_name))

        logger.info("Starting Roots KServe inspection server...")

        kserve_client = KServeInferenceClient(
            namespace=config.namespace,
            request_timeout=config.request_timeout,
        )
        app.state.kserve_client = kserve_client
        stack.push_async_callback(kserve_client.close)

        logger.info("Roots KServe inspection server ready")
        yield {}
        logger.info("Shutting down Roots KServe inspection server...")


app = FangornMCP(
    name=config.server_name,
    instructions=config.instructions,
    config=config,
    lifespan=lifespan,
)


def _build_context(ctx: Context, worker: WorkerContext) -> KserveToolContext:
    return KserveToolContext(
        ctx=ctx,
        worker=worker,
        kserve=app.state.kserve_client,
    )


tool_scope = create_tool_scope(_build_context, require_tool_call_meta=False)
