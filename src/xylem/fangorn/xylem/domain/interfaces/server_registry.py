"""Server registry protocol for MCP server management."""

from typing import Protocol

from fangorn.heartwood.models import (
    ServerRegistration,
    ToolDefinition,
    ToolOverride,
    ToolSearchResult,
)

#: The ``ServerRegistration`` fields a partial update may set.
#:
#: Part of the port rather than one store's detail, so an implementation and a
#: test double cannot disagree about what is updatable.
#:
#: ``id`` is deliberately absent: it is the identity the registry routes
#: invocations by and the key tool rows reference, so changing it would orphan a
#: server's tools rather than rename the server. The observed-state fields
#: (``health_status``, ``last_seen``, ``consecutive_failures``,
#: ``registered_at``) are absent for a different reason — they are what the
#: heartbeat found, not something an operator asserts.
UPDATABLE_SERVER_FIELDS = frozenset({
    "name",
    "endpoint",
    "transport",
    "tool_group",
    "heartbeat_enabled",
    "heartbeat_interval_seconds",
    "auth_strategy",
    "auth_config",
    "user_identity_header",
    "metadata",
})

#: The ``ServerRegistration`` fields a partial update may NOT set, and why.
#:
#: Named explicitly rather than left as "whatever is not in the allowlist" so the
#: two sets together must partition the model exactly —
#: ``test_every_server_field_is_classified`` asserts that. Adding a field to
#: ``ServerRegistration`` then fails until someone decides which side it falls
#: on, which is the property an ``updatable=True`` annotation on the model would
#: have bought.
#:
#: The allowlist stays the thing the store enforces, though. Deriving updatability
#: by subtracting this set would make a new field updatable by default, and for a
#: set that decides what a PATCH may write, silence should deny rather than grant.
#: Nor does the annotation belong on the model itself: ``ServerRegistration``
#: lives in heartwood and is shared, while "may be set by Xylem's PATCH route" is
#: one service's API concern.
NOT_UPDATABLE_SERVER_FIELDS: dict[str, str] = {
    "id": (
        "identity the registry routes invocations by and tool rows reference — "
        "changing it orphans the server's tools rather than renaming the server"
    ),
    "health_status": "observed state: what the heartbeat found",
    "last_seen": "observed state: what the heartbeat found",
    "consecutive_failures": "observed state: what the heartbeat found",
    "registered_at": "observed state: set once at registration",
}


