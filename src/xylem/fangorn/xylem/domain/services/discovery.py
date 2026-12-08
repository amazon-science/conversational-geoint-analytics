"""Tool discovery service.

Provides tool search and listing with workspace isolation. All discovery
operations respect the caller's access scope.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import HealthStatus
from fangorn.xylem.domain.interfaces import ServerRegistry

if TYPE_CHECKING:
    from fangorn.heartwood.models import (
        ServerRegistration,
        ToolDefinition,
        ToolSearchResult,
    )

# TTL for the enumerate_tools result cache (seconds). enumerate is the default
# discovery path (``data.sources`` / ``capabilities`` introspection) and is
# called repeatedly per session with identical structural filters; each call is
# otherwise an uncached tool+server JOIN. A short TTL absorbs that burst while
# bounding staleness for the rare change that isn't caught by explicit
# invalidation (see ``invalidate_cache``).
_ENUMERATE_CACHE_TTL_SECONDS = 30.0


class DiscoveryService:
    """Tool search and listing with workspace isolation.

    Tools scoped to a workspace are only visible to callers in that
    workspace. Pure read operations — no side effects.

    ``enumerate_tools`` is cached with a short TTL and per-scope key (see that
    method). ``search_tools`` is deliberately NOT cached — it is the ranked,
    paginated, query-driven path with a large key space and no repeated-call
    profile, so a cache would mostly miss while adding staleness.
    """

    def __init__(self, registry: ServerRegistry):
        """Initialize the discovery service.

        Args:
            registry: Server registry backend for search
        """
        self.registry = registry
        # (tool_group, server_id, workspace_id) -> (expires_at, results).
        # The key includes workspace_id so a cached enumeration can never leak
        # across the workspace-isolation boundary — a different workspace is a
        # different key, not a shared entry. Invalidated wholesale on any
        # server/tool change (see ``invalidate_cache``); the TTL is only a
        # backstop for changes that bypass that signal.
        self._enumerate_cache: dict[
            tuple[str | None, str | None, str | None],
            tuple[float, list["ToolSearchResult"]],
        ] = {}

    def invalidate_cache(self) -> None:
        """Drop all cached enumerations.

        Wired to the registry's ``tools_changed`` signal (register / refresh /
        unregister) so a newly-registered source or a dropped server is visible
        on the very next enumerate, not after the TTL. Safe to call freely — it
        just clears the dict.
        """
        if self._enumerate_cache:
            logger.debug(
                "Invalidating enumerate_tools cache",
                entries=len(self._enumerate_cache),
            )
            self._enumerate_cache.clear()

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
    ) -> list["ToolSearchResult"]:
        """Search for tools matching the query.

        When ``workspace_id`` is provided, workspace-scoped tools are filtered:
        only tools with matching workspace_id or NULL (globally visible) are returned.

        Args:
            query: Search query string (natural language)
            server_id: Optional server filter to narrow results
            tool_group: Optional tool group filter
            tool_names: Optional list of specific tool names to filter by
            capabilities: Optional list of required capability tags
            read_only: Filter by read_only_hint
            workspace_id: Workspace scope for isolation. Globally visible
                tools are always included; workspace-scoped tools only
                when they match this workspace.
            limit: Maximum number of results to return
            offset: Pagination offset

        Returns:
            List of ToolSearchResult with tool, server info, and relevance
        """
        logger.debug(
            "Searching tools",
            query=query,
            server_id=server_id,
            tool_group=tool_group,
            workspace_id=workspace_id,
            limit=limit,
        )

        # Push the authorization scope into the registry so it is applied in
        # SQL, BEFORE LIMIT/OFFSET. Filtering after pagination (as this service
        # used to) lets unauthorized tools fill the early pages and silently
        # truncate the caller's own authorized catalogue — an empty post-filter
        # page reports has_more=False and halts discovery mid-catalogue.
        results = await self.registry.search_tools(
            query=query,
            server_id=server_id,
            tool_group=tool_group,
            tool_names=tool_names,
            capabilities=capabilities,
            read_only=read_only,
            workspace_id=workspace_id,
            limit=limit,
            offset=offset,
            include_hidden=include_hidden,
        )

        logger.info(
            f"Found {len(results)} tools matching query",
            query=query,
            server_id=server_id,
            result_count=len(results),
        )

        return results

    async def enumerate_tools(
        self,
        tool_group: str | None = None,
        server_id: str | None = None,
        workspace_id: str | None = None,
    ) -> list["ToolSearchResult"]:
        """Enumerate the full tool set (no query/ranking/paging).

        The default discovery path (``data.sources`` / ``capabilities``
        introspection) uses this instead of ``search_tools`` so it never touches
        the full-text/embedding machinery and cannot be truncated by pagination.
        The ``tool_group``/``server_id`` filters are structural, not
        authorization.

        Results are cached per ``(tool_group, server_id, workspace_id)`` scope
        with a short TTL and flushed on any server/tool change, so the repeated
        per-session enumerations behind ``data.sources`` don't each re-run the
        tool+server JOIN. The no-``LIMIT`` contract is unchanged: the cache
        stores the *full* result set, so it can't truncate the catalogue — it
        only avoids re-querying it.
        """
        key = (tool_group, server_id, workspace_id)
        now = time.monotonic()

        cached = self._enumerate_cache.get(key)
        if cached is not None and cached[0] > now:
            logger.debug(
                "enumerate_tools cache hit",
                tool_group=tool_group,
                server_id=server_id,
                workspace_id=workspace_id,
                result_count=len(cached[1]),
            )
            return cached[1]

        results = await self.registry.enumerate_tools(
            tool_group=tool_group,
            server_id=server_id,
            workspace_id=workspace_id,
        )
        self._enumerate_cache[key] = (now + _ENUMERATE_CACHE_TTL_SECONDS, results)
        # A tool_group enumeration that returns nothing means the SDK surface it
        # backs (data.sources / capabilities) is empty — usually because no
        # server carries that tool_group tag (the helm configmap and the SDK
        # constant drifted, or a data-source server forgot the tag). Without this
        # warning the agent just sees an empty dir() with no signal anything is
        # wrong. Only warn for a structural tool_group query (an unfiltered
        # enumerate legitimately may be empty on a bare cluster).
        if tool_group and not results:
            logger.warning(
                "enumerate_tools returned no tools for tool_group={tool_group} — "
                "the SDK surface it backs (data.sources/capabilities) will be "
                "empty. Check that servers are registered with this tool_group "
                "tag.",
                tool_group=tool_group,
            )
        return results

    async def list_unavailable_servers(
        self,
        tool_group: str | None = None,
        server_id: str | None = None,
        workspace_id: str | None = None,
    ) -> list["ServerRegistration"]:
        """List registered servers that are currently unreachable.

        A server whose introspection failed has no tools, so the tool listings
        never show it and the caller concludes the source does not exist. This
        names it instead: registered, but not answering. Servers that still
        carry tools are included too, so a listing can say why their calls fail.

        Args:
            tool_group: Optional tool group filter (the group plus ungrouped).
            server_id: Optional single-server filter.
            workspace_id: Caller's workspace. A server whose tools search would
                hide from it, or that was registered into another workspace, is
                not named.

        Returns:
            Unreachable servers, ordered by id. ``last_error`` and ``last_seen``
            on each say why and since when, where they were recorded.
        """
        servers = await self.registry.list_servers(tool_group=tool_group)
        down = sorted(
            (
                s
                for s in servers
                if s.health_status == HealthStatus.UNREACHABLE
                and (server_id is None or s.id == server_id)
            ),
            key=lambda s: s.id,
        )
        return [s for s in down if await self._may_name(s, workspace_id)]

    async def _may_name(
        self, server: "ServerRegistration", workspace_id: str | None
    ) -> bool:
        """Whether this workspace may be told the server exists.

        Never wider than tool search: a server with tools is named only if
        search would show the caller at least one of them. A server with no
        tools has nothing to judge by, so its registration decides.
        """
        if workspace_id is None:
            return True
        if not await self.registry.list_tools(server_id=server.id, include_hidden=True):
            return server.is_visible_to_workspace(workspace_id)
        visible = await self.registry.list_tools(
            server_id=server.id, workspace_id=workspace_id
        )
        return bool(visible)

    async def list_tools(
        self,
        server_id: str | None = None,
        workspace_id: str | None = None,
    ) -> list["ToolDefinition"]:
        """List tools, optionally filtered by server and/or workspace.

        Args:
            server_id: Optional server filter
            workspace_id: Optional workspace scope

        Returns:
            List of tool definitions
        """
        return await self.registry.list_tools(
            server_id=server_id,
            workspace_id=workspace_id,
        )
