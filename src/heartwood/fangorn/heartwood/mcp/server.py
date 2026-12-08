"""MCP server base classes for Fangorn platform.

This module provides the base MCP server infrastructure including:
- FangornMCPServer: Low-level server with middleware support
- FangornMCP: High-level FastMCP wrapper with configuration support
- Helper functions for client context handling
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from copy import deepcopy
from typing import Any, Callable, Literal, Protocol, runtime_checkable

import anyio
import mcp.types as types
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.prompts import PromptManager
from mcp.server.fastmcp.resources import ResourceManager
from mcp.server.fastmcp.server import Settings, lifespan_wrapper
from mcp.server.fastmcp.server import logger as mcp_logger
from mcp.server.fastmcp.tools import ToolManager
from mcp.server.fastmcp.utilities.logging import configure_logging
from mcp.server.lowlevel.server import LifespanResultT, Server, request_ctx
from mcp.server.lowlevel.server import lifespan as default_lifespan
from mcp.server.session import ServerSession
from mcp.server.streamable_http_manager import (
    DEFAULT_MAX_SESSIONS,
    DEFAULT_SESSION_IDLE_TIMEOUT,
)
from mcp.shared.context import RequestContext
from mcp.shared.exceptions import McpError
from mcp.shared.session import RequestResponder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import ClientInfo, FangornMetadata
from fangorn.heartwood.observability import instrument_starlette

from .http_auth_middleware import (
    MCPHttpAuthMiddleware,
    create_warden_resolver,
)
from .middleware import MCPMiddlewareStack, MiddlewareTypes
from .models import MCPServerSettings
from .runner import run_server
from .warden_middleware import (
    create_warden_middleware,
    get_mcp_request_context,
)


@runtime_checkable
class WardenClientProtocol(Protocol):
    """Protocol for Warden client used by platform middleware.

    Any client implementing get_workspace_for_token can be used.
    """

    async def get_workspace_for_token(self, token: str) -> Any:
        """Resolve workspace from JWT token."""
        ...


class _State:
    """Simple state container for storing application state.

    Similar to Starlette's State class, allows arbitrary attribute assignment.
    """

    def __setattr__(self, name: str, value: Any) -> None:
        self.__dict__[name] = value

    def __getattr__(self, name: str) -> Any:
        try:
            return self.__dict__[name]
        except KeyError:
            raise AttributeError(f"'{type(self).__name__}' has no attribute '{name}'")

    def __delattr__(self, name: str) -> None:
        del self.__dict__[name]


def read_client_ctx(ctx: Context | RequestContext) -> dict:
    """Attempt to read client context from request metadata.

    Used to send FangornMeta through the transport layer.

    Args:
        ctx: The MCP context (either Context or RequestContext)

    Returns:
        Dictionary containing client context, or empty dict if not available
    """
    if isinstance(ctx, Context):
        ctx = ctx.request_context
    meta = ctx.meta
    if hasattr(meta, "client"):
        return meta.client
    return {}


def get_workspace_id(ctx: Context | RequestContext) -> str | None:
    """Extract workspace_id from MCP request context.

    Workspace ID is extracted from multiple sources in priority order:
    1. MCP request context (set by Warden MCP middleware)
    2. Client context metadata (populated by gateway/Entmoot)
    3. Direct meta.workspace_id (populated by gateway connector)

    This ensures workspace isolation is enforced at the gateway level or
    via HTTP authentication, not by LLM-generated tool arguments.

    Args:
        ctx: The MCP context (either Context or RequestContext)

    Returns:
        Workspace ID if available, None otherwise
    """
    mcp_ctx = get_mcp_request_context()
    if mcp_ctx is not None:
        return mcp_ctx.workspace_id

    client_ctx = read_client_ctx(ctx)
    workspace_id = client_ctx.get("workspace_id")
    if workspace_id:
        return workspace_id

    # When gateway invokes tools, it passes context={"workspace_id": ...} as meta
    if isinstance(ctx, Context):
        request_ctx_obj = ctx.request_context
    else:
        request_ctx_obj = ctx
    if request_ctx_obj.meta is not None:
        # The MCP protocol allows meta to be extended, so it may be a dict at runtime
        meta: Any = request_ctx_obj.meta
        if isinstance(meta, dict):
            workspace_id = meta.get("workspace_id")
            if workspace_id:
                return workspace_id
        elif hasattr(meta, "workspace_id"):
            workspace_id = getattr(meta, "workspace_id", None)
            if workspace_id:
                return workspace_id

    return None


def get_logging_context(ctx: Context | RequestContext) -> dict:
    """Extract logging context from request metadata.

    Removes sensitive args from tool_call for safe logging.

    Args:
        ctx: The MCP context

    Returns:
        Dictionary suitable for logging context
    """
    client_ctx = deepcopy(read_client_ctx(ctx))
    if "tool_call" in client_ctx:
        client_ctx["tool_call"].pop("args", None)
        client_ctx["tool_call"].pop("type", None)
    return client_ctx


def get_client_identity(ctx: Context | RequestContext) -> ClientInfo:
    """Extract client identity from request metadata.

    Used to send FangornMetadata through the transport layer.

    Args:
        ctx: The MCP context

    Returns:
        ClientInfo object with client details, or empty ClientInfo if not available
    """
    meta = read_client_ctx(ctx)
    if not meta:
        return ClientInfo(client_id="unknown")
    client_dict = FangornMetadata(**meta).get("client_info", {})
    if not client_dict:
        return ClientInfo(client_id="unknown")
    return ClientInfo(**client_dict)


class FangornMCPServer(Server):
    """Low-level MCP server with middleware support.

    Extends the base MCP Server to add middleware processing for
    requests and notifications.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.middleware_stack: MCPMiddlewareStack = MCPMiddlewareStack()

    async def run(self, read_stream, write_stream, initialization_options, **kwargs):
        """Override to capture exceptions from stateless session crashes."""
        try:
            return await super().run(
                read_stream, write_stream, initialization_options, **kwargs
            )
        except BaseException as exc:
            import traceback as _tb  # noqa: PLC0415

            mcp_logger.error(
                f"MCP server run() failed: {type(exc).__name__}: {exc}",
            )

            def _log_group(group, depth=0):
                prefix = "  " * depth
                for i, sub in enumerate(group.exceptions):
                    mcp_logger.error(f"{prefix}[{i}] {type(sub).__name__}: {sub}")
                    if isinstance(sub, BaseExceptionGroup):
                        _log_group(sub, depth + 1)
                    else:
                        for line in _tb.format_exception(sub):
                            for part in line.rstrip().split("\n"):
                                mcp_logger.error(f"{prefix}  {part}")

            if isinstance(exc, BaseExceptionGroup):
                _log_group(exc)
            raise

    def add_middleware(
        self,
        middleware: Callable,
        middleware_type: MiddlewareTypes = None,
    ):
        """Add middleware to the server.

        Args:
            middleware: Middleware function. Should accept a Request/Notification
                and a call_next callable.
            middleware_type: Type of input to apply function to. Applies the
                middleware to all types that are a subclass of middleware_type.
                Defaults to all types.
        """
        self.middleware_stack.push(middleware, middleware_type)

    async def _handle_request(
        self,
        message: RequestResponder[types.ClientRequest, types.ServerResult],
        req: Any,
        session: ServerSession,
        lifespan_context: LifespanResultT,
        raise_exceptions: bool,
    ):
        """Handle an incoming request with middleware processing."""
        mcp_logger.info(f"Processing request of type {type(req).__name__}")
        if type(req) in self.request_handlers:
            handler = self.request_handlers[type(req)]
            mcp_logger.debug(f"Dispatching request of type {type(req).__name__}")

            is_tool_call = isinstance(req, types.CallToolRequest)

            async def final_handler(request):
                token = None
                try:
                    # Set global state retrievable via app.get_request_context()
                    token = request_ctx.set(
                        RequestContext(
                            message.request_id,
                            message.request_meta,
                            session,
                            lifespan_context,
                        )
                    )
                    response = await handler(req)
                    return response
                except McpError as err:
                    # CallToolResult(isError=True) lets clients distinguish tool
                    # errors from protocol errors
                    if is_tool_call:
                        return types.CallToolResult(
                            content=[
                                types.TextContent(type="text", text=err.error.message)
                            ],
                            isError=True,
                        )
                    return err.error
                except Exception as err:
                    if raise_exceptions:
                        raise err
                    if is_tool_call:
                        return types.CallToolResult(
                            content=[types.TextContent(type="text", text=str(err))],
                            isError=True,
                        )
                    return types.ErrorData(code=0, message=str(err), data=None)
                finally:
                    if token is not None:
                        request_ctx.reset(token)

            response = await self.middleware_stack.process_request(req, final_handler)
            await message.respond(response)
        else:
            await message.respond(
                types.ErrorData(
                    code=types.METHOD_NOT_FOUND,
                    message="Method not found",
                )
            )

        mcp_logger.debug("Response sent")

    async def _handle_notification(self, notify: Any):
        """Handle an incoming notification with middleware processing."""
        if type(notify) in self.notification_handlers:
            handler = self.notification_handlers[type(notify)]
            mcp_logger.debug(
                f"Dispatching notification of type {type(notify).__name__}"
            )

            async def final_handler(notification):
                try:
                    await handler(notification)
                except Exception as err:
                    mcp_logger.exception(
                        f"Uncaught exception in notification handler: {err}"
                    )

            await self.middleware_stack.process_notification(notify, final_handler)


