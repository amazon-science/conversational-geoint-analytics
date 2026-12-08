"""Main FastAPI application for Entmoot agent orchestration service.

Entmoot manages agent definitions and executes agent invocations.
Agent definitions are stored in PostgreSQL. Execution coordination
state is stored in Valkey. Async execution is handled by worker pods
consuming from Valkey Streams.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager, suppress

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from fangorn.entmoot.api.routes import (
    admin_context_blocks,
    admin_llm,
    admin_skills,
    admin_system_prompt,
    admin_tools,
    agents,
    alerts,
    capabilities,
    chat,
    execute,
    health,
    history,
    scripts,
    streaming_contract,
    workspace,
    workspace_skills,
)
from fangorn.entmoot.application.context_blocks import ContextBlockService
from fangorn.entmoot.application.skills import SkillService, shipped_skill_documents
from fangorn.entmoot.application.system_prompt import SystemPromptService
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.constants import KEEP_ALIVE_TIMEOUT_S
from fangorn.entmoot.domain.models.tool_controls import ToolRateLimitDefaults
from fangorn.entmoot.infrastructure.clients import ClientPool, ValkeyClient, XylemClient
from fangorn.entmoot.infrastructure.llm.aws import DiscoveryScope
from fangorn.entmoot.infrastructure.llm.catalog import ModelCatalogService
from fangorn.entmoot.infrastructure.llm.model_factory import (
    LLMModelFactory,
    create_provider_adapters,
)
from fangorn.entmoot.infrastructure.llm.registry import ModelRegistry
from fangorn.entmoot.infrastructure.persistence.postgres_alerts import (
    PostgresAlertStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_context_blocks import (
    PostgresContextBlockStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_llm_settings import (
    PostgresLLMSettingsStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_model_catalog import (
    PostgresModelCatalogStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_scripts import (
    PostgresScriptStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_skills import (
    PostgresSkillStore,
)
from fangorn.entmoot.infrastructure.persistence.postgres_store import PostgresAgentStore
from fangorn.entmoot.infrastructure.persistence.postgres_system_prompts import (
    PostgresSystemPromptStore,
)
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
from fangorn.entmoot.templates.seeder import seed_system_templates
from fangorn.heartwood.config import (
    CORS_ALLOWED_HEADERS,
    CORS_ALLOWED_METHODS,
    get_cors_origins,
)
from fangorn.heartwood.db import build_pool
from fangorn.heartwood.gateway_docs import register_gateway_docs
from fangorn.heartwood.logging import logger
from fangorn.heartwood.observability import (
    configure_tracing,
    instrument_fastapi,
    instrument_http_clients,
    shutdown_tracing,
)
from fangorn.warden.client import WardenClient, install_warden_auth

# Gateway route prefix for this service (see
# packages/infrastructure/helm/gateway/templates/httproutes.yaml). Envoy
# strips it before the request reaches the app, so it must only ever appear
# in *rendered* docs/spec URLs — never in a route path.
_GATEWAY_PREFIX = "/entmoot"

# Paths served WITHOUT the Warden AuthMiddleware. Pinned by
# tests/api/test_auth_perimeter.py so a new exclusion cannot be added silently —
# any change here must be a deliberate edit reviewed against that expected set.
# docs/openapi/redoc stay excluded here and are authenticated at the gateway via
# ext_authz (see the note near add_middleware below).
AUTH_EXCLUDE_PATHS = [
    "/health",
    "/ready",
    "/docs",
    "/openapi.json",
    "/redoc",
]


async def _cancel_model_catalog_refresh(app: FastAPI) -> None:
    """Cancel and join an in-flight admin-triggered discovery refresh."""
    task = getattr(app.state, "model_catalog_refresh_task", None)
    if task is None:
        return
    if not task.done():
        task.cancel()
    with suppress(asyncio.CancelledError):
        await task


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Lifespan context manager for Entmoot service.

    Initializes shared resources:
    - One asyncpg pool shared by every Postgres store
    - PostgresAgentStore: Agent definitions (application data)
    - ValkeyClient: Execution coordination, job queue, agent memory
    - ClientPool, XylemClient: Execution infrastructure
    - WardenClient: Authorization
    """
    async with AsyncExitStack() as stack:
        stack.callback(shutdown_tracing)
        stack.enter_context(logger.contextualize(logger_name="entmoot"))

        config = EntmootConfig()
        app.state.config = config

        client_pool = ClientPool(config)
        await client_pool.initialize()
        app.state.client_pool = client_pool
        stack.push_async_callback(client_pool.close)

        # One pool for the whole process, shared by every store below: same
        # DSN, role and schema, so per-store pools only multiplied RDS Proxy
        # connections. Registered before anything that uses it, so it closes
        # after them (LIFO) — including the catalog-refresh cancel below.
        pool = await build_pool(
            config.postgres_dsn.get_secret_value(),
            search_path="entmoot",
            min_size=config.db_pool_min_size,
            max_size=config.db_pool_size,
            iam_auth=config.db_iam_auth,
            region=config.db_region,
            application_name="entmoot-api",
        )
        stack.push_async_callback(pool.close)

        store = PostgresAgentStore(pool=pool)
        app.state.agent_store = store

        session_store = PostgresSessionStore(pool=pool)
        await session_store.initialize()
        app.state.session_store = session_store

        # Scripts (plans-as-code) and the monitors their runs declare. Both are
        # execution state, so they live here rather than behind an HTTP hop.
        script_store = PostgresScriptStore(pool=pool)
        app.state.script_store = script_store

        alert_store = PostgresAlertStore(pool=pool)
        app.state.alert_store = alert_store

        # Platform LLM routing policy (singleton, revisioned) + its audit
        # history. The policy is not seeded at startup: a fresh install is
        # unconfigured (revision 0) until a platform admin stores one via
        # PUT /admin/llm/settings — deployment bootstrap uses
        # configure-llm-policy.sh against that same API.
        llm_settings_store = PostgresLLMSettingsStore(pool=pool)
        app.state.llm_settings_store = llm_settings_store

        app.state.tool_settings_store = PostgresToolSettingsStore(
            pool=pool,
            defaults=ToolRateLimitDefaults(
                tool=config.tool_rate_limit_default_per_minute,
                server=config.server_rate_limit_default_per_minute,
            ),
        )
        app.state.skill_service = SkillService(
            PostgresSkillStore(
                pool=pool,
            ),
            workspace_store=PostgresWorkspaceSkillStore(pool=pool),
            known_scopes=ALL_SCOPES,
            description_max_chars=config.skill_description_max_chars,
            instructions_max_chars=config.skill_instructions_max_chars,
            workspace_skills_max=config.workspace_skills_max,
        )
        app.state.context_block_service = ContextBlockService(
            PostgresContextBlockStore(
                pool=pool,
            ),
            max_chars=config.context_max_chars,
        )
        app.state.system_prompt_service = SystemPromptService(
            PostgresSystemPromptStore(
                pool=pool,
            ),
            max_chars=config.system_prompt_max_chars,
        )

        # Discovered model catalog: durable snapshot store, the discovery service
        # over the provider adapters, and the registry that turns a selection into
        # a Strands definition. Discovery remains lazy and independent of policy
        # persistence.
        model_catalog_store = PostgresModelCatalogStore(pool=pool)
        app.state.model_catalog_store = model_catalog_store

        # Discovery scope is a runtime posture, not deploy config: the baseline
        # is the DiscoveryScope default, and an admin widens one refresh past it
        # (POST /admin/llm/models/refresh?region_scope=all-regions).
        default_scope = DiscoveryScope()
        default_adapters = create_provider_adapters(
            config=config, scope=default_scope, settings_store=llm_settings_store
        )
        model_catalog_service = ModelCatalogService(
            adapters=default_adapters,
            store=model_catalog_store,
            default_region=config.aws_region,
            region_scope=default_scope.region_scope,
            cache_freshness_seconds=config.catalog_cache_freshness_seconds,
            verify_lock_timeout_seconds=config.catalog_verify_lock_timeout_seconds,
            adapter_factory=lambda scope: create_provider_adapters(
                config=config,
                scope=DiscoveryScope(region_scope=scope),
                settings_store=llm_settings_store,
            ),
        )
        app.state.model_catalog_service = model_catalog_service

        # Reuse default_adapters rather than building a second set: the factory
        # and the catalog service must warn from (and eventually act on) the
        # same adapter instances, not two independently constructed ones.
        llm_model_factory = LLMModelFactory(config, adapters=default_adapters)
        llm_model_factory.log_startup_warnings()
        stack.push_async_callback(llm_model_factory.aclose)

        model_registry = ModelRegistry(
            catalog=model_catalog_service,
            factory=llm_model_factory,
        )
        app.state.model_registry = model_registry

        # Discovery is admin-triggered (POST /admin/llm/models/refresh), never
        # run at startup — provider latency or failure cannot touch readiness.
        # The route parks its task here; cancel it before the pool closes.
        app.state.model_catalog_refresh_task = None
        stack.push_async_callback(_cancel_model_catalog_refresh, app)

        valkey_client = ValkeyClient(
            url=config.valkey_url,
            prefix=config.valkey_prefix,
            pool_size=config.valkey_pool_size,
            socket_timeout=config.valkey_socket_timeout,
        )
        await valkey_client.initialize()
        app.state.valkey_client = valkey_client
        stack.push_async_callback(valkey_client.close)

        xylem = XylemClient(
            base_url=config.xylem_url,
            http_client=client_pool.http_client,
            tool_invocation_timeout=config.tool_invocation_timeout,
        )
        app.state.xylem_client = xylem

        warden = WardenClient(base_url=config.warden_url)
        app.state.warden_client = warden
        stack.push_async_callback(warden.close)

        # Built-in skills ship with this image, so every rollout converges them.
        # A failure fails startup: the rollout stalls on the old pods instead
        # of serving chats without the platform playbooks.
        await app.state.skill_service.seed_builtins(shipped_skill_documents())

        # Seed system agent templates (Treebeard — platform guide/discovery).
        try:
            seeded = await seed_system_templates(store)
            if seeded > 0:
                logger.info(f"Seeded {seeded} system agent template(s)")
        except Exception as e:
            logger.warning(f"Failed to seed system templates: {e}")

        logger.info(
            f"Entmoot starting ("
            f"xylem={config.xylem_url}, warden={config.warden_url}, "
            f"valkey={config.valkey_url}, postgres=configured)"
        )

        logger.info("Entmoot service ready")
        yield

        # Teardown - stack handles cleanup, tracing flushes last
        logger.info("Entmoot service shutting down")


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    configure_tracing()
    instrument_http_clients()

    app = FastAPI(
        title="Entmoot Agent Orchestration Service",
        description=(
            "Agent orchestration service for the Fangorn platform. "
            "Manages agent definitions, executes invocations, and "
            "records execution history."
        ),
        version="0.1.0",
        lifespan=lifespan,
        # The app is reached through the gateway at /entmoot/*, which strips
        # the prefix before the request arrives. The default docs routes emit
        # root-relative URLs ("/openapi.json"), which the browser resolves
        # against the gateway origin and lands on the UI catch-all — so the
        # default /docs and /redoc are disabled and re-registered below with
        # gateway-prefixed spec URLs. `servers` makes Swagger "Try it out"
        # (and any spec consumer) target /entmoot/* through the gateway.
        # NOTE: FastAPI's root_path is deliberately NOT used — starlette
        # Mounts fold root_path into child scopes, which 404s mounted
        # sub-apps whose incoming paths never carry the prefix.
        servers=[{"url": _GATEWAY_PREFIX, "description": "Via Fangorn gateway"}],
        docs_url=None,
        redoc_url=None,
    )

    instrument_fastapi(app)

    install_warden_auth(app, exclude_paths=AUTH_EXCLUDE_PATHS)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=get_cors_origins(),
        allow_credentials=True,
        allow_methods=CORS_ALLOWED_METHODS,
        allow_headers=CORS_ALLOWED_HEADERS,
    )

    app.include_router(health.router, tags=["health"])
    app.include_router(agents.router, prefix="/api/v1", tags=["agents"])
    app.include_router(history.router, prefix="/api/v1", tags=["history"])
    app.include_router(chat.router, prefix="/api/v1", tags=["chat"])
    app.include_router(execute.router, prefix="/api/v1")
    app.include_router(workspace.router, prefix="/api/v1")
    app.include_router(streaming_contract.router, prefix="/api/v1")
    app.include_router(scripts.router, prefix="/api/v1", tags=["scripts"])
    app.include_router(alerts.router, prefix="/api/v1", tags=["alerts"])
    app.include_router(workspace_skills.router, prefix="/api/v1", tags=["skills"])
    app.include_router(capabilities.router, prefix="/api/v1")
    app.include_router(admin_llm.router, prefix="/api/v1", tags=["admin"])
    app.include_router(admin_tools.router, prefix="/api/v1", tags=["admin"])
    app.include_router(admin_skills.router, prefix="/api/v1", tags=["admin"])
    app.include_router(admin_context_blocks.router, prefix="/api/v1", tags=["admin"])
    app.include_router(admin_system_prompt.router, prefix="/api/v1", tags=["admin"])

    # Docs stay on unprefixed paths (what Envoy delivers) and excluded from
    # AuthMiddleware (Bearer-only); the browser is authenticated at the gateway
    # by the fangorn-entmoot-docs SecurityPolicy (Warden ext_authz).
    register_gateway_docs(app, _GATEWAY_PREFIX)

    return app


def main():
    """Entry point for running the service."""
    config = EntmootConfig()

    uvicorn.run(
        "fangorn.entmoot.api.main:create_app",
        host=config.host,
        port=config.port,
        reload=config.debug,
        factory=True,
        timeout_keep_alive=KEEP_ALIVE_TIMEOUT_S,
    )


if __name__ == "__main__":
    main()
