"""Xylem gateway client for tool discovery and invocation.

Provides Entmoot with access to Xylem's tool search and invocation capabilities.
Implements IToolGateway protocol from domain layer.

Requirements:
    - 6.1: Route tool invocations through Xylem Gateway
    - 10.3: Inject X-Fangorn-Workspace header on all Xylem calls
    - Zero-trust: Propagate JWT for downstream re-authentication

Context Propagation:
    Uses heartwood's contextvar pattern. RequestContext must be set via
    set_request_context() at the request boundary (AuthMiddleware or the
    worker loop). Methods use require_request_context() to get the context,
    which raises AuthenticationRequiredError if not set.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx

from fangorn.entmoot.constants import DEFAULT_TOOL_INVOCATION_TIMEOUT
from fangorn.heartwood import (
    RequestContext,
    ToolAnnotations,
    ToolDefinition,
    ToolInvocationResult,
    ToolSearchResult,
    decode_qualified_name,
)
from fangorn.heartwood.exceptions import (
    AuthenticationRequiredError,
    DependencyError,
    ErrorBody,
    ErrorCode,
    FangornError,
)
from fangorn.heartwood.exceptions.tools import (
    ToolExecutionError,
    ToolNotFoundError,
    ToolTimeoutError,
    ToolValidationError,
)
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp.http_auth_middleware import get_request_context
from fangorn.heartwood.models import (
    HealthStatus,
    PaginatedResponse,
    ServerRegistration,
    ToolProgressEvent,
    TransportType,
)


def _require_context() -> RequestContext:
    """Get RequestContext from contextvar or raise.

    Returns:
        The current RequestContext

    Raises:
        AuthenticationRequiredError: If no context is set
    """
    ctx = get_request_context()
    if ctx is None:
        raise AuthenticationRequiredError(
            "No RequestContext available - must be set at request boundary"
        )
    return ctx


def _extract_error_code(response: httpx.Response) -> str | None:
    """Read the structured ``error_code`` from an error response body, if any.

    Args:
        response: The HTTP response with status >= 400

    Returns:
        The code string, or None when the body is not an ``ErrorBody`` (a
        proxy's HTML, a bare FastAPI 404, an unrecognised code).
    """
    try:
        body = ErrorBody.parse(response.json())
    except Exception:
        return None
    return body.error_code.value if body else None


def _extract_error_detail(response: httpx.Response) -> str:
    """Extract human-readable error detail from an HTTP error response.

    Args:
        response: The HTTP response with status >= 400

    Returns:
        Error detail string extracted from response body
    """
    try:
        body = response.json()
        return body.get("detail", response.text)
    except Exception:
        return response.text or f"HTTP {response.status_code}"


def _error_from_code(
    error_code: ErrorCode, detail: str, error_details: dict[str, str]
) -> FangornError:
    """Map a structured ``ErrorCode`` to the exception class that names it.

    Args:
        error_code: The code Xylem reported for the failure.
        detail: Error detail message from the response body.
        error_details: Details attached to the exception.

    Returns:
        A FangornError subclass; the code is always preserved on it.
    """
    if error_code in (ErrorCode.TIMEOUT, ErrorCode.CAPABILITY_TIMEOUT):
        return ToolTimeoutError(detail, details=error_details, error_code=error_code)
    if error_code in (ErrorCode.VALIDATION_ERROR, ErrorCode.CAPABILITY_INPUT_ERROR):
        return ToolValidationError(detail, details=error_details, error_code=error_code)
    if error_code in (ErrorCode.TOOL_NOT_FOUND, ErrorCode.SERVER_NOT_FOUND):
        return ToolNotFoundError(detail, details=error_details, error_code=error_code)
    if error_code in (
        ErrorCode.SERVICE_UNAVAILABLE,
        ErrorCode.SERVER_UNREACHABLE,
        ErrorCode.CONNECTION_ERROR,
    ):
        return DependencyError(detail, details=error_details, error_code=error_code)
    if error_code == ErrorCode.INVOCATION_ERROR:
        return ToolExecutionError(detail, details=error_details, error_code=error_code)
    # Access denied, data unavailable, not found, rate limited, …: no dedicated
    # class, but the exact code travels on the exception so callers can branch.
    return FangornError(detail, details=error_details, error_code=error_code)


def _http_status_to_error(
    status_code: int,
    detail: str,
    operation: str,
    error_code: str | None = None,
) -> FangornError:
    """Map HTTP status code to the appropriate FangornError subclass.

    Args:
        status_code: HTTP status code (4xx or 5xx)
        detail: Error detail message from response body
        operation: The operation context (tool name or method) for error details
        error_code: Structured code from the response body. When
            present and recognised it wins over inference from the status, which
            cannot tell access-denied from data-unavailable from bad input.

    Returns:
        A FangornError subclass instance with the appropriate error_code
    """
    error_details = {"operation": operation}
    try:
        coded = ErrorCode(error_code) if error_code else None
    except ValueError:
        coded = None
    if coded is not None and coded != ErrorCode.UNKNOWN and status_code != 401:
        return _error_from_code(coded, detail, error_details)
    if status_code == 401:
        return AuthenticationRequiredError(detail)
    if status_code == 403:
        return FangornError(
            detail, details=error_details, error_code=ErrorCode.PERMISSION_DENIED
        )
    if status_code == 404:
        return ToolNotFoundError(detail, details=error_details)
    if status_code in (408, 504):
        return ToolTimeoutError(detail, details=error_details)
    if status_code == 422:
        return ToolValidationError(detail, details=error_details)
    if status_code == 429:
        return FangornError(
            detail, details=error_details, error_code=ErrorCode.RATE_LIMITED
        )
    if status_code == 500:
        return ToolExecutionError(detail, details=error_details)
    if status_code in (502, 503):
        return DependencyError(
            detail, details=error_details, error_code=ErrorCode.SERVICE_UNAVAILABLE
        )
    return FangornError(detail, details=error_details, error_code=ErrorCode.UNKNOWN)


class XylemClient:
    """Client for Xylem gateway service.

    Provides tool search and invocation for Entmoot agents.
    Implements IToolGateway protocol.

    Context is obtained from contextvar (set at request boundary).
    Headers are built using context.to_headers().

    Example:
        ```python
        # At request boundary (middleware or worker loop)
        set_request_context(context)

        # Client methods use contextvar automatically
        pool = ClientPool()
        await pool.initialize()
        xylem = XylemClient(
            base_url="http://xylem:8000",
            http_client=pool.http_client,
        )
        results = await xylem.search_tools(query="dataset")
        ```
    """

    def __init__(
        self,
        base_url: str,
        http_client: httpx.AsyncClient,
        tool_invocation_timeout: float = DEFAULT_TOOL_INVOCATION_TIMEOUT,
    ):
        """Initialize the client.

        Args:
            base_url: Xylem service URL.
            http_client: Shared HTTP client from ClientPool.
            tool_invocation_timeout: Per-request timeout for tool
                invocation calls (``invoke_tool``,
                ``invoke_tool_stream``). Must exceed Xylem's
                ``mcp_invocation_timeout`` by enough margin for gateway
                roundtrip.
        """
        self._base_url = base_url.rstrip("/")
        self._http_client = http_client
        self._tool_invocation_timeout = tool_invocation_timeout

    async def search_tools(
        self,
        query: str | None = None,
        server_id: str | None = None,
        tool_group: str | None = None,
        tool_names: list[str] | None = None,
        capabilities: list[str] | None = None,
        limit: int = 20,
    ) -> list[ToolSearchResult]:
        """Search for tools matching the query (single ranked page).

        Use :meth:`search_tools_page` when the caller must know whether the page
        is the whole result set.

        Args:
            query: Search query (regex or glob pattern)
            server_id: Optional server ID filter
            tool_group: Optional tool group filter
            tool_names: Optional list of specific tool names to filter by
            capabilities: Optional capability filter
            limit: Maximum results to return

        Returns:
            List of matching tools with server info

        Raises:
            AuthenticationRequiredError: If no RequestContext is set
        """
        page = await self.search_tools_page(
            query=query,
            server_id=server_id,
            tool_group=tool_group,
            tool_names=tool_names,
            capabilities=capabilities,
            limit=limit,
        )
        return page.items

    async def search_tools_page(
        self,
        query: str | None = None,
        server_id: str | None = None,
        tool_group: str | None = None,
        tool_names: list[str] | None = None,
        capabilities: list[str] | None = None,
        limit: int = 20,
    ) -> PaginatedResponse[ToolSearchResult]:
        """Search for tools, keeping Xylem's ``has_more``.

        Args:
            query: Search query (regex or glob pattern)
            server_id: Optional server ID filter
            tool_group: Optional tool group filter
            tool_names: Optional list of specific tool names to filter by
            capabilities: Optional capability filter
            limit: Maximum results to return

        Returns:
            The page of matches, and whether more matches exist beyond it.

        Raises:
            AuthenticationRequiredError: If no RequestContext is set
        """
        ctx = _require_context()

        params: dict[str, Any] = {"limit": limit}
        if query and query != "*":
            params["query"] = query
        if server_id:
            params["server_id"] = server_id
        if tool_group:
            params["tool_group"] = tool_group
        if tool_names:
            params["tool_names"] = ",".join(tool_names)
        if capabilities:
            params["capabilities"] = ",".join(capabilities)

        logger.debug(f"Searching tools: query={query}, limit={limit}")

        response = await self._http_client.get(
            f"{self._base_url}/api/v1/gateway/tools/search",
            params=params,
            headers=ctx.to_headers(),
        )
        if response.status_code >= 400:
            detail = _extract_error_detail(response)
            raise _http_status_to_error(
                response.status_code,
                detail,
                "search_tools",
                _extract_error_code(response),
            )

        data = response.json()
        results = self._parse_tool_results(data)

        logger.info(f"Found {len(results)} tools matching query '{query}'")
        return PaginatedResponse[ToolSearchResult](
            items=results,
            has_more=bool(data.get("has_more", False)),
        )

    async def list_unavailable_servers(
        self,
        tool_group: str | None = None,
        server_id: str | None = None,
    ) -> list[ServerRegistration]:
        """List registered servers that are currently unreachable.

        Such a server may have no tools, so ``enumerate_tools`` and
        ``search_tools`` never show it. The last error, where Xylem recorded
        one, is on ``server.last_error``; ``server.last_seen`` is when it last
        answered.

        Raises:
            AuthenticationRequiredError: If no RequestContext is set
        """
        ctx = _require_context()

        params: dict[str, Any] = {}
        if tool_group:
            params["tool_group"] = tool_group
        if server_id:
            params["server_id"] = server_id

        response = await self._http_client.get(
            f"{self._base_url}/api/v1/gateway/tools/unavailable-servers",
            params=params,
            headers=ctx.to_headers(),
        )
        if response.status_code >= 400:
            detail = _extract_error_detail(response)
            raise _http_status_to_error(
                response.status_code, detail, "list_unavailable_servers"
            )
        return [self._parse_server(item) for item in response.json().get("servers", [])]

    async def enumerate_tools(
        self,
        tool_group: str | None = None,
        server_id: str | None = None,
    ) -> list[ToolSearchResult]:
        """Enumerate the full tool set — no query, ranking, or paging.

        Backs ``data.sources`` / ``capabilities`` discovery: one call returns
        every tool matching the structural ``tool_group``/``server_id`` filters,
        so the SDK builds a complete local catalogue the agent introspects. Hits
        ``GET /gateway/tools`` (not ``/tools/search``), so it never touches the
        full-text/embedding path and cannot be truncated by pagination.

        Raises:
            AuthenticationRequiredError: If no RequestContext is set
        """
        ctx = _require_context()

        params: dict[str, Any] = {}
        if tool_group:
            params["tool_group"] = tool_group
        if server_id:
            params["server_id"] = server_id

        response = await self._http_client.get(
            f"{self._base_url}/api/v1/gateway/tools",
            params=params,
            headers=ctx.to_headers(),
        )
        if response.status_code >= 400:
            detail = _extract_error_detail(response)
            raise _http_status_to_error(
                response.status_code,
                detail,
                "enumerate_tools",
                _extract_error_code(response),
            )

        # The enumerate endpoint returns {"results": [...]}, not the paginated
        # {"items": [...]} shape; normalize so the shared parser applies.
        data = response.json()
        results = self._parse_tool_results({"items": data.get("results", [])})
        logger.info(f"Enumerated {len(results)} tools (tool_group={tool_group})")
        return results

    @staticmethod
    def _parse_server(server_data: dict) -> ServerRegistration:
        """Build a ServerRegistration from a discovery server projection."""
        last_error = server_data.get("last_error")
        last_seen = server_data.get("last_seen")
        server = ServerRegistration(
            id=server_data.get("id", ""),
            name=server_data.get("name", ""),
            endpoint=server_data.get("endpoint", ""),
            transport=TransportType(server_data.get("transport", "sse")),
            # Preserve tool_group: it is the structural classification of a
            # server ("data-layers" marks an external data connector vs an
            # in-platform compute server). The SDK uses it to enumerate the
            # data sources for ``data.sources`` — dropping it here forces the
            # keyword-guessing fallback this redesign removes.
            tool_group=server_data.get("tool_group"),
            health_status=HealthStatus(server_data.get("health_status", "unknown")),
            last_seen=datetime.fromisoformat(last_seen) if last_seen else None,
        )
        if last_error:
            server.record_error(last_error)
        return server

    def _parse_tool_results(self, data: dict) -> list[ToolSearchResult]:
        """Parse search response into ToolSearchResult objects."""
        results = []
        for item in data.get("items", []):
            tool_data = item.get("tool", {})
            server_data = item.get("server", {})

            # Preserve annotations when the endpoint sends them: the
            # ``open_world_hint`` (→ ``external`` capability) is what lets the
            # SDK enumerate external data sources deterministically instead of
            # keyword-guessing. Dropping it here is why discovery used to
            # collapse into ``catalog.search``. Tolerate either the nested
            # ``annotations`` object or the already-derived ``capabilities``.
            annotations_data = tool_data.get("annotations")
            annotations = (
                ToolAnnotations.model_validate(annotations_data)
                if isinstance(annotations_data, dict)
                else None
            )
            tool = ToolDefinition(
                name=tool_data.get("name", ""),
                server_id=tool_data.get("server_id", ""),
                title=tool_data.get("title"),
                description=tool_data.get("description", ""),
                input_schema=tool_data.get("input_schema", {}),
                output_schema=tool_data.get("output_schema"),
                annotations=annotations,
                capabilities=tool_data.get("capabilities", []),
            )

            server = self._parse_server(server_data)

            results.append(
                ToolSearchResult(
                    tool=tool,
                    server=server,
                    relevance_score=item.get("relevance_score", 1.0),
                )
            )
        return results

    async def invoke_tool(
        self,
        qualified_name: str,
        arguments: dict[str, Any],
        tool_call_id: str | None = None,
    ) -> ToolInvocationResult:
        """Invoke a tool through the gateway.

        Gateway errors (HTTP 4xx/5xx) raise typed FangornError subclasses.
        Tool errors (HTTP 200 with is_error=True) return ToolInvocationResult
        with error_code already populated by the Xylem gateway.

        Args:
            qualified_name: Fully qualified tool name (server_id.tool_name)
            arguments: Tool arguments
            tool_call_id: Optional LLM-generated tool call ID for lineage tracking

        Returns:
            ToolInvocationResult with content, error info, and persistence status

        Raises:
            AuthenticationRequiredError: If no RequestContext is set
            ToolNotFoundError: If the tool or server does not exist (HTTP 404)
            ToolValidationError: If tool input validation fails (HTTP 422)
            ToolTimeoutError: If the gateway times out (HTTP 408/504)
            ToolExecutionError: If the gateway reports invocation failure (HTTP 500)
            DependencyError: If the gateway is unavailable (HTTP 502/503)
            FangornError: For other gateway-level failures
        """
        ctx = _require_context()

        try:
            server_id, tool_name = decode_qualified_name(qualified_name)
        except ValueError as e:
            raise ToolValidationError(
                f"Invalid tool name: {qualified_name}",
                details={"tool_name": qualified_name},
            ) from e

        payload: dict[str, Any] = {
            "arguments": arguments,
        }

        if tool_call_id:
            meta: dict[str, Any] = {
                "execution_id": ctx.execution_id or "unknown",
                "workspace_id": ctx.workspace_id or "unknown",
                "tool_call_id": tool_call_id,
                "tool_name": qualified_name,
            }
            payload["tool_call_meta"] = meta

        logger.debug(f"Invoking tool: {server_id}/{tool_name}")

        response = await self._http_client.post(
            f"{self._base_url}/api/v1/gateway/tools/{server_id}/{tool_name}/invoke",
            json=payload,
            headers=ctx.to_headers(),
            timeout=self._tool_invocation_timeout,
        )

        if response.status_code >= 400:
            detail = _extract_error_detail(response)
            logger.warning(
                f"Tool {qualified_name} returned {response.status_code}: {detail}"
            )
            raise _http_status_to_error(
                response.status_code,
                detail,
                qualified_name,
                _extract_error_code(response),
            )

        result = ToolInvocationResult.model_validate(response.json())
        logger.info(f"Tool {qualified_name} invoked: is_error={result.is_error}")
        return result

    async def invoke_tool_stream(
        self,
        qualified_name: str,
        arguments: dict[str, Any],
        tool_call_id: str | None = None,
    ) -> AsyncGenerator[ToolProgressEvent | ToolInvocationResult, None]:
        """Invoke a tool with streaming progress via SSE.

        Connects to the streaming invoke endpoint and parses SSE events.
        Falls back to non-streaming invoke_tool on connection errors.

        Args:
            qualified_name: Fully qualified tool name (server_id.tool_name)
            arguments: Tool arguments
            tool_call_id: Optional tool call ID for lineage

        Yields:
            ToolProgressEvent for progress updates, then ToolInvocationResult
        """
        ctx = _require_context()

        try:
            server_id, tool_name = decode_qualified_name(qualified_name)
        except ValueError as e:
            raise ToolValidationError(
                f"Invalid tool name: {qualified_name}",
                details={"tool_name": qualified_name},
            ) from e

        payload: dict[str, Any] = {"arguments": arguments}
        if tool_call_id:
            meta: dict[str, Any] = {
                "execution_id": ctx.execution_id or "unknown",
                "workspace_id": ctx.workspace_id or "unknown",
                "tool_call_id": tool_call_id,
                "tool_name": qualified_name,
            }
            payload["tool_call_meta"] = meta

        url = f"{self._base_url}/api/v1/gateway/tools/{server_id}/{tool_name}/invoke"

        try:
            async with self._http_client.stream(
                "POST",
                url,
                json=payload,
                headers=ctx.to_headers(),
                timeout=self._tool_invocation_timeout,
            ) as response:
                if response.status_code >= 400:
                    await response.aread()
                    detail = _extract_error_detail(response)
                    raise _http_status_to_error(
                        response.status_code,
                        detail,
                        qualified_name,
                        _extract_error_code(response),
                    )

                current_event_type: str | None = None
                async for line in response.aiter_lines():
                    if line.startswith("event: "):
                        current_event_type = line[7:].strip()
                    elif line.startswith("data: "):
                        data_str = line[6:]
                        if current_event_type == "progress":
                            yield ToolProgressEvent.model_validate(json.loads(data_str))
                        elif current_event_type == "result":
                            yield ToolInvocationResult.model_validate(
                                json.loads(data_str)
                            )
                        current_event_type = None
        except httpx.ConnectError:
            logger.debug(f"Streaming connect failed for {qualified_name}, falling back")
            result = await self.invoke_tool(
                qualified_name=qualified_name,
                arguments=arguments,
                tool_call_id=tool_call_id,
            )
            yield result

    async def list_servers(self) -> list[ServerRegistration]:
        """List registered MCP servers.

        Returns:
            List of server registrations

        Raises:
            AuthenticationRequiredError: If no RequestContext is set
        """
        ctx = _require_context()

        response = await self._http_client.get(
            f"{self._base_url}/api/v1/gateway/servers",
            headers=ctx.to_headers(),
        )
        if response.status_code >= 400:
            detail = _extract_error_detail(response)
            raise _http_status_to_error(
                response.status_code,
                detail,
                "list_servers",
                _extract_error_code(response),
            )

        data = response.json()
        servers = []
        for server_data in data.get("items", []):
            servers.append(
                ServerRegistration(
                    id=server_data.get("id", ""),
                    name=server_data.get("name", ""),
                    endpoint=server_data.get("endpoint", ""),
                    transport=TransportType(server_data.get("transport", "sse")),
                    health_status=HealthStatus(
                        server_data.get("health_status", "unknown")
                    ),
                )
            )
        return servers

    async def get_server(
        self,
        server_id: str,
    ) -> ServerRegistration | None:
        """Get a specific server registration.

        Args:
            server_id: Server identifier

        Returns:
            ServerRegistration if found, None otherwise

        Raises:
            AuthenticationRequiredError: If no RequestContext is set
        """
        ctx = _require_context()

        response = await self._http_client.get(
            f"{self._base_url}/api/v1/gateway/servers/{server_id}",
            headers=ctx.to_headers(),
        )
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            detail = _extract_error_detail(response)
            raise _http_status_to_error(
                response.status_code,
                detail,
                "get_server",
                _extract_error_code(response),
            )
        server_data = response.json()
        return ServerRegistration(
            id=server_data.get("id", ""),
            name=server_data.get("name", ""),
            endpoint=server_data.get("endpoint", ""),
            transport=TransportType(server_data.get("transport", "sse")),
            health_status=HealthStatus(server_data.get("health_status", "unknown")),
        )

    async def check_health(self) -> bool:
        """Check if the gateway is healthy.

        Returns:
            True if gateway is healthy, False otherwise
        """
        try:
            response = await self._http_client.get(
                f"{self._base_url}/api/v1/health",
            )
            return response.status_code == 200
        except Exception:
            return False

    async def record_artifact_lineage(
        self,
        artifact_id: str,
        execution_ids: list[str] | None = None,
    ) -> None:
        """Record artifact lineage via Xylem's lineage service.

        POSTs the artifact id plus the authoring chat session's execution ids to
        ``/lineage/artifact``; Xylem derives the parents from the datasets those
        executions actually read (a recorded fact), so provenance is a
        query over recorded fact — never an Entmoot- or LLM-supplied dataset
        list, and never "all workspace datasets". Passing the whole session's
        ids scopes provenance to the conversation, not just the save turn; empty
        falls back server-side to this request's own execution (per-turn).
        Best-effort — swallows transport failures so a save is never broken by
        lineage bookkeeping (the artifact is already persisted before this runs).

        Raises:
            AuthenticationRequiredError: If no RequestContext is set
        """
        ctx = _require_context()
        try:
            await self._http_client.post(
                f"{self._base_url}/api/v1/lineage/artifact",
                json={
                    "artifact_id": artifact_id,
                    "execution_ids": execution_ids or [],
                },
                headers=ctx.to_headers(),
                timeout=10.0,
            )
        except Exception as e:  # noqa: BLE001 - lineage is best-effort
            logger.warning(f"Failed to record artifact lineage for {artifact_id}: {e}")

    async def get_dataset_columns(self, dataset_id: str) -> list[str] | None:
        """Get the column names of a dataset's stored data, or None if it is absent."""
        ctx = _require_context()
        response = await self._http_client.get(
            f"{self._base_url}/api/v1/datasets/{quote(dataset_id, safe='')}/schema",
            headers=ctx.to_headers(),
        )
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            detail = _extract_error_detail(response)
            raise _http_status_to_error(
                response.status_code,
                detail,
                "get_dataset_columns",
                _extract_error_code(response),
            )
        return [column["name"] for column in response.json().get("columns", [])]

    async def update_annotations(
        self,
        dataset_id: str,
        annotations: list[dict[str, str]],
    ) -> bool:
        """Update annotations on a workspace object.

        Args:
            dataset_id: Target dataset ID.
            annotations: List of {"key": ..., "value": ...} dicts.
                Keys must be in a mutable namespace (tag, label, user:*).

        Returns:
            True if successful, False otherwise.
        """
        ctx = _require_context()
        url = f"{self._base_url}/api/v1/datasets/{dataset_id}/annotations"
        try:
            response = await self._http_client.patch(
                url,
                json={"annotations": annotations},
                headers=ctx.to_headers(),
                timeout=10.0,
            )
            return response.status_code < 400
        except Exception:
            return False