class FangornMCP(FastMCP):
    """FastMCP with configuration-based metadata overrides.

    Provides a high-level MCP server with:
    - Configuration-based settings via MCPServerSettings
    - Middleware support for request/notification processing
    - Server-level lifespans for streamable-http transport

    Observability Pattern:
        MCP servers should use AsyncExitStack with tracing callback registered
        first (runs last due to LIFO) to ensure spans from cleanup are captured:

        ```python
        from contextlib import AsyncExitStack, asynccontextmanager
        from fangorn.heartwood.logging import logger
        from fangorn.heartwood.observability import (
            configure_tracing,
            instrument_http_clients,
            shutdown_tracing,
        )

        @asynccontextmanager
        async def lifespan(app: FangornMCP) -> AsyncIterator[dict]:
            async with AsyncExitStack() as stack:
                # Register tracing shutdown FIRST - runs LAST due to LIFO
                stack.callback(shutdown_tracing)
                configure_tracing()
                instrument_http_clients()

                # Set up logging context
                stack.enter_context(
                    logger.contextualize(logger_name=app.config.server_name)
                )

                # Initialize resources
                pool = await create_pool()
                app.state.pool = pool
                stack.push_async_callback(pool.shutdown)

                yield {}
                logger.info("Shutting down...")
        ```
    """

    def __init__(
        self,
        config: MCPServerSettings,
        name: str | None = None,
        instructions: str | None = None,
        **settings: Any,
    ):
        """Initialize the FangornMCP server.

        Args:
            config: Server configuration settings
            name: Optional server name override
            instructions: Optional server instructions override
            **settings: Additional FastMCP settings
        """
        self.config = config
        super().__init__(name=name, instructions=instructions, **settings)
        default_settings = dict(
            debug=False,
            log_level="INFO",
            host="127.0.0.1",
            port=8000,
            mount_path="/",
            sse_path="/sse",
            message_path="/messages/",
            streamable_http_path="/mcp",
            json_response=True,
            stateless_http=True,
            warn_on_duplicate_resources=True,
            warn_on_duplicate_tools=True,
            warn_on_duplicate_prompts=True,
            dependencies=(),
            lifespan=None,
            auth=None,
            transport_security=None,
            max_request_body_size=config.max_request_body_size,
            # Every FastMCP ``Settings`` field is required, so this dict has to
            # enumerate all of them; mcp 1.30.0 added these two. Both only apply
            # to stateful sessions (inert while ``stateless_http`` is True), so
            # they track the upstream defaults rather than being pinned here.
            session_idle_timeout=DEFAULT_SESSION_IDLE_TIMEOUT,
            max_sessions=DEFAULT_MAX_SESSIONS,
        )
        default_settings.update(settings)
        self.settings = Settings(**default_settings)

        # Override argument-passed settings with config file values
        if config.host:
            self.settings.host = config.host
        if config.port:
            self.settings.port = config.port

        # Handle server vs session level lifespans
        # For streamable-http, use server level lifespans via Starlette
        if config.transport == "streamable-http":
            self.server_lifespan = self.settings.lifespan
            self.settings.lifespan = None
        else:
            self.server_lifespan = None

        self._mcp_server = FangornMCPServer(
            name=name or "FangornMCP",
            instructions=instructions,
            lifespan=lifespan_wrapper(self, self.settings.lifespan)
            if self.settings.lifespan
            else default_lifespan,
        )

        self._tool_manager = ToolManager()

        self._resource_manager = ResourceManager(
            warn_on_duplicate_resources=self.settings.warn_on_duplicate_resources
        )
        self._prompt_manager = PromptManager(
            warn_on_duplicate_prompts=self.settings.warn_on_duplicate_prompts
        )
        self.dependencies = self.settings.dependencies

        self._setup_handlers()

        configure_logging(self.settings.log_level)

        self.settings.host = config.host
        self.settings.port = config.port
        self.middleware_stack: MCPMiddlewareStack = self._mcp_server.middleware_stack

        self.state = _State()

    def middleware(self, middleware_type: MiddlewareTypes = None) -> Callable:
        """Decorator for applying MCP middleware.

        Decorated function should accept a Request/Notification and a call_next.

        Args:
            middleware_type: Type of input to apply decorated function to.
                Applies to all types that are a subclass of middleware_type.
                Defaults to all types.

        Returns:
            Decorator function
        """

        def decorator(middleware: Callable) -> Callable:
            self.middleware_stack.push(middleware, middleware_type)
            return middleware

        return decorator

    def add_middleware(
        self,
        middleware: Callable,
        middleware_type: MiddlewareTypes = None,
    ):
        """Add middleware to the server.

        Args:
            middleware: Middleware function. Should accept a Request/Notification
                and a call_next callable.
            middleware_type: Type of input to apply function to. Applies the
                middleware to all types that are a subclass of middleware_type.
                Defaults to all types.
        """
        self.middleware_stack.push(middleware, middleware_type)

    def parse_tool_arguments(
        self, name: str, arguments: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """Validate a tool call's arguments exactly as the tool would.

        Middleware that must inspect typed arguments before a tool runs uses
        this rather than the SDK's tool manager, so an SDK change to how tools
        parse arguments fails here loudly instead of silently skipping checks.

        Args:
            name: Name of the called tool.
            arguments: The raw ``CallToolRequest`` arguments.

        Returns:
            The validated arguments keyed by parameter name, values as the
            handler receives them (models, not dicts), or ``None`` when no tool
            by that name is registered.

        Raises:
            pydantic.ValidationError: If the arguments fail the tool's own
                validation (the handler would reject them the same way).
            RuntimeError: If the tool is registered but carries no argument
                model to validate with.
        """
        tool = self._tool_manager.get_tool(name)
        if tool is None:
            return None
        metadata = getattr(tool, "fn_metadata", None)
        arg_model = getattr(metadata, "arg_model", None)
        pre_parse_json = getattr(metadata, "pre_parse_json", None)
        if arg_model is None or pre_parse_json is None:
            raise RuntimeError(f"Tool {name!r} has no argument model to validate")
        parsed = arg_model.model_validate(pre_parse_json(arguments or {}))
        return {
            field.alias or field_name: getattr(parsed, field_name)
            for field_name, field in type(parsed).model_fields.items()
        }

    @staticmethod
    def raise_tool_error(message: str, error_code: Any) -> Any:
        """Raise a structured ``McpError`` with a JSON-encoded error code.

        Convenience static method so handlers with access to the app
        instance can call ``app.raise_tool_error(...)`` instead of
        importing the free function. Delegates to
        ``fangorn.heartwood.mcp.errors.raise_tool_error``.

        This method never returns — it always raises ``McpError``.
        """
        from fangorn.heartwood.mcp.errors import (  # noqa: PLC0415
            raise_tool_error,
        )

        raise_tool_error(message, error_code)

    def declare_output_schema(self, tool_name: str, schema: dict[str, Any]) -> None:
        """Declare an output schema for a registered tool.

        Sets the outputSchema on the tool's metadata so it is exposed during
        MCP introspection (list_tools). This does NOT enable structured output
        validation -- it provides schema information for downstream consumers
        (e.g., plan generation) to know the tool's output columns.

        Args:
            tool_name: Name of the tool (as registered via @app.tool).
            schema: JSON Schema describing the tool's output structure.
        """
        pass

    def run(
        self,
        transport: Literal["stdio", "sse", "streamable-http"] = "stdio",
        mount_path: str | None = None,
    ) -> None:
        """Run the FastMCP server.

        Overrides FastMCP run to support server lifespans. The current
        implementation of lifespans in FastMCP are session-level lifespans.
        The lifespan function is run for every new session (or request in
        stateless servers). This change makes lifespan functions run at
        startup/shutdown through Starlette's lifespan system.

        Also makes the FangornMCP instance available in app.state.mcp.

        Args:
            transport: Transport protocol to use ("stdio", "sse", or "streamable-http")
            mount_path: Optional mount path for SSE transport
        """
        TRANSPORTS = Literal["stdio", "sse", "streamable-http"]
        if transport not in TRANSPORTS.__args__:  # type: ignore
            raise ValueError(f"Unknown transport: {transport}")

        match transport:
            case "stdio":
                anyio.run(self.run_stdio_async)
            case "sse":
                anyio.run(lambda: self.run_sse_async(mount_path))
            case "streamable-http":
                if self.server_lifespan is not None:

                    @asynccontextmanager
                    async def starlette_lifespan(
                        app: Starlette,
                    ) -> AsyncIterator[None]:
                        mcp = app.state.mcp
                        async with self.server_lifespan(mcp):
                            yield

                    @asynccontextmanager
                    async def combined_lifespan(
                        app: Starlette,
                    ) -> AsyncIterator[None]:
                        async with starlette_lifespan(app):
                            async with self.session_manager.run():
                                yield

                else:

                    @asynccontextmanager
                    async def combined_lifespan(
                        app: Starlette,
                    ) -> AsyncIterator[None]:
                        async with self.session_manager.run():
                            yield

                starlette_app = Starlette(
                    routes=[Mount("", app=self.streamable_http_app())],
                    lifespan=combined_lifespan,
                )
                # Attach the FangornMCP instance for access within the lifespan
                starlette_app.state.mcp = self
                run_server(starlette_app, self.config)

    def create_platform_app(
        self,
        warden_client: WardenClientProtocol | None = None,
        mount_path: str = "/",
        fail_on_auth_error: bool = True,
    ) -> Starlette:
        """Create a Starlette app with standard platform middleware.

        This is the recommended way to create an MCP app for platform services.
        It sets up:
        - MCP streamable-http transport mounted at mount_path
        - HTTP auth middleware (if warden_client provided)
        - MCP-level workspace middleware

        The returned app can be mounted in a FastAPI/Starlette application
        or run directly with uvicorn.

        Args:
            warden_client: Optional Warden client for JWT auth and workspace
                resolution. If not provided, auth middleware is skipped.
            mount_path: Path to mount the MCP app (default: "/")
            fail_on_auth_error: If True (default), return 401/403 on auth errors.
                If False, proceed without workspace context (graceful degradation).

        Returns:
            Configured Starlette application ready for mounting or running

        Example:
            # In a FastAPI lifespan:
            mcp_app = FangornMCP(name="my-server", config=config)
            platform_app = mcp_app.create_platform_app(warden_client=warden)
            fastapi_app.mount("/mcp", platform_app)

            # Or run standalone:
            mcp_app = FangornMCP(name="my-server", config=config)
            platform_app = mcp_app.create_platform_app(warden_client=warden)
            uvicorn.run(platform_app, host="0.0.0.0", port=8000)
        """

        # The MCP session manager is required for streamable-http transport
        @asynccontextmanager
        async def platform_lifespan(app: Starlette) -> AsyncIterator[None]:
            mcp = app.state.mcp
            # Run the server lifespan (tool registration, etc.) when one is
            # configured; otherwise nullcontext() is a no-op so the readiness
            # lifecycle below has a single source of truth across both paths.
            lifespan_cm = (
                self.server_lifespan(mcp)
                if self.server_lifespan is not None
                else nullcontext()
            )
            async with lifespan_cm:
                async with self.session_manager.run():
                    # Transport is up and tool registration (server_lifespan, if
                    # any) has completed: the server can now serve tool calls.
                    app.state.mcp_ready = True
                    try:
                        yield
                    finally:
                        app.state.mcp_ready = False

        async def health(request: Request) -> JSONResponse:
            """Unauthenticated readiness probe.

            Returns 200 only once ``platform_lifespan`` has entered the session
            manager (and any server lifespan has finished registering tools).
            Until then the pod is listening but cannot serve, so we return 503 —
            this keeps a warming pod out of the Service endpoints and blocks
            ``helm --wait`` from declaring the rollout done prematurely.
            """
            if getattr(request.app.state, "mcp_ready", False):
                return JSONResponse({"status": "ready"})
            return JSONResponse({"status": "starting"}, status_code=503)

        # Create Starlette app with MCP mounted and session manager lifespan.
        # The /health route must precede the Mount: Starlette matches routes in
        # order and Mount(mount_path) with mount_path="/" would otherwise swallow
        # every path including /health.
        starlette_app = Starlette(
            routes=[
                Route("/health", health, methods=["GET"]),
                Mount(mount_path, app=self.streamable_http_app()),
            ],
            lifespan=platform_lifespan,
        )
        # Default to not-ready until platform_lifespan flips it. Guards the window
        # before/without the lifespan running (e.g. probes hitting during startup).
        starlette_app.state.mcp_ready = False

        # Instrument for distributed tracing - extracts traceparent from incoming
        # requests and creates server spans. This enables trace propagation from
        # upstream services (e.g., xylem gateway calling roots MCP servers).
        instrument_starlette(starlette_app)

        starlette_app.state.mcp = self

        if warden_client is not None:
            resolver = create_warden_resolver(warden_client)
            starlette_app.add_middleware(
                MCPHttpAuthMiddleware,
                resolver=resolver,
                fail_on_auth_error=fail_on_auth_error,
                exclude_paths={"/health"},
            )

            # Add MCP-level middleware to bridge HTTP context to tool handlers
            warden_mcp_middleware = create_warden_middleware(
                fail_on_missing_context=fail_on_auth_error
            )
            self.add_middleware(warden_mcp_middleware, types.CallToolRequest)

            logger.info("Platform middleware configured with Warden auth")
        else:
            logger.warning("Platform app created without Warden auth")

        return starlette_app
