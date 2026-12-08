"""Capabilities MCP application instance and tool scope.

Same pattern as mlops/app.py — holds the FangornMCP instance, lifespan,
context builder, and tool_scope. Tool files import from here. The
dynamic tool machinery (_dynamic.py) also imports ``app`` from here
to install capability tools into the tool manager at runtime.
"""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import timedelta

from mcp.server.fastmcp import Context

from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import FangornMCP, WorkerContext, create_tool_scope
from fangorn.heartwood.observability import shutdown_tracing
from fangorn.roots.mlops.capabilities._dynamic import rebuild_tools_from_store
from fangorn.roots.mlops.capabilities.clients import (
    KServeEndpointVerifier,
    KServePredictClient,
    XylemRefreshClient,
)
from fangorn.roots.mlops.capabilities.config import CapabilitiesConfig
from fangorn.roots.mlops.capabilities.context import CapabilitiesToolContext
from fangorn.roots.mlops.capabilities.endpoint_reaper import EndpointReaper
from fangorn.roots.mlops.capabilities.store import CapabilitiesStore

config = CapabilitiesConfig()
logger.debug(
    f"Loaded config: server={config.server_name}, namespace={config.kserve_namespace}"
)


def build_xylem_refresh_client(cfg: CapabilitiesConfig) -> XylemRefreshClient:
    """Construct the Xylem refresh client, threading the retry knobs from config.

    A module-level factory (not inline in ``lifespan``) so the config->client
    wiring is unit-testable without standing up the lifespan and its Postgres
    dependency.
    """
    return XylemRefreshClient(
        base_url=cfg.xylem_url,
        max_attempts=cfg.xylem_refresh_max_attempts,
        backoff_seconds=cfg.xylem_refresh_backoff_seconds,
        deadline_seconds=cfg.xylem_refresh_deadline_seconds,
    )


def build_endpoint_reaper(
    cfg: CapabilitiesConfig,
    store: CapabilitiesStore,
    verifier: KServeEndpointVerifier,
) -> EndpointReaper:
    """Construct the endpoint reaper from config, testable without the lifespan."""
    return EndpointReaper(
        store,
        verifier,
        interval_s=cfg.reaper_interval_seconds,
        unhealthy_after=timedelta(minutes=cfg.reaper_unhealthy_after_minutes),
        unused_after=timedelta(hours=cfg.reaper_unused_after_hours),
        drain=timedelta(seconds=cfg.publish_drain_seconds),
    )


@asynccontextmanager
async def lifespan(app: FangornMCP) -> AsyncIterator[dict]:
    async with AsyncExitStack() as stack:
        stack.callback(shutdown_tracing)
        stack.enter_context(logger.contextualize(logger_name=app.config.server_name))

        logger.info("Starting roots-mlops-capabilities worker...")

        # The dataset read boundary is only enforceable with a bucket. Say so
        # at startup: without this, a missing bucket is visible only as
        # dataset-reference capabilities refusing every call at invoke time.
        if not config.s3_bucket:
            logger.warning(
                "No s3_bucket configured — the workspace data boundary cannot "
                "be computed, so dataset-reference capability invocations will "
                "be REFUSED. Set ROOTS_CAPABILITIES_S3_BUCKET.",
                data_prefix=config.data_prefix,
            )

        store = CapabilitiesStore(
            dsn=config.postgres_dsn.get_secret_value(),
            iam_auth=config.db_iam_auth,
            region=config.db_region,
        )
        await store.initialize()
        stack.push_async_callback(store.close)
        app.state.store = store

        predict = KServePredictClient(
            namespace=config.kserve_namespace,
            timeout=config.predict_timeout,
        )
        stack.push_async_callback(predict.close)
        app.state.predict = predict

        verifier = KServeEndpointVerifier(namespace=config.kserve_namespace)
        stack.push_async_callback(verifier.close)
        app.state.verifier = verifier

        xylem = build_xylem_refresh_client(config)
        stack.push_async_callback(xylem.close)
        app.state.xylem_refresh = xylem

        await rebuild_tools_from_store(app, store, predict, verifier)

        if config.reaper_enabled:
            reaper = build_endpoint_reaper(config, store, verifier)
            reaper.start()
            stack.push_async_callback(reaper.stop)

        logger.info("roots-mlops-capabilities worker ready")
        yield {}

        logger.info("Shutting down roots-mlops-capabilities worker...")


app = FangornMCP(
    name=config.server_name,
    instructions=config.instructions,
    config=config,
    lifespan=lifespan,
)


def _build_context(ctx: Context, worker: WorkerContext) -> CapabilitiesToolContext:
    return CapabilitiesToolContext(
        ctx=ctx,
        worker=worker,
        store=app.state.store,
        predict=app.state.predict,
        verifier=app.state.verifier,
        xylem_refresh=app.state.xylem_refresh,
    )


tool_scope = create_tool_scope(_build_context)
