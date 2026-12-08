"""MLOps MCP application instance and tool scope.

This module holds the ``FangornMCP`` app, its lifespan (which initialises
clients), the context builder, and the ``tool_scope`` context manager.
Tool files import ``app`` and ``tool_scope`` from here — they never
import from ``server.py``, eliminating circular dependencies.

``server.py`` imports from here too (for ``create_app`` and ``main``),
and registers tool modules via a top-level import. The dependency graph
is a clean DAG::

    app.py ← server.py
    app.py ← tools/*.py
    tools/ ← server.py (registration side-effect)
"""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from mcp.server.fastmcp import Context

from fangorn.heartwood.aws import get_aws_session
from fangorn.heartwood.duckdb import AsyncDuckDBPool
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import FangornMCP, WorkerContext, create_tool_scope
from fangorn.heartwood.observability import shutdown_tracing
from fangorn.roots.core import StorageFactory
from fangorn.roots.mlops.training.clients.job_client import JobClient
from fangorn.roots.mlops.training.clients.kserve_client import KServeClient
from fangorn.roots.mlops.training.clients.mlflow_client import MLflowClient
from fangorn.roots.mlops.training.config import MLOpsConfig
from fangorn.roots.mlops.training.context import MlopsToolContext
from fangorn.roots.mlops.training.services.model_loader import ModelLoader

config = MLOpsConfig()
logger.debug(f"Loaded config: server={config.server_name}, bucket={config.s3_bucket}")


@asynccontextmanager
async def lifespan(app: FangornMCP) -> AsyncIterator[dict]:
    async with AsyncExitStack() as stack:
        stack.callback(shutdown_tracing)
        stack.enter_context(logger.contextualize(logger_name=app.config.server_name))

        logger.info("Starting Roots MLOps server...")

        mlflow_client = MLflowClient(tracking_uri=config.mlflow_tracking_uri)
        stack.push_async_callback(mlflow_client.close)
        app.state.mlflow_client = mlflow_client

        job_client = JobClient(
            namespace=config.training_namespace,
            sa_token_path=config.k8s_sa_token_path,
            ca_cert_path=config.k8s_ca_cert_path,
            api_url=config.k8s_api_url,
            local_proxy_url=config.k8s_local_proxy_url,
        )
        stack.push_async_callback(job_client.close)
        app.state.job_client = job_client

        kserve_client = KServeClient(
            namespace=config.kserve_namespace,
            default_runtime=config.kserve_default_runtime,
            image_pull_policy=config.predictor_image_pull_policy,
            min_replicas=config.predictor_min_replicas,
            release=config.release,
        )
        stack.push_async_callback(kserve_client.close)
        app.state.kserve_client = kserve_client

        app.state.s3_session = get_aws_session()

        # ScoreDataset scores a workspace dataset in process: a DuckDB pool
        # for the scoring query, storage to persist the result, and a cache
        # of loaded models.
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
        app.state.storage = StorageFactory.from_config(
            config, source_name="roots-mlops-training"
        )
        app.state.model_loader = ModelLoader(
            cache_ttl_s=config.model_cache_ttl_s,
            max_cache_entries=config.model_cache_max_entries,
        )

        env_from: list[dict] | None = None
        if config.training_aws_secret:
            env_from = [
                {
                    "secretRef": {
                        "name": config.training_aws_secret,
                        "optional": True,
                    }
                }
            ]
        app.state.env_from = env_from
        app.state.service_account = (
            config.training_service_account or "fangorn-platform"
        )

        logger.info("Roots MLOps server ready")
        yield {}
        logger.info("Shutting down Roots MLOps server...")


app = FangornMCP(
    name=config.server_name,
    instructions=config.instructions,
    config=config,
    lifespan=lifespan,
)


def _build_context(ctx: Context, worker: WorkerContext) -> MlopsToolContext:
    return MlopsToolContext(
        ctx=ctx,
        worker=worker,
        mlflow=app.state.mlflow_client,
        jobs=app.state.job_client,
        kserve=app.state.kserve_client,
        s3_session=app.state.s3_session,
        duckdb_pool=app.state.duckdb_pool,
        storage=app.state.storage,
        model_loader=app.state.model_loader,
        env_from=app.state.env_from,
        service_account=app.state.service_account,
    )


tool_scope = create_tool_scope(_build_context)
