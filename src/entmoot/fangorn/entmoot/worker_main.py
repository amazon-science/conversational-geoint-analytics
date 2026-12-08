"""Worker process entry point for Valkey Stream-based agent execution.

Starts a WorkerLoop that consumes from the entmoot:jobs Valkey Stream.
Designed to run as a separate Deployment alongside the API pods.

Uses AsyncExitStack LIFO pattern for proper resource cleanup.
"""

import asyncio
import importlib
import os
import signal
import sys
import time
from contextlib import AsyncExitStack

import httpx

from fangorn.entmoot.application.agent_context import AgentContextService
from fangorn.entmoot.application.context_blocks import ContextBlockService
from fangorn.entmoot.application.skills import SkillService
from fangorn.entmoot.application.tool_policy import ToolPolicyEnforcer
from fangorn.entmoot.application.worker import WorkerLoop
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.models.tool_controls import ToolRateLimitDefaults
from fangorn.entmoot.infrastructure.clients import ClientPool, ValkeyClient, XylemClient
from fangorn.entmoot.infrastructure.clients.tool_call_counter import (
    ValkeyToolCallCounter,
)
from fangorn.entmoot.infrastructure.persistence.offload_store import (
    PostgresOffloadStorage,
)
from fangorn.entmoot.infrastructure.persistence.postgres_alerts import (
    PostgresAlertStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_context_blocks import (
    PostgresContextBlockStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_llm_settings import (
    PostgresLLMSettingsStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_scripts import (
    PostgresScriptStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_skills import (
    PostgresSkillStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_store import PostgresAgentStore
from fangorn.entmoot.infrastructure.persistence.postgres_tool_settings import (
    PostgresToolSettingsStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_workspace_skills import (
    PostgresWorkspaceSkillStore,
)
from fangorn.entmoot.infrastructure.persistence.session_store import (
    PostgresSessionStore,
)
from fangorn.entmoot.infrastructure.sandbox.sdk_registry import ALL_SCOPES
from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.db import build_pool
from fangorn.heartwood.logging import logger
from fangorn.heartwood.observability import (
    configure_tracing,
    instrument_http_clients,
    shutdown_tracing,
)
from fangorn.warden.client import WardenClient


async def run_worker() -> None:
    """Initialize resources and run the worker loop."""
    config = EntmootConfig()
    consumer_name = f"worker-{os.environ.get('HOSTNAME', os.getpid())}"

    async with AsyncExitStack() as stack:
        stack.callback(shutdown_tracing)
        stack.enter_context(logger.contextualize(logger_name="entmoot-worker"))

        valkey_client = ValkeyClient(
            url=config.valkey_url,
            prefix=config.valkey_prefix,
            pool_size=config.valkey_pool_size,
            socket_timeout=config.valkey_socket_timeout,
        )
        await valkey_client.initialize()
        stack.push_async_callback(valkey_client.close)

        # One pool for the whole process, shared by every store below (same
        # DSN, role and schema). Registered before the stores and the worker
        # loop, so it closes after everything that could still use it. Sized
        # from worker_concurrency, since that many jobs share it at once.
        pool = await build_pool(
            config.postgres_dsn.get_secret_value(),
            search_path="entmoot",
            min_size=config.db_pool_min_size,
            max_size=config.worker_db_pool_size,
            iam_auth=config.db_iam_auth,
            region=config.db_region,
            application_name="entmoot-worker",
        )
        stack.push_async_callback(pool.close)

        store = PostgresAgentStore(pool=pool)

        llm_settings_store = PostgresLLMSettingsStore(pool=pool)

        session_store = PostgresSessionStore(pool=pool)
        await session_store.initialize()

        # Durable backing for context-offloaded payloads (large tool results)
        # so offload references survive worker restarts and resolve across
        # worker replicas — chat is stateless per-turn and turns routinely
        # land on different workers.
        offload_storage = PostgresOffloadStorage(pool=pool)
        await offload_storage.initialize()

        # Scripts and the monitors their runs declare. Both live in this
        # service's schema, so a script job reads its own row and stamps its own
        # run telemetry instead of paying an HTTP hop to xylem per run.
        script_store = PostgresScriptStore(pool=pool)

        alert_store = PostgresAlertStore(pool=pool)

        agent_context = AgentContextService(
            SkillService(
                PostgresSkillStore(
                    pool=pool,
                ),
                workspace_store=PostgresWorkspaceSkillStore(pool=pool),
                known_scopes=ALL_SCOPES,
                description_max_chars=config.skill_description_max_chars,
                instructions_max_chars=config.skill_instructions_max_chars,
                workspace_skills_max=config.workspace_skills_max,
            ),
            ContextBlockService(
                PostgresContextBlockStore(
                    pool=pool,
                ),
                max_chars=config.context_max_chars,
            ),
        )

        tool_rate_defaults = ToolRateLimitDefaults(
            tool=config.tool_rate_limit_default_per_minute,
            server=config.server_rate_limit_default_per_minute,
        )
        tool_policy = ToolPolicyEnforcer(
            PostgresToolSettingsStore(pool=pool, defaults=tool_rate_defaults),
            ValkeyToolCallCounter(valkey_client),
            defaults=tool_rate_defaults,
        )

        client_pool = ClientPool(config)
        await client_pool.initialize()
        stack.push_async_callback(client_pool.close)

        xylem = XylemClient(
            base_url=config.xylem_url,
            http_client=client_pool.http_client,
            tool_invocation_timeout=config.tool_invocation_timeout,
        )

        # Warden HTTP client for scheduled-run auth resolution (calling
        # /executions/scheduled with the worker's service token to mint a token
        # for the schedule's owner from that owner's live membership).
        warden_http = httpx.AsyncClient(
            base_url=config.warden_url,
            timeout=TIMEOUTS.internal_standard,
        )
        stack.push_async_callback(warden_http.aclose)

        # WardenClient for acquiring the worker's own service token via the
        # pod's ServiceAccount (TokenReview) — no IdP client secret needed.
        warden_client = WardenClient(base_url=config.warden_url)
        stack.push_async_callback(warden_client.close)

        worker = WorkerLoop(
            valkey_client=valkey_client,
            agent_store=store,
            xylem_client=xylem,
            config=config,
            consumer_name=consumer_name,
            session_store=session_store,
            warden_http=warden_http,
            warden_client=warden_client,
            offload_storage=offload_storage,
            script_store=script_store,
            alert_store=alert_store,
            llm_settings_store=llm_settings_store,
            agent_context=agent_context,
            tool_policy=tool_policy,
        )

        stack.push_async_callback(worker.aclose)

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, worker.request_shutdown)

        logger.info(f"Starting worker {consumer_name}")
        await worker.start()


def _preload_sandbox_modules() -> None:
    """Warm the heavy sandbox libraries once, at worker startup.

    ``execute_python`` builds its namespace by importing the allowed modules
    (numpy/pandas/sklearn/shapely/geopandas — heavy C-extension imports). Cold, that's ~4s, and it was being paid on
    the FIRST chat turn a fresh worker handled (profiled: 3.9s on turn 1, then
    ~1ms once cached in ``sys.modules``). Importing them here moves that cost to
    pod startup so no user turn eats it. Best-effort: a missing optional module
    must not stop the worker from starting.
    """
    modules = ["numpy", "pandas", "sklearn", "shapely", "geopandas"]
    _t = time.monotonic()
    for name in modules:
        try:
            # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import
            importlib.import_module(name)
        except ImportError:
            logger.warning(f"Sandbox preload: {name} not available")
    logger.info(
        "Preloaded sandbox modules",
        modules=modules,
        ms=int((time.monotonic() - _t) * 1000),
    )


def main() -> None:
    """Entry point for the worker process."""
    configure_tracing()
    instrument_http_clients()

    logger.info("Starting entmoot-worker")
    _preload_sandbox_modules()

    try:
        asyncio.run(run_worker())
    except KeyboardInterrupt:
        pass

    sys.exit(0)


if __name__ == "__main__":
    main()
