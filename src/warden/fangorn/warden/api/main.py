"""Main FastAPI application for Warden authorization service.

This module implements the authorization API that other services consult
before performing operations. Token validation is always enforced.
"""

import asyncio
import traceback
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager, suppress

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from jwt.exceptions import PyJWKClientConnectionError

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
from fangorn.warden.api.routes import (
    accounts,
    authorize,
    ext_authz,
    grants,
    health,
    jwks,
    members,
    permissions,
    sessions,
    test_seed,
    token_exchange,
    users,
    verifications,
    workspaces,
)
from fangorn.warden.auth.jwt_validator import JWTValidator
from fangorn.warden.auth.role_mapper import (
    DEFAULT_ROLE_MAPPINGS,
    RoleMapper,
    RoleMappingConfig,
)
from fangorn.warden.auth.session_validator import SessionValidator
from fangorn.warden.auth.signing import TokenSigner
from fangorn.warden.auth.token_review import TokenReviewValidator
from fangorn.warden.config import WardenConfig
from fangorn.warden.infrastructure.encryption import get_token_encryption
from fangorn.warden.permissions.store import PostgresPermissionStore
from fangorn.warden.workspace.store import PostgresWorkspaceStore

# Gateway route prefix for this service (see
# packages/infrastructure/helm/gateway/templates/httproutes.yaml). Envoy
# strips it before the request reaches the app, so it must only ever appear
# in *rendered* docs/spec URLs — never in a route path.
_GATEWAY_PREFIX = "/warden"

# Per-attempt bound on a JWKS fetch, at startup and in the background re-warm.
_JWKS_WARM_TIMEOUT_S = 5.0
# Background re-warm backoff after a failed startup warm: doubles from the
# initial delay up to the cap, so a down IdP costs one fetch every 30s.
_JWKS_REWARM_INITIAL_DELAY_S = 1.0
_JWKS_REWARM_MAX_DELAY_S = 30.0


def build_role_mappings(config: WardenConfig) -> dict[str, RoleMappingConfig]:
    """Build the per-provider role mappings for this configuration.

    These mappings are the single definition of which claim values name a
    platform role. Both ``users.role`` — what the UI reads to decide whether to
    show the platform-admin surface — and the ``/authorize`` gate behind every
    button on that surface resolve through them, so a claim value cannot grant
    the UI a role the gate would then refuse.

    Args:
        config: The Warden configuration to derive mappings from.

    Returns:
        Provider name to role-mapping configuration. A
        ``role_mapping_*_admin_groups`` override wins over
        ``platform_admin_roles``, for a directory whose group names differ from
        its role names. Selected with ``is not None`` so an explicit empty list
        means "no group confers admin" rather than silently falling through to
        ``platform_admin_roles`` — the override contract says the value wins, and
        ``[] or x`` quietly made the one value that disables it mean its opposite.
    """
    mappings = dict(DEFAULT_ROLE_MAPPINGS)
    keycloak_groups = config.role_mapping_keycloak_admin_groups
    cognito_groups = config.role_mapping_cognito_admin_groups
    mappings["keycloak"] = mappings["keycloak"].model_copy(
        update={
            "admin_groups": (
                keycloak_groups
                if keycloak_groups is not None
                else config.platform_admin_roles
            )
        }
    )
    mappings["cognito"] = mappings["cognito"].model_copy(
        update={
            "admin_groups": (
                cognito_groups
                if cognito_groups is not None
                else config.platform_admin_roles
            )
        }
    )
    return mappings


async def _warm_jwks_once(jwt_validator: JWTValidator) -> None:
    """Fetch the JWKS once, bounded by ``_JWKS_WARM_TIMEOUT_S``.

    Args:
        jwt_validator: The validator whose JWKS cache to fill.

    Raises:
        asyncio.TimeoutError: The fetch took longer than the timeout.
        PyJWKClientConnectionError: The JWKS endpoint was unreachable.
        OSError: A socket-level failure (DNS, connection) PyJWKClient did not
            wrap.
    """
    await asyncio.wait_for(
        asyncio.to_thread(jwt_validator.warm_cache),
        timeout=_JWKS_WARM_TIMEOUT_S,
    )


async def _rewarm_jwks(app: FastAPI, jwt_validator: JWTValidator) -> None:
    """Retry the JWKS warm with capped exponential backoff until it succeeds.

    Sets ``app.state.jwks_ready`` when a warm succeeds, which is what lets
    ``/ready`` and the auth guards stop answering 503. Runs until then or until
    cancelled at shutdown.

    Args:
        app: The application whose ``jwks_ready`` flag to set.
        jwt_validator: The validator whose JWKS cache to fill.
    """
    delay = _JWKS_REWARM_INITIAL_DELAY_S
    attempt = 0
    while True:
        await asyncio.sleep(delay)
        attempt += 1
        try:
            await _warm_jwks_once(jwt_validator)
        except Exception as e:  # noqa: BLE001 — any failure must keep retrying
            # Broader than the startup except on purpose: if anything ended
            # this task, the pod would stay unready until restarted.
            delay = min(delay * 2, _JWKS_REWARM_MAX_DELAY_S)
            logger.warning(
                f"JWKS re-warm attempt {attempt} failed "
                f"({type(e).__name__}: {e}); retrying in {delay:.0f}s"
            )
            continue
        app.state.jwks_ready = True
        logger.info(f"JWKS cache warmed after {attempt} background attempt(s)")
        return


