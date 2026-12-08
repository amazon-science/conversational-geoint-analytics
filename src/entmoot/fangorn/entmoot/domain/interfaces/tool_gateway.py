"""Tool gateway protocol for tool discovery and invocation.

Defines the interface for interacting with the Xylem Gateway service
for tool search and invocation operations.

Context Propagation:
    Implementations use heartwood's contextvar pattern. RequestContext
    must be set via set_request_context() at the request boundary.
    Methods will raise AuthenticationRequiredError if context is not set.
"""

from collections.abc import AsyncGenerator
from typing import Any, Protocol

from fangorn.heartwood.models import (
    PaginatedResponse,
    ServerRegistration,
    ToolInvocationResult,
    ToolProgressEvent,
    ToolSearchResult,
)


class IToolGateway(Protocol):
    """Domain interface for tool discovery and invocation.

    Provides access to MCP tools through the Xylem Gateway.
    Infrastructure layer provides concrete implementations.

    Context is obtained from contextvar (set at request boundary).
    This follows the OTEL pattern for automatic context propagation.

    Requirements:
        - 6.1: Route tool invocations through Xylem Gateway
        - 6.2: Resolve tool group references against Gateway registry
    """

    async def search_tools(
        self,
        query: str | None = None,
        server_id: str | None = None,
        tool_group: str | None = None,
        tool_names: list[str] | None = None,
        capabilities: list[str] | None = None,
        limit: int = 20,
    ) -> list[ToolSearchResult]:
        """Search for tools matching the query.

        Searches the Gateway registry for tools matching the given criteria.
        Per Requirement 6.2, resolves tool group references.

        Args:
            query: Search query (regex or glob pattern)
            server_id: Optional server ID filter (e.g., "roots-platform-analytics").
                Preferred over tool_group for reliable filtering since
                tool_group assignment is not yet implemented on servers.
            tool_group: Optional tool group filter (e.g., "data-layers").
                Servers with tool_group=NULL are always included.
                Servers with a specific tool_group are only included
                when that group is explicitly requested.
            tool_names: Optional list of specific tool names to filter by
            capabilities: Optional capability filter
            limit: Maximum results to return

        Returns:
            List of matching tools with server info and relevance scores

        Raises:
            AuthenticationRequiredError: If no RequestContext is set
        """
        ...

    async def search_tools_page(
        self,
        query: str | None = None,
        server_id: str | None = None,
        tool_group: str | None = None,
        tool_names: list[str] | None = None,
        capabilities: list[str] | None = None,
        limit: int = 20,
    ) -> PaginatedResponse[ToolSearchResult]:
        """Search like ``search_tools``, and say whether the page is everything.

        Returns:
            The page of matches plus ``has_more``, so
            a caller can tell "top N" from "all".

        Raises:
            AuthenticationRequiredError: If no RequestContext is set
        """
        ...

    async def list_unavailable_servers(
        self,
        tool_group: str | None = None,
        server_id: str | None = None,
    ) -> list[ServerRegistration]:
        """List registered servers that are currently unreachable.

        They may have no tools, so ``enumerate_tools`` and ``search_tools``
        never show them. ``last_error`` and ``last_seen`` say why and since when,
        where recorded.

        Raises:
            AuthenticationRequiredError: If no RequestContext is set
        """
        ...

    async def enumerate_tools(
        self,
        tool_group: str | None = None,
        server_id: str | None = None,
    ) -> list[ToolSearchResult]:
        """Enumerate the full authorized tool set — no query, ranking, or paging.

        The default discovery primitive behind ``data.sources``: it returns
        every authorized tool matching the structural filters in one call, so
        the agent introspects a complete local catalogue (``dir()``/``help()``)
        without touching the full-text/embedding search path. No pagination, so
        it cannot silently truncate the catalogue.

        Args:
            tool_group: Optional server tool-group filter (e.g. ``data-layers``).
            server_id: Optional single-server filter.

        Returns:
            List of tools with server info (relevance fixed at 1.0).

        Raises:
            AuthenticationRequiredError: If no RequestContext is set
        """
        ...

    async def invoke_tool(
        self,
        qualified_name: str,
        arguments: dict[str, Any],
        tool_call_id: str | None = None,
    ) -> ToolInvocationResult:
        """Invoke a tool through the gateway.

        Routes the invocation through Xylem Gateway per Requirement 6.1.
        The workspace_id is taken from context for data isolation.

        Args:
            qualified_name: Fully qualified tool name (server_id.tool_name)
            arguments: Tool arguments
            tool_call_id: Optional LLM-generated tool call ID for lineage tracking.
                When provided, workers use this as the dataset ID.

        Returns:
            ToolInvocationResult with content, error info, and persistence status.
            HTTP 200 responses with is_error=True are returned (tool ran but failed).

        Raises:
            AuthenticationRequiredError: If no RequestContext is set
            ToolNotFoundError: If the tool or server does not exist
            ToolTimeoutError: If the gateway times out
            ToolExecutionError: If the gateway reports invocation failure
            ToolValidationError: If tool input validation fails
            FangornError: For other gateway-level failures (rate limiting, etc.)
        """
        ...

    async def invoke_tool_stream(
        self,
        qualified_name: str,
        arguments: dict[str, Any],
        tool_call_id: str | None = None,
    ) -> AsyncGenerator[ToolProgressEvent | ToolInvocationResult, None]:
        """Invoke a tool with streaming progress events.

        Yields ToolProgressEvent during execution and a final
        ToolInvocationResult when the tool completes.

        Args:
            qualified_name: Fully qualified tool name (server_id.tool_name)
            arguments: Tool arguments
            tool_call_id: Optional LLM-generated tool call ID

        Yields:
            ToolProgressEvent for progress updates, then ToolInvocationResult
        """
        ...
        # Make it a generator
        yield  # type: ignore[misc]  # pragma: no cover

    async def list_servers(self) -> list[ServerRegistration]:
        """List registered MCP servers.

        Returns all servers registered with the Gateway,
        including their health status.

        Returns:
            List of server registrations

        Raises:
            AuthenticationRequiredError: If no RequestContext is set
        """
        ...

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
        ...

    async def check_health(self) -> bool:
        """Check if the gateway is healthy.

        Per Requirement 6.5, agents should fail gracefully
        when gateway is unavailable.

        Note: Health check doesn't require auth context.

        Returns:
            True if gateway is healthy, False otherwise
        """
        ...

    async def record_artifact_lineage(
        self,
        artifact_id: str,
        execution_ids: list[str] | None = None,
    ) -> None:
        """Record lineage edges for an authored artifact.

        Calls Xylem's lineage service directly (not via a tool return) with the
        artifact id and the authoring session's execution ids. Xylem derives the
        parents from the datasets those executions actually READ — a fact
        recorded when each call handed the data back — so the parent ids can
        never originate from Entmoot or from model output. ``execution_ids``
        scopes provenance to the whole conversation; empty falls back to this
        request's execution. Best-effort — implementations should not raise on
        transport failure so a save is never broken.

        Args:
            artifact_id: The saved artifact's id.
            execution_ids: Execution ids of the authoring chat session.
        """
        ...

    async def get_dataset_columns(self, dataset_id: str) -> list[str] | None:
        """Get the column names of a dataset's stored data, or None if it is absent.

        Read from the data itself, so it holds whether or not the dataset's
        producer declared a schema. Resolved in the request's workspace and the
        workspaces it can read.

        Raises:
            AuthenticationRequiredError: If no RequestContext is set
            FangornError: If the catalogue refuses the lookup, or the dataset has
                no stored data to read
        """
        ...


__all__ = ["IToolGateway"]
