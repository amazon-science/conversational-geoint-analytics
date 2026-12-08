"""Main FastAPI application for Xylem datastore service.

This module implements the unified REST API providing MCP analytics, Gateway,
and REST datastore interfaces from a single service with shared resources.
"""

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from fangorn.heartwood.config import (
    CORS_ALLOWED_HEADERS,
    CORS_ALLOWED_METHODS,
    get_cors_origins,
)
from fangorn.heartwood.exceptions import ScopedStorageUnavailableError
from fangorn.heartwood.gateway_docs import register_gateway_docs
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import XylemServerConfig
from fangorn.heartwood.observability import (
    configure_tracing,
    instrument_fastapi,
    instrument_http_clients,
    shutdown_tracing,
)
from fangorn.warden.client import install_warden_auth
from fangorn.xylem.api.resources import XylemResources
from fangorn.xylem.api.rest.routes import datasets, gateway, health
from fangorn.xylem.api.rest.storage_errors import scoped_storage_unavailable_handler
from fangorn.xylem.domain.services.lineage import LineageService

# Gateway route prefix for this service (see
# packages/infrastructure/helm/gateway/templates/httproutes.yaml). Envoy
# strips it before the request reaches the app, so it must only ever appear
# in *rendered* docs/spec URLs — never in a route path.
_GATEWAY_PREFIX = "/xylem"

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
    "/mcp",  # MCP apps have their own auth middleware
    "/api/v1/datasets/mcp",
    "/api/v1/gateway/mcp",
]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Lifespan context manager using XylemResources.

    Uses AsyncExitStack for resource cleanup with tracing callback registered
    first (runs last due to LIFO) to ensure spans from cleanup are captured.
    Resources are shared between REST endpoints and MCP tools.
    """
    async with AsyncExitStack() as stack:
        stack.callback(shutdown_tracing)

        stack.enter_context(logger.contextualize(logger_name="xylem"))

        resources = await stack.enter_async_context(XylemResources())

        app.state.resources = resources

        app.state.xylem_config = resources.xylem_config
        app.state.duckdb_config = resources.duckdb_config
        app.state.duckdb_pool = resources.duckdb_pool
        app.state.query_service = resources.query_service
        app.state.metadata_store = resources.metadata_store
        app.state.datastore = resources.datastore
        app.state.download_service = resources.download_service
        app.state.upload_service = resources.upload_service
        app.state.gateway_service = resources.gateway_service
        app.state.warden = resources.warden_client
        app.state.lineage_service = LineageService(
            store=resources.lineage_store,
            metadata_store=resources.metadata_store,
        )

        resources.gateway_service.set_lineage_service(app.state.lineage_service)

        # fail_on_auth_error=True enforces zero-trust: reject unauthenticated
        # requests to every mounted MCP app.

        # Workspace MCP: built-in tools only (introspectable)
        logger.info("Mounting workspace MCP at /api/v1/datasets/mcp")
        workspace_mcp_platform = resources.workspace_mcp_app.create_platform_app(
            warden_client=resources.warden_client,
            mount_path="/",
            fail_on_auth_error=True,
        )
        app.mount("/api/v1/datasets/mcp", workspace_mcp_platform)
        await stack.enter_async_context(
            resources.workspace_mcp_app.session_manager.run()
        )

        # Gateway MCP: passthrough tools from external servers
        logger.info("Mounting gateway MCP at /api/v1/gateway/mcp")
        gateway_mcp_platform = resources.gateway_mcp_app.create_platform_app(
            warden_client=resources.warden_client,
            mount_path="/",
            fail_on_auth_error=True,
        )
        app.mount("/api/v1/gateway/mcp", gateway_mcp_platform)
        await stack.enter_async_context(resources.gateway_mcp_app.session_manager.run())

        # Combined MCP at /mcp (backwards-compatible for existing clients)
        logger.info("Mounting combined MCP at /mcp")
        mcp_platform_app = resources.mcp_app.create_platform_app(
            warden_client=resources.warden_client,
            mount_path="/",
            fail_on_auth_error=True,
        )
        app.mount("/mcp", mcp_platform_app)
        await stack.enter_async_context(resources.mcp_app.session_manager.run())

        logger.info("Xylem service ready")
        yield

        logger.info("Xylem service shutting down")


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    # Must precede app construction so HTTP calls made during it are traced.
    # Service name comes from the OTEL_SERVICE_NAME env var.
    configure_tracing()
    instrument_http_clients()

    app = FastAPI(
        title="Xylem Datastore Service",
        description=(
            "Unified datastore service providing both REST and MCP interfaces "
            "for workspace-based dataset management and analytics"
        ),
        version="0.1.0",
        lifespan=lifespan,
        # The app is reached through the gateway at /xylem/*, which strips
        # the prefix before the request arrives. The default docs routes emit
        # root-relative URLs ("/openapi.json"), which the browser resolves
        # against the gateway origin and lands on the UI catch-all — so the
        # default /docs and /redoc are disabled and re-registered below with
        # gateway-prefixed spec URLs. `servers` makes Swagger "Try it out"
        # (and any spec consumer) target /xylem/* through the gateway.
        # NOTE: FastAPI's root_path is deliberately NOT used — starlette
        # Mounts fold root_path into child scopes, which 404s the mounted MCP
        # apps whose incoming paths never carry the prefix.
        servers=[{"url": _GATEWAY_PREFIX, "description": "Via Fangorn gateway"}],
        docs_url=None,
        redoc_url=None,
    )

    instrument_fastapi(app)

    # Fail closed, without detail, when a workspace read has no credentials.
    app.add_exception_handler(
        ScopedStorageUnavailableError, scoped_storage_unavailable_handler
    )

    install_warden_auth(app, exclude_paths=AUTH_EXCLUDE_PATHS)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=get_cors_origins(),
        allow_credentials=True,
        allow_methods=CORS_ALLOWED_METHODS,
        allow_headers=CORS_ALLOWED_HEADERS,
    )

    from fangorn.xylem.api.rest.routes import (  # noqa: PLC0415
        contracts,
        lineage,
        objects,
        upload,
    )

    app.include_router(health.router, tags=["health"])
    app.include_router(datasets.router, prefix="/api/v1", tags=["datasets"])
    app.include_router(gateway.router, prefix="/api/v1", tags=["gateway"])
    app.include_router(upload.router, prefix="/api/v1", tags=["upload"])
    app.include_router(objects.router, prefix="/api/v1", tags=["objects"])
    app.include_router(lineage.router, prefix="/api/v1", tags=["lineage"])
    app.include_router(contracts.router, prefix="/api/v1", tags=["contracts"])

    # Docs stay on unprefixed paths (what Envoy delivers) and excluded from
    # AuthMiddleware (Bearer-only); the browser is authenticated at the gateway
    # by the fangorn-xylem-docs SecurityPolicy (Warden ext_authz).
    register_gateway_docs(app, _GATEWAY_PREFIX)

    return app


def main():
    """Entry point for running the service."""
    server_config = XylemServerConfig()

    uvicorn.run(
        "fangorn.xylem.api.rest.main:create_app",
        host=server_config.host,
        port=server_config.port,
        reload=server_config.debug,
        factory=True,
        # Keep idle connections open longer than the gateway's upstream idle
        # timeout so Envoy never reuses a connection uvicorn just reaped (else:
        # intermittent 503 UC). See XylemServerConfig.timeout_keep_alive.
        timeout_keep_alive=server_config.timeout_keep_alive,
    )


if __name__ == "__main__":
    main()