async def _cancel_task(task: asyncio.Task[None]) -> None:
    """Cancel a background task and wait for it to finish.

    Args:
        task: The task to cancel.
    """
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Lifespan context manager for Warden service.

    Uses AsyncExitStack for resource cleanup with tracing callback registered
    first (runs last due to LIFO) to ensure spans from cleanup are captured.
    """
    async with AsyncExitStack() as stack:
        stack.callback(shutdown_tracing)
        stack.enter_context(logger.contextualize(logger_name="warden"))

        config = WardenConfig()
        app.state.config = config

        # Initialize execution token signer (EC P-256)
        pem = (
            config.signing_key_pem.get_secret_value()
            if config.signing_key_pem
            else None
        )
        if pem is None:
            logger.warning(
                "No WARDEN_SIGNING_KEY_PEM configured -- "
                "auto-generating ephemeral signing key."
            )
        app.state.token_signer = TokenSigner(
            private_key_pem=pem,
            require_signing_key=config.require_signing_key,
        )

        # TokenReview validator for /token/service (k8s ServiceAccount-token
        # vending). Lets in-cluster services obtain an execution token without
        # holding an IdP client secret. Only constructed when enabled.
        if config.service_token_enabled:
            app.state.token_review_validator = TokenReviewValidator(
                api_url=config.kubernetes_api_url,
                audience=config.service_token_audience,
            )
            logger.info(
                "Service-token vending enabled (POST /token/service, "
                f"audience={config.service_token_audience}, "
                f"allowed SAs={config.service_token_allowed_accounts})"
            )
        else:
            app.state.token_review_validator = None

        if not config.identity_store_principals:
            logger.warning(
                "No WARDEN_IDENTITY_STORE_PRINCIPALS configured -- the identity "
                "store (users, sessions, accounts, verifications) refuses every "
                "caller, so the UI cannot sign anyone in."
            )

        # Supports both Keycloak and Cognito based on WARDEN_AUTH_PROVIDER
        role_mappings = build_role_mappings(config)
        jwt_validator = JWTValidator(
            jwks_url=config.get_jwks_url(),
            audience=config.get_audience(),
            issuer=config.get_issuer(),
            scope_resource_server=config.platform_scope_resource_server,
            # The same mapping the role mapper uses, so /authorize's gate and
            # the users.role the UI trusts gather evidence by identical paths and
            # identical precedence.
            platform_claim_mapping=role_mappings.get(config.auth_provider.value),
        )
        app.state.jwt_validator = jwt_validator

        app.state.jwks_ready = False
        app.state.jwks_rewarm_task = None
        # JWKS warm is best-effort. Any failure here — timeout, connection
        # refused (Keycloak not yet listening on cold boot), DNS, transient
        # 5xx — must NOT crash startup. Every jwks_ready guard (/ready and
        # the auth paths) answers 503 before the validator could fetch lazily,
        # so a failed warm is only recovered by the background re-warm below;
        # without it the pod stays unready until restarted.
        try:
            await _warm_jwks_once(jwt_validator)
            logger.info("JWKS cache pre-warmed")
            app.state.jwks_ready = True
        except (asyncio.TimeoutError, PyJWKClientConnectionError, OSError) as e:
            # Stays False so /ready reports degraded and the 503 guards fire
            # until the re-warm succeeds. Only ever set it True after a warm
            # has succeeded.
            logger.warning(
                f"JWKS warm failed ({type(e).__name__}: {e}); "
                "serving degraded — retrying in the background"
            )
            task = asyncio.create_task(_rewarm_jwks(app, jwt_validator))
            app.state.jwks_rewarm_task = task
            stack.push_async_callback(_cancel_task, task)

        # Timeouts and min_size=0 bound every blocking path against RDS Proxy
        # handshake stalls; fangorn.heartwood.db.pool documents why.
        pool = await build_pool(
            config.database_url.get_secret_value(),
            search_path="warden",
            min_size=0,
            max_size=config.db_pool_size,
            iam_auth=config.db_iam_auth,
            region=config.db_region,
            application_name="warden",
        )
        app.state.db_pool = pool
        app.state.workspace_store = PostgresWorkspaceStore(pool)
        app.state.permission_store = PostgresPermissionStore(pool)

        from fangorn.warden.audit.store import PostgresAuditStore  # noqa: PLC0415

        app.state.audit_store = PostgresAuditStore(pool)

        stack.push_async_callback(pool.close)

        # Unwrap double-encoded audit rows in short batches off the request path
        # (PostgresAuditStore.repair_legacy_metadata says why it is not a
        # migration). Registered after pool.close, so it is cancelled first.
        audit_repair = asyncio.create_task(
            app.state.audit_store.run_legacy_metadata_repair()
        )
        stack.push_async_callback(_cancel_task, audit_repair)

        # Initialize token encryption (KMS) for OAuth token storage
        app.state.token_encryption = get_token_encryption()

        # Initialize session cookie validator (for ext-authz iframe support)
        app.state.session_validator = SessionValidator(
            pool=pool,
            cookie_name=config.session_cookie_name,
            secret=config.session_cookie_secret,
            mismatch_warning_interval_seconds=(
                config.session_mismatch_warning_interval_seconds
            ),
        )

        # Same mappings the JWT validator was given its claim paths from, so the
        # users.role write and the /authorize gate cannot resolve differently.
        app.state.role_mapper = RoleMapper(role_mappings)

        logger.info(f"Warden starting (auth_provider={config.auth_provider.value})")

        logger.info("Warden service ready")
        yield

        logger.info("Warden service shutting down")


def create_app(config: WardenConfig | None = None) -> FastAPI:
    """Create and configure the FastAPI application.

    Args:
        config: Decides which optional routers are mounted. Loaded from the
            environment when omitted (the uvicorn factory path); the lifespan
            loads its own for runtime state.

    Returns:
        The application.
    """
    if config is None:
        config = WardenConfig()
    # Configure first so HTTP calls during app construction are traced.
    # Service name comes from the OTEL_SERVICE_NAME env var when it is set
    configure_tracing()
    instrument_http_clients()

    app = FastAPI(
        title="Warden Authorization Service",
        description=(
            "Centralized authorization service for the Fangorn platform. "
            "Validates tokens and evaluates access policies."
        ),
        version="0.1.0",
        lifespan=lifespan,
        # The app is reached through the gateway at /warden/*, which strips
        # the prefix before the request arrives. The default docs routes emit
        # root-relative URLs ("/openapi.json"), which the browser resolves
        # against the gateway origin and lands on the UI catch-all — so the
        # default /docs and /redoc are disabled and re-registered below with
        # gateway-prefixed spec URLs. `servers` makes Swagger "Try it out"
        # (and any spec consumer) target /warden/* through the gateway.
        # NOTE: FastAPI's root_path is deliberately NOT used — starlette
        # Mounts fold root_path into child scopes, which 404s mounted
        # sub-apps whose incoming paths never carry the prefix.
        servers=[{"url": _GATEWAY_PREFIX, "description": "Via Fangorn gateway"}],
        docs_url=None,
        redoc_url=None,
    )

    instrument_fastapi(app)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=get_cors_origins(),
        allow_credentials=True,
        allow_methods=CORS_ALLOWED_METHODS,
        allow_headers=CORS_ALLOWED_HEADERS,
    )

    app.include_router(health.router, tags=["health"])
    app.include_router(jwks.router, tags=["jwks"])
    app.include_router(authorize.router, prefix="/api/v1", tags=["authorization"])
    app.include_router(workspaces.router, prefix="/api/v1", tags=["workspaces"])
    app.include_router(members.router, prefix="/api/v1", tags=["members"])
    app.include_router(grants.router, prefix="/api/v1", tags=["grants"])
    app.include_router(permissions.router, prefix="/api/v1", tags=["permissions"])
    app.include_router(token_exchange.router, prefix="/api/v1", tags=["token-exchange"])
    app.include_router(sessions.router, prefix="/api/v1", tags=["sessions"])
    app.include_router(users.router, prefix="/api/v1", tags=["users"])
    app.include_router(accounts.router, prefix="/api/v1", tags=["accounts"])
    app.include_router(verifications.router, prefix="/api/v1", tags=["verifications"])
    if config.test_seed_enabled:
        app.include_router(test_seed.router, prefix="/api/v1", tags=["test-seed"])
    app.include_router(ext_authz.router, prefix="/api/v1", tags=["ext-authz"])

    from fangorn.warden.api.routes.audit import router as audit_router  # noqa: PLC0415

    app.include_router(audit_router, prefix="/api/v1", tags=["audit"])

    # Docs stay on unprefixed paths (what Envoy delivers); the browser is
    # authenticated at the gateway by the fangorn-warden-docs SecurityPolicy
    # (Warden ext_authz).
    register_gateway_docs(app, _GATEWAY_PREFIX)

    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception):
        """Log full traceback for unhandled exceptions."""
        logger.error(f"Unhandled exception: {exc}\n{traceback.format_exc()}")
        debug = getattr(getattr(request.app.state, "config", None), "debug", False)
        detail = (
            f"Internal server error: {type(exc).__name__}: {exc}"
            if debug
            else "Internal server error"
        )
        return JSONResponse(
            status_code=500,
            content={"detail": detail},
        )

    return app


def main():
    """Entry point for running the service."""
    config = WardenConfig()

    uvicorn.run(
        "fangorn.warden.api.main:create_app",
        host=config.host,
        port=config.port,
        reload=config.debug,
        factory=True,
    )


if __name__ == "__main__":
    main()