class ServerRegistry(Protocol):
    """Protocol for server registry persistence backend.

    Defines the interface for storing and retrieving MCP server registrations
    and their associated tool definitions, including full-text search.
    """

    async def list_servers(
        self, tool_group: str | None = None
    ) -> list[ServerRegistration]:
        """List all registered servers, optionally filtered by tool_group.

        Args:
            tool_group: Optional tool group filter. If provided, returns only
                servers in that group plus global servers (tool_group=None).
                If None, returns ALL servers (no filtering).

        Returns:
            List of server registrations
        """
        ...

    async def get_server(self, server_id: str) -> ServerRegistration | None:
        """Get a specific server registration.

        Args:
            server_id: The server identifier

        Returns:
            Server registration or None if not found
        """
        ...

    async def put_server(self, registration: ServerRegistration) -> None:
        """Store or update a server registration.

        Args:
            registration: Server registration to store
        """
        ...

    async def update_server(
        self,
        server_id: str,
        updates: dict[str, object],
    ) -> ServerRegistration | None:
        """Apply a partial update to one server registration.

        Distinct from ``put_server``, which is an upsert over the whole row.
        Implementations must write **only** the fields named in ``updates``: a
        caller who did not mention a field is not asserting anything about it,
        and the observed-state fields (``health_status``, ``last_seen``,
        ``consecutive_failures``) belong to the heartbeat, which writes them
        concurrently.

        ``id`` is not updatable — it is the identity the registry routes
        invocations by, and tool rows reference it.

        Args:
            server_id: The server to update.
            updates: ``ServerRegistration`` field names mapped to new values.
                An empty mapping changes nothing and is not an error.

        Returns:
            The stored registration after the update, or None if no such server.

        Raises:
            ValueError: If a field is not updatable.
        """
        ...

    async def delete_server(self, server_id: str) -> bool:
        """Delete a server registration.

        Args:
            server_id: The server identifier

        Returns:
            True if deleted, False if not found
        """
        ...

    async def list_tools(
        self,
        server_id: str | None = None,
        workspace_id: str | None = None,
        include_hidden: bool = False,
    ) -> list[ToolDefinition]:
        """List all tools, optionally filtered by server and/or workspace.

        Implementations must exclude withheld tools unless ``include_hidden``,
        and must merge overrides. Both defaults are safe-by-default for the same
        reason: this read feeds agent-facing surfaces, and a caller that forgets
        either one serves a tool an operator curated away, silently.

        Args:
            server_id: Optional server filter.
            workspace_id: Optional workspace scope. Globally visible tools
                (``workspace_id IS NULL``) are always included; when a
                workspace id is provided, tools scoped to that workspace
                are also included. ``None`` = admin view (all tools).

        Returns:
            List of tool definitions
        """
        ...

    async def enumerate_tools(
        self,
        tool_group: str | None = None,
        server_id: str | None = None,
        workspace_id: str | None = None,
    ) -> list[ToolSearchResult]:
        """Enumerate the full authorized tool set — no query, no ranking, no paging.

        The discovery-path primitive (behind ``data.sources``), deliberately
        separate from ``search_tools``: it returns every tool matching the
        structural filters in a single query with **no LIMIT/OFFSET**, so it
        cannot silently truncate the caller's catalogue. Full-text search and
        embeddings live only on ``search_tools``.

        Args:
            tool_group: Optional server tool-group filter (NULL-group servers
                are also matched, as in search).
            server_id: Optional single-server filter.
            workspace_id: Workspace scope; globally visible tools always match.

        Returns:
            ToolSearchResult list (relevance fixed at 1.0), ordered by server
            then tool name.
        """
        ...

    async def get_tool(
        self,
        server_id: str,
        tool_name: str,
    ) -> ToolDefinition | None:
        """Get one tool by its composite key.

        Returns the **effective** definition — any curated override applied.
        Implementations must merge here rather than leaving it to callers: a
        read path that forgot would serve the uncurated tool silently.

        Args:
            server_id: The server identifier
            tool_name: The tool name

        Returns:
            The effective tool definition, or None if no such tool.
        """
        ...

    async def put_tool_override(
        self,
        server_id: str,
        tool_name: str,
        override: ToolOverride,
    ) -> bool:
        """Store a curated override for one tool.

        Implementations must re-embed on the **effective** text, or semantic
        search matches wording no agent is shown. Embed only this tool: curation
        cost must not scale with the server's tool count.

        An override that would change nothing is stored as NULL, so a document
        never claims curation on a tool it does not alter.

        Returns:
            True if the tool exists and was updated, False if no such tool.
        """
        ...

    async def delete_tool_override(self, server_id: str, tool_name: str) -> bool:
        """Drop a tool's override, reverting it to what the server advertises.

        Returns:
            True if the tool exists and was reverted, False if no such tool.
        """
        ...

    async def count_tools_by_server(
        self,
        workspace_id: str | None = None,
        include_hidden: bool = False,
    ) -> dict[str, int]:
        """Count tools per server in one query.

        Args:
            workspace_id: Workspace scope; ``None`` is the administrative view.
            include_hidden: Count tools withheld by an operator. False answers
                "tools you can reach"; True gives the server's true total.

        Returns:
            Server id to count. Servers with no tools are absent from the map.
        """
        ...

    async def list_curated_tools(
        self,
        server_id: str,
        workspace_id: str | None = None,
    ) -> list[tuple[ToolDefinition, ToolOverride | None]]:
        """List a server's tools as (introspected, override) pairs.

        For callers that reason *about* curation rather than consume its result:
        a facet has to report what an operator changed, and has to include a
        hidden tool so it can be un-hidden. Everything else should use
        ``list_tools``, which returns effective definitions.

        Args:
            server_id: The server whose tools to list.
            workspace_id: Workspace scope. Globally visible tools are always
                included; ``None`` is the administrative view (every scope).

        Returns:
            Unmerged pairs, ordered by tool name.
        """
        ...

    async def get_tool_curation(
        self,
        server_id: str,
        tool_name: str,
    ) -> tuple[ToolDefinition, ToolOverride | None] | None:
        """Get one tool as an unmerged (introspected, override) pair.

        Args:
            server_id: The server identifier
            tool_name: The tool name

        Returns:
            The unmerged pair, or None if no such tool.
        """
        ...

    async def put_tools(
        self,
        server_id: str,
        tools: list[ToolDefinition],
        *,
        snapshot: int | None = None,
    ) -> bool:
        """Store tools for a server, replacing the existing set.

        Implementations must carry ``override_definition`` across that
        replacement. Every other stored column is observed state — re-read from
        the MCP server on each refresh — but a curated override is desired state
        and is the operator's, so a refresh must not silently discard it. See
        PDR-002.

        Args:
            server_id: The server identifier
            tools: List of tool definitions to store
            snapshot: Claim from :meth:`claim_tools_snapshot`, taken before
                ``tools`` was read from the server. When a later claim has
                already committed, ``tools`` is older than what is stored and is
                discarded. None stores unconditionally.

        Returns:
            True if the set was stored, False if it was discarded as stale.
        """
        ...

    async def claim_tools_snapshot(self, server_id: str) -> int | None:
        """Take the next position in a server's re-introspection order.

        Call before reading the server's tools and pass the result to
        :meth:`put_tools`. Claims are ordered across every process sharing the
        registry, so of two overlapping reads the one that began later wins,
        wherever each commits.

        Returns:
            The claim, or None if the server is not registered.
        """
        ...

    async def delete_tools(self, server_id: str) -> bool:
        """Delete all tools for a server.

        Args:
            server_id: The server identifier

        Returns:
            True if deleted, False if not found
        """
        ...

    async def search_tools(
        self,
        query: str | None = None,
        server_id: str | None = None,
        tool_group: str | None = None,
        tool_names: list[str] | None = None,
        capabilities: list[str] | None = None,
        read_only: bool | None = None,
        workspace_id: str | None = None,
        limit: int = 20,
        offset: int = 0,
        include_hidden: bool = False,
    ) -> list[ToolSearchResult]:
        """Search tools with full-text search and pagination.

        Args:
            query: Search query (natural language, supports AND/OR)
            server_id: Optional server filter to narrow results
            tool_group: Optional tool group filter
            tool_names: Optional list of specific tool names to filter by.
                When provided, only tools with names in this list are returned.
            capabilities: Optional capability filters
            read_only: If True, only return read-only tools (safe for retrieval).
                If False, only return tools that may modify data.
                If None, no filtering by read_only_hint.
            workspace_id: Optional workspace scope. Globally visible tools
                are always included; when provided, tools scoped to that
                workspace are also included. ``None`` = admin view.
            limit: Maximum results (default: 20)
            offset: Pagination offset (default: 0)

        Returns:
            List of ToolSearchResult with relevance scores (0-1 range)
        """
        ...
