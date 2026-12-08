"""MCP Connector for server communication.

This module provides connection management for MCP servers, supporting
different transport types (stdio, sse, streamable-http) and handling
tool introspection, invocation, and health checks.

Progress notifications from workers are captured via the MCP message_handler
callback and forwarded to the gateway for persistence.
"""

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import AsyncGenerator

import httpx
from mcp import ClientSession, McpError, types
from mcp.client.sse import sse_client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamablehttp_client
from mcp.shared.session import RequestResponder

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.exceptions import ConfigurationError, ToolTimeoutError
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import (
    AuthStrategy,
    HealthStatus,
    ServerRegistration,
    ToolAnnotations,
    ToolCallMeta,
    ToolDefinition,
    TransportType,
)
from fangorn.heartwood.observability import trace_mcp_call
from fangorn.heartwood.utils.constants import (
    HEADER_EXECUTION_ID,
    HEADER_WORKSPACE_ID,
)
from fangorn.heartwood.utils.context import RequestContext
from fangorn.xylem.domain.exceptions import InvocationError, ServerUnreachableError
from fangorn.xylem.domain.interfaces import ProgressCallback, ToolConnector

__all__ = ["MCPConnector", "ProgressCallback"]

_USER_FORWARDING_STRATEGIES = frozenset({
    AuthStrategy.ON_BEHALF_OF_FORWARDED,
    AuthStrategy.MTLS_ON_BEHALF_OF_FORWARDED,
})

_BODY_SNIPPET_CHARS = 200


def _leaf_cause(exc: BaseException) -> BaseException:
    """Walk ``BaseExceptionGroup``s (anyio TaskGroups) down to the first leaf.

    Args:
        exc: Any exception, possibly a (nested) exception group.

    Returns:
        The first non-group exception, so messages name the real cause
        rather than "unhandled errors in a TaskGroup".
    """
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def _describe_cause(exc: BaseException) -> str:
    """Name the leaf cause of ``exc`` in one agent-facing sentence.

    Args:
        exc: Any exception, possibly a (nested) exception group.

    Returns:
        "HTTP <status>: <body snippet>" for an HTTP error response,
        "connection refused" for a refused connection, else the leaf's
        message (or its type name when it has none).
    """
    leaf = _leaf_cause(exc)
    if isinstance(leaf, httpx.HTTPStatusError):
        try:
            body = leaf.response.text[:_BODY_SNIPPET_CHARS].strip()
        except Exception:  # streaming body not read
            body = ""
        text = f"HTTP {leaf.response.status_code}"
        return f"{text}: {body}" if body else text
    if isinstance(leaf, ConnectionRefusedError) or (
        isinstance(leaf, httpx.ConnectError) and "refused" in str(leaf).lower()
    ):
        return "connection refused"
    return str(leaf) or type(leaf).__name__


