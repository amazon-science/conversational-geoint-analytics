"""OpenAPI MCP application instance and tool scope.

Same pattern as ``fangorn.roots.mlops.capabilities.app``. At lifespan startup we
fetch the configured OpenAPI spec, walk its operations, and install
one MCP tool per operation into FastMCP's runtime registry.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from urllib.parse import urlparse

from mcp.server.fastmcp import Context

from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import (
    FangornMCP,
    WorkerContext,
    create_tool_scope,
)
from fangorn.heartwood.observability import shutdown_tracing
from fangorn.roots.connectors.openapi._dynamic import register_operations
from fangorn.roots.connectors.openapi.clients import OpenAPIClient, create_auth_provider
from fangorn.roots.connectors.openapi.config import OpenAPIConfig
from fangorn.roots.connectors.openapi.context import OpenAPIToolContext
from fangorn.roots.connectors.openapi.spec import extract_operations, load_spec

config = OpenAPIConfig()
logger.debug(f"Loaded config: server={config.server_name}, spec_url={config.spec_url}")


@asynccontextmanager
async def lifespan(app: FangornMCP) -> AsyncIterator[dict]:
    async with AsyncExitStack() as stack:
        stack.callback(shutdown_tracing)
        stack.enter_context(logger.contextualize(logger_name=app.config.server_name))

        logger.info(f"Starting {config.display_name} connector...")

        # Validate the mounted mTLS cert / CA bundle BEFORE the first outbound
        # call (load_spec), so a broken mount fails loud here — logged, not an
        # opaque uvicorn traceback — rather than as a TLS error mid-fetch.
        try:
            cert = config.mtls_cert()
        except ValueError as exc:
            logger.error(f"TLS material invalid: {exc}")
            raise

        spec = await load_spec(
            config.spec_url, timeout=config.request_timeout, cert=cert
        )
        base_url = _resolve_base_url(spec, config)

        include_methods = {m.lower() for m in config.parse_csv(config.include_methods)}
        include_tags = set(config.parse_csv(config.include_tags))
        exclude_tags = set(config.parse_csv(config.exclude_tags))
        operations = extract_operations(
            spec,
            include_methods=include_methods or None,
            include_tags=include_tags or None,
            exclude_tags=exclude_tags or None,
        )
        logger.info(
            f"Parsed {len(operations)} OpenAPI operation(s) from {config.spec_url}",
            base_url=base_url,
        )

        auth_provider = create_auth_provider(config)
        client = OpenAPIClient(
            base_url=base_url,
            auth_provider=auth_provider,
            default_headers=config.parse_default_headers(),
            request_timeout=config.request_timeout,
            max_retries=config.max_retries,
            cert=cert,
        )
        stack.push_async_callback(client.close)
        app.state.client = client
        app.state.operations = operations
        app.state.spec_base_url = base_url

        register_operations(app, operations, client)

        logger.info(f"{config.display_name} connector ready")
        yield {}

        logger.info(f"Shutting down {config.display_name} connector...")


app = FangornMCP(
    name=config.server_name,
    instructions=config.instructions,
    config=config,
    lifespan=lifespan,
)


def _build_context(ctx: Context, worker: WorkerContext) -> OpenAPIToolContext:
    return OpenAPIToolContext(ctx=ctx, worker=worker, client=app.state.client)


# ``require_tool_call_meta=False``: OpenAPI operations are passthrough
# HTTP calls — no dataset write, no ToolCallMeta needed. Auth still
# gates the call via ``require_request_context`` inside the handler.
tool_scope = create_tool_scope(_build_context, require_tool_call_meta=False)


def _resolve_base_url(spec: dict, config: OpenAPIConfig) -> str:
    """Pick the base URL for outbound requests.

    Precedence: ``config.base_url_override`` → first ``spec.servers[]``
    entry → the origin of the spec URL itself (a reasonable default
    when the spec is served alongside the API).
    """
    if config.base_url_override:
        return config.base_url_override.rstrip("/")

    spec_origin = _spec_url_origin(config.spec_url)

    servers = spec.get("servers") if isinstance(spec, dict) else None
    if isinstance(servers, list) and servers:
        first = servers[0]
        if isinstance(first, dict):
            url = first.get("url")
            if isinstance(url, str) and url:
                # OpenAPI 3.x permits a RELATIVE server url (the canonical
                # Swagger Petstore uses ``/api/v3``). httpx needs an absolute
                # URL, so resolve a relative one against the spec URL's origin;
                # an already-absolute url is returned as-is.
                if urlparse(url).netloc:
                    return url.rstrip("/")
                if spec_origin:
                    return f"{spec_origin}{'/' + url.lstrip('/')}".rstrip("/")
                raise ValueError(
                    f"spec.servers[0].url is relative ({url!r}) and the spec "
                    "URL has no HTTP(S) origin to resolve it against — set "
                    "base_url_override."
                )

    if spec_origin:
        return spec_origin
    raise ValueError(
        "Cannot resolve base URL: spec has no ``servers[]`` entry and "
        "``base_url_override`` is not set."
    )


def _spec_url_origin(spec_url: str) -> str | None:
    """Return ``scheme://netloc`` of an HTTP(S) spec URL, else None."""
    parsed = urlparse(spec_url)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return None