class MCPConnector(ToolConnector):
    """Handles connections to MCP servers for introspection and invocation.

    All public methods require a RequestContext for authentication and
    tracing propagation. This enforces zero-trust principles where every
    request carries identity context.
    """

    # Default connect-retry budget. A tool invocation can hit a roots pod being
    # drained (Karpenter consolidation, or a rolling redeploy) — the
    # streamable-http connection then fails with "unhandled errors in a
    # TaskGroup" and surfaces as ServerUnreachableError, failing the caller
    # (e.g. an Aspen plan node, which then re-runs the whole plan and drags out
    # wall-clock). The server runs >=2 replicas behind a Service, so a fresh
    # connection routes to a healthy replica: retry connect+invoke with short
    # backoff. Connection-only — a ServerUnreachableError means the tool NEVER
    # ran, so retrying can't double-execute a side effect; a genuinely down
    # server stays unreachable across all attempts and still raises. Overridable
    # per instance via the constructor.
    _DEFAULT_CONNECT_RETRY_ATTEMPTS = 3
    _DEFAULT_CONNECT_RETRY_BASE_DELAY_S = 1.0

    def __init__(
        self,
        timeout: float = TIMEOUTS.mcp_connection,
        invocation_timeout: float = TIMEOUTS.gateway_invocation,
        connect_retry_attempts: int = _DEFAULT_CONNECT_RETRY_ATTEMPTS,
        connect_retry_base_delay: float = _DEFAULT_CONNECT_RETRY_BASE_DELAY_S,
    ):
        """Initialize the MCP connector.

        Args:
            timeout: Default timeout for connection operations in seconds.
                Configure via XYLEM_MCP_CONNECTION_TIMEOUT environment variable.
            invocation_timeout: Default timeout for tool invocations in seconds.
                Configure via XYLEM_MCP_INVOCATION_TIMEOUT environment variable.
            connect_retry_attempts: How many times to retry a tool invocation
                when the target server is unreachable (transient drain).
            connect_retry_base_delay: Base seconds for linear backoff between
                connect retries.
        """
        self.timeout = timeout
        self.invocation_timeout = invocation_timeout
        self._connect_retry_attempts = connect_retry_attempts
        self._connect_retry_base_delay = connect_retry_base_delay

    def _build_headers(
        self,
        registration: ServerRegistration,
        context: RequestContext,
    ) -> dict[str, str] | None:
        """Build HTTP headers based on auth_strategy.

        - SERVICE (default): Forward context headers (including caller's auth),
          then layer on auth_config overrides. Backward-compatible with all
          existing platform servers that validate the caller via Warden.
        - ON_BEHALF_OF_FORWARDED: Forward caller's token only — no shared credential.
          Use for external servers that need per-user identity.
        - MTLS_ON_BEHALF_OF_FORWARDED: mTLS channel + user assertion in custom header.
        - MTLS_SERVICE: mTLS channel only, no user identity.

        Both strategies that forward the caller's token refuse delegated
        executions: there is no live user session behind the token.

        Raises:
            ValueError: A user-forwarding strategy is used by a delegated
                execution.
        """
        strategy = registration.auth_strategy

        if strategy in _USER_FORWARDING_STRATEGIES and context.is_delegated:
            raise ValueError(
                f"{strategy.name} auth_strategy cannot be used with delegated "
                "executions — no live user session to forward. Use SERVICE or "
                "MTLS_SERVICE, or configure stored credentials."
            )

        if strategy == AuthStrategy.SERVICE:
            headers = context.to_headers()
            if registration.auth_config:
                if "bearer_token" in registration.auth_config:
                    headers["Authorization"] = (
                        f"Bearer {registration.auth_config['bearer_token']}"
                    )
                if "api_key" in registration.auth_config:
                    key_header = registration.auth_config.get(
                        "api_key_header", "X-API-Key"
                    )
                    headers[key_header] = registration.auth_config["api_key"]
                if "headers" in registration.auth_config:
                    headers.update(registration.auth_config["headers"])
            return headers

        headers: dict[str, str] = {}
        if context.workspace_id:
            headers[HEADER_WORKSPACE_ID] = context.workspace_id
        if context.execution_id:
            headers[HEADER_EXECUTION_ID] = context.execution_id

        if strategy == AuthStrategy.ON_BEHALF_OF_FORWARDED:
            if context.auth_token:
                headers["Authorization"] = f"Bearer {context.auth_token}"

        elif strategy == AuthStrategy.MTLS_ON_BEHALF_OF_FORWARDED:
            header_name = registration.user_identity_header
            if context.auth_token:
                headers[header_name] = context.auth_token

        elif strategy == AuthStrategy.MTLS_SERVICE:
            pass

        return headers if headers else None

    def _httpx_client_factory(
        self, registration: ServerRegistration
    ) -> Callable | None:
        """Build an httpx client factory for mTLS if auth_strategy requires it.

        Returns None for non-mTLS strategies (callers use default httpx client).
        """
        if registration.auth_strategy not in (
            AuthStrategy.MTLS_ON_BEHALF_OF_FORWARDED,
            AuthStrategy.MTLS_SERVICE,
        ):
            return None

        if not registration.auth_config:
            return None

        cert_path = registration.auth_config.get("client_cert")
        key_path = registration.auth_config.get("client_key")
        ca_bundle = registration.auth_config.get("ca_bundle", True)

        if not cert_path:
            return None

        def factory() -> httpx.AsyncClient:
            cert = (cert_path, key_path) if key_path else cert_path
            return httpx.AsyncClient(
                verify=ca_bundle,
                cert=cert,
                timeout=self.timeout,
            )

        return factory

    @asynccontextmanager
    async def _connect(
        self,
        registration: ServerRegistration,
        context: RequestContext,
        message_handler: Callable | None = None,
    ) -> AsyncGenerator[ClientSession, None]:
        """Establish a connection to an MCP server.

        Args:
            registration: Server registration with connection details.
            context: Request context for auth propagation.
            message_handler: Optional callback for handling server notifications
                (e.g., ProgressNotification). Signature matches MCP SDK's
                MessageHandlerFnT protocol.

        Yields:
            Connected and initialized ClientSession.

        Raises:
            ServerUnreachableError: If connection cannot be established.
        """
        # Only failures before the yield mean "could not connect". Once the
        # caller holds the session, whatever it raises (a read timeout, an
        # upstream HTTP error) is about the call, not reachability, and must
        # propagate with its own type.
        connected = False
        try:
            async with self._create_transport(registration, context) as (
                read_stream,
                write_stream,
                _,
            ):
                async with ClientSession(
                    read_stream,
                    write_stream,
                    message_handler=message_handler,
                ) as session:
                    await session.initialize()
                    connected = True
                    yield session
        except asyncio.CancelledError:
            logger.info(
                f"MCP connection to {registration.id} cancelled (client disconnect)",
                server_id=registration.id,
            )
            raise
        except (ServerUnreachableError, ConfigurationError):
            raise
        except Exception as e:
            if connected:
                raise
            reason = _describe_cause(e)
            logger.error(
                f"Failed to connect to server {registration.id}: {reason}",
                server_id=registration.id,
                transport=registration.transport,
            )
            raise ServerUnreachableError(registration.id, reason) from e

    @asynccontextmanager
    async def _create_transport(
        self,
        registration: ServerRegistration,
        context: RequestContext,
    ) -> AsyncGenerator[tuple, None]:
        """Create the appropriate transport based on server configuration.

        Args:
            registration: Server registration with transport type and endpoint.
            context: Request context for auth propagation.

        Yields:
            Tuple of (read_stream, write_stream, get_url_fn).

        Raises:
            ServerUnreachableError: If transport type is unsupported or
                connection fails.
        """
        transport = registration.transport
        endpoint = registration.endpoint

        # As in _connect: only pre-yield failures are transport failures.
        yielded = False
        try:
            if transport == TransportType.STDIO:
                parts = endpoint.split()
                command = parts[0]
                args = parts[1:] if len(parts) > 1 else []

                logger.warning(
                    f"Server {registration.id} uses stdio transport - trace context "
                    "cannot propagate to subprocess. Use HTTP-based transport "
                    "(sse, streamable-http) for full distributed tracing.",
                    server_id=registration.id,
                    transport=transport,
                )

                server_params = StdioServerParameters(
                    command=command,
                    args=args,
                    env=registration.auth_config.get("env")
                    if registration.auth_config
                    else None,
                )
                async with stdio_client(server_params) as streams:
                    yielded = True
                    yield streams

            elif transport == TransportType.SSE:
                headers = self._headers_or_config_error(registration, context)
                client_factory = self._httpx_client_factory(registration)
                async with sse_client(
                    url=endpoint,
                    headers=headers,
                    timeout=self.timeout,
                    **(
                        {"httpx_client_factory": client_factory}
                        if client_factory
                        else {}
                    ),
                ) as streams:
                    yielded = True
                    yield streams

            elif transport == TransportType.STREAMABLE_HTTP:
                headers = self._headers_or_config_error(registration, context)
                client_factory = self._httpx_client_factory(registration)
                async with streamablehttp_client(
                    url=endpoint,
                    headers=headers,
                    timeout=self.timeout,
                    **(
                        {"httpx_client_factory": client_factory}
                        if client_factory
                        else {}
                    ),
                ) as streams:
                    yielded = True
                    yield streams

            else:
                raise ServerUnreachableError(
                    registration.id,
                    f"Unsupported transport type: {transport}",
                )

        except (ServerUnreachableError, ConfigurationError):
            raise
        except Exception as e:
            if yielded:
                raise
            reason = _describe_cause(e)
            logger.error(
                f"Transport error for server {registration.id}: {reason}",
                server_id=registration.id,
                transport=transport,
            )
            raise ServerUnreachableError(registration.id, reason) from e

    def _headers_or_config_error(
        self, registration: ServerRegistration, context: RequestContext
    ) -> dict[str, str] | None:
        """Build headers, turning a configuration refusal into ConfigurationError.

        Args:
            registration: Server registration.
            context: Request context.

        Returns:
            The headers from ``_build_headers``.

        Raises:
            ConfigurationError: The registration's auth strategy cannot be used
                for this request (not a reachability problem).
        """
        try:
            return self._build_headers(registration, context)
        except ValueError as e:
            raise ConfigurationError(str(e)) from e

    async def list_tools(
        self,
        registration: ServerRegistration,
        context: RequestContext,
    ) -> list[ToolDefinition]:
        """Introspect a server for its available tools.

        Args:
            registration: Server registration with connection details.
            context: Request context for auth propagation.

        Returns:
            List of ToolDefinition models for all tools on the server.

        Raises:
            ServerUnreachableError: If connection fails.
        """
        logger.debug(
            f"Introspecting tools from server {registration.id}",
            server_id=registration.id,
        )

        # Introspection is read-only and idempotent, so a failure at any point
        # (even after initialize) means "could not introspect": unreachable.
        try:
            async with self._connect(registration, context) as session:
                result = await session.list_tools()
                tools = self._convert_tools(registration.id, result.tools)

                logger.info(
                    f"Retrieved {len(tools)} tools from server {registration.id}",
                    server_id=registration.id,
                    tool_count=len(tools),
                )

                return tools
        except (ServerUnreachableError, ConfigurationError):
            raise
        except Exception as e:
            reason = _describe_cause(e)
            logger.error(
                f"Failed to list tools on server {registration.id}: {reason}",
                server_id=registration.id,
            )
            raise ServerUnreachableError(registration.id, reason) from e

    def _convert_tools(
        self, server_id: str, mcp_tools: list[types.Tool]
    ) -> list[ToolDefinition]:
        """Convert MCP Tool objects to ToolDefinition models."""
        tools = []
        for mcp_tool in mcp_tools:
            annotations = None
            capabilities: list[str] = []
            if mcp_tool.annotations:
                annotations = ToolAnnotations(
                    read_only_hint=mcp_tool.annotations.readOnlyHint or False,
                    destructive_hint=mcp_tool.annotations.destructiveHint
                    if mcp_tool.annotations.destructiveHint is not None
                    else True,
                    idempotent_hint=mcp_tool.annotations.idempotentHint or False,
                    open_world_hint=mcp_tool.annotations.openWorldHint
                    if mcp_tool.annotations.openWorldHint is not None
                    else True,
                )
                capabilities = annotations.to_capabilities()

            # Workspace scope travels in MCP's ``_meta.fangorn.workspace_id``.
            # Only ``roots-mlops-capabilities`` sets this today; every other roots
            # server leaves it absent, which means globally visible.
            workspace_id: str | None = None
            meta = getattr(mcp_tool, "meta", None)
            if meta:
                fangorn_meta = meta.get("fangorn") if isinstance(meta, dict) else None
                if isinstance(fangorn_meta, dict):
                    ws = fangorn_meta.get("workspace_id")
                    if isinstance(ws, str) and ws:
                        workspace_id = ws

            tool = ToolDefinition(
                name=mcp_tool.name,
                server_id=server_id,
                title=mcp_tool.title,
                description=mcp_tool.description or "",
                input_schema=mcp_tool.inputSchema,
                output_schema=getattr(mcp_tool, "outputSchema", None),
                annotations=annotations,
                capabilities=capabilities,
                workspace_id=workspace_id,
                indexed_at=datetime.now(timezone.utc),
            )
            tools.append(tool)

        return tools

    async def invoke_tool(
        self,
        registration: ServerRegistration,
        tool_name: str,
        arguments: dict,
        context: RequestContext,
        timeout: float | None = None,
        tool_call_meta: ToolCallMeta | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> types.CallToolResult:
        """Invoke a tool on the target server.

        Args:
            registration: Server registration with connection details.
            tool_name: Name of the tool to invoke.
            arguments: Tool arguments as a dictionary.
            context: Request context for auth and tracing propagation.
            timeout: Optional timeout override for this invocation.
            tool_call_meta: Optional metadata for lineage tracking. When provided,
                passed to the MCP server via meta.client for workers to read.
            progress_callback: Optional callback for progress notifications.
                Called with (progress, total, message) when worker reports progress
                via ctx.report_progress().

        Returns:
            CallToolResult from the MCP server.

        Raises:
            ServerUnreachableError: If connecting or initializing failed. The
                request was never sent, so the tool did not run.
            ToolTimeoutError: The read timeout elapsed. The server may still
                complete the work; this is not retried.
            InvocationError: The call failed after it was sent (upstream HTTP
                error, protocol error), naming the leaf cause.
            ConfigurationError: The auth strategy cannot be used for this
                request context.
        """
        invocation_timeout = timeout or self.invocation_timeout

        logger.debug(
            f"Invoking tool {tool_name} on server {registration.id}",
            server_id=registration.id,
            tool_name=tool_name,
        )

        # Build meta dict for MCP call_tool
        # Workers read this via ToolCallMeta.from_client_meta(read_client_ctx(ctx))
        meta: dict | None = None
        if tool_call_meta:
            meta = tool_call_meta.to_mcp_meta()

        # Create message handler to capture progress notifications
        message_handler = self._create_message_handler(
            progress_callback, registration.id, tool_name
        )

        with trace_mcp_call(
            server=registration.id,
            tool=tool_name,
            context=context,
        ):
            last_error: ServerUnreachableError | None = None
            for attempt in range(self._connect_retry_attempts):
                try:
                    async with self._connect(
                        registration, context, message_handler=message_handler
                    ) as session:
                        result = await session.call_tool(
                            name=tool_name,
                            arguments=arguments,
                            read_timeout_seconds=timedelta(seconds=invocation_timeout),
                            meta=meta,
                        )

                    logger.info(
                        f"Tool {tool_name} invocation completed on server "
                        f"{registration.id}",
                        server_id=registration.id,
                        tool_name=tool_name,
                        is_error=result.isError,
                    )
                    return result
                except (ConfigurationError, ToolTimeoutError, InvocationError):
                    raise
                except ServerUnreachableError as e:
                    # Connection to the target replica failed (likely a pod being
                    # drained). A fresh connect routes through the Service to a
                    # healthy replica — retry with short backoff. Only the
                    # connection failed here, so the tool never ran: no risk of
                    # double side effects.
                    last_error = e
                    if attempt < self._connect_retry_attempts - 1:
                        delay = self._connect_retry_base_delay * (attempt + 1)
                        logger.warning(
                            f"Tool {tool_name} on {registration.id} unreachable "
                            f"(attempt {attempt + 1}/"
                            f"{self._connect_retry_attempts}), retrying in "
                            f"{delay:.0f}s: {e}",
                            server_id=registration.id,
                            tool_name=tool_name,
                        )
                        await asyncio.sleep(delay)
                except Exception as e:
                    # Raised while the session was in use: the request may have
                    # been sent, so never retry. Name the real cause instead.
                    classified = self._classify_call_failure(registration, tool_name, e)
                    logger.warning(
                        f"Tool {tool_name} on {registration.id} failed after the "
                        f"request was sent: {classified}",
                        server_id=registration.id,
                        tool_name=tool_name,
                        error_type=type(classified).__name__,
                    )
                    raise classified from e

            # All attempts hit an unreachable server — surface the last error.
            assert last_error is not None  # nosec B101
            raise last_error

    @staticmethod
    def _classify_call_failure(
        registration: ServerRegistration,
        tool_name: str,
        exc: Exception,
    ) -> Exception:
        """Name why a call that reached the server failed.

        The request may already have been sent, so the result is never a
        ServerUnreachableError (that one means "the tool never ran").

        Args:
            registration: Server the call went to.
            tool_name: Tool that was called.
            exc: Exception raised while the session was in use.

        Returns:
            ToolTimeoutError for an MCP read timeout, else InvocationError
            naming the leaf cause.
        """
        leaf = _leaf_cause(exc)
        if (
            isinstance(leaf, McpError)
            and leaf.error.code == httpx.codes.REQUEST_TIMEOUT
        ):
            return ToolTimeoutError(
                f"Tool {tool_name} on server {registration.id} timed out: "
                f"{leaf.error.message} The server may still complete the work, "
                "so check for its result before calling again.",
                details={"server_id": registration.id, "tool_name": tool_name},
            )
        reason = _describe_cause(exc)
        if isinstance(leaf, httpx.HTTPStatusError):
            reason = f"{reason} (from {registration.id})"
        return InvocationError(tool_name, registration.id, reason)

    def _create_message_handler(
        self,
        progress_callback: ProgressCallback | None,
        server_id: str,
        tool_name: str,
    ) -> Callable | None:
        """Create a message handler for MCP notifications.

        Handles ProgressNotification from workers and forwards to the
        progress_callback for persistence.

        Args:
            progress_callback: Callback to invoke on progress updates
            server_id: Server ID for logging context
            tool_name: Tool name for logging context

        Returns:
            Message handler function or None if no callback provided
        """
        if progress_callback is None:
            return None

        async def handler(
            message: (
                RequestResponder[types.ServerRequest, types.ClientResult]
                | types.ServerNotification
                | Exception
            ),
        ) -> None:
            """Handle MCP server notifications."""
            # Only handle ProgressNotification
            if isinstance(message, types.ProgressNotification):
                params = message.params
                logger.debug(
                    f"Progress notification from {server_id}/{tool_name}: "
                    f"{params.progress}/{params.total} - {params.message}",
                    server_id=server_id,
                    tool_name=tool_name,
                    progress=params.progress,
                    total=params.total,
                )
                try:
                    await progress_callback(
                        params.progress,
                        params.total,
                        params.message,
                    )
                except Exception as e:
                    logger.warning(
                        f"Progress callback failed: {e}",
                        server_id=server_id,
                        tool_name=tool_name,
                    )
            elif isinstance(message, Exception):
                logger.warning(
                    f"Exception in message stream: {message}",
                    server_id=server_id,
                    tool_name=tool_name,
                )

        return handler

    async def health_check(
        self,
        registration: ServerRegistration,
        context: RequestContext,
    ) -> HealthStatus:
        """Check server health via ping or tool list.

        Args:
            registration: Server registration with connection details.
            context: Request context for auth propagation.

        Returns:
            HEALTHY when a probe answered, DEGRADED on an unexpected failure.

        Raises:
            ServerUnreachableError: Neither probe answered, or the check timed
                out. Carries the real cause so the registry can record it.
        """
        logger.debug(
            f"Health check for server {registration.id}",
            server_id=registration.id,
        )

        try:
            async with asyncio.timeout(self.timeout):
                async with self._connect(registration, context) as session:
                    try:
                        await session.send_ping()
                        logger.debug(
                            f"Server {registration.id} responded to ping",
                            server_id=registration.id,
                        )
                        return HealthStatus.HEALTHY
                    except Exception:
                        try:
                            await session.list_tools()
                        except Exception as e:
                            # Neither probe answered: unreachable. _connect only
                            # converts pre-yield failures, so convert this one.
                            raise ServerUnreachableError(
                                registration.id, _describe_cause(e)
                            ) from e
                        logger.debug(
                            f"Server {registration.id} responded to list_tools",
                            server_id=registration.id,
                        )
                        return HealthStatus.HEALTHY

        except asyncio.TimeoutError:
            logger.warning(
                f"Health check timeout for server {registration.id}",
                server_id=registration.id,
            )
            raise ServerUnreachableError(
                registration.id, f"health check timed out after {self.timeout}s"
            ) from None

        except ServerUnreachableError as e:
            logger.warning(
                f"Server {registration.id} is unreachable: {e}",
                server_id=registration.id,
            )
            raise

        except Exception as e:
            logger.warning(
                f"Health check failed for server {registration.id}: {e}",
                server_id=registration.id,
            )
            return HealthStatus.DEGRADED
