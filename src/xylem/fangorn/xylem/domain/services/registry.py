"""Server registry management service.

Handles MCP server registration, health monitoring, tool introspection,
and tool-change notification callbacks.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import HealthStatus
from fangorn.heartwood.utils import validate_tool_name
from fangorn.heartwood.utils.naming import MAX_TOOL_NAME_LENGTH
from fangorn.xylem.domain.exceptions import ServerNotFoundError, ServerUnreachableError
from fangorn.xylem.domain.interfaces import ServerRegistry

if TYPE_CHECKING:
    from fangorn.heartwood.models import (
        ServerRegistration,
        ToolDefinition,
        ToolOverride,
    )
    from fangorn.heartwood.utils.context import RequestContext
    from fangorn.xylem.domain.interfaces import ToolConnector


class RegistryService:
    """Server registration and health monitoring.

    Manages the lifecycle of MCP server registrations: register, refresh,
    unregister, and health checks. Notifies listeners when the tool set changes.
    """

    def __init__(
        self,
        registry: ServerRegistry,
        connector: "ToolConnector",
        failure_threshold: int = 3,
        on_tools_changed: Callable[[], Awaitable[None]] | None = None,
    ):
        """Initialize the registry service.

        Args:
            registry: Server registry backend for persistence and search
            connector: MCP connector for server communication
            failure_threshold: Number of failures before marking unreachable
            on_tools_changed: Optional callback invoked when tools change
        """
        self.registry = registry
        self.connector = connector
        self.failure_threshold = failure_threshold
        self._tools_changed_listeners: list[Callable[[], Awaitable[None]]] = []
        if on_tools_changed is not None:
            self.add_tools_changed_listener(on_tools_changed)

    def add_tools_changed_listener(
        self, callback: Callable[[], Awaitable[None]]
    ) -> None:
        """Register a listener invoked whenever the tool set changes.

        Registering the same callback twice is a no-op.
        """
        if callback not in self._tools_changed_listeners:
            self._tools_changed_listeners.append(callback)

    async def _introspect_and_store(
        self, registration: "ServerRegistration", context: "RequestContext"
    ) -> list["ToolDefinition"]:
        """Read a server's tools and replace its stored projection with them.

        ``put_tools`` replaces the whole projection with a snapshot read
        earlier, so two overlapping reads (a publish, an invocation's
        registry-miss re-introspect) can commit in the other order and bring
        back a tool the newer read no longer saw. The claim, taken before the
        read, orders them across every Xylem process; a stale commit is
        discarded by the registry.

        Returns:
            The tools read from the server, whether or not a later read had
            already replaced them.
        """
        snapshot = await self.registry.claim_tools_snapshot(registration.id)
        tools = await self.connector.list_tools(registration, context)
        tools = self._filter_valid_tools(tools, registration.id)
        self._stamp_default_workspace(tools, registration)
        stored = await self.registry.put_tools(
            registration.id, tools, snapshot=snapshot
        )
        if not stored:
            logger.debug(
                f"Tools read from server {registration.id} were superseded by a "
                "later read; stored projection kept",
                server_id=registration.id,
                tool_count=len(tools),
            )
        return tools

    async def _notify_tools_changed(self) -> None:
        """Notify every listener that tools have changed."""
        for callback in self._tools_changed_listeners:
            try:
                await callback()
            except Exception as e:
                logger.error(f"Error in on_tools_changed callback: {e}")

    @staticmethod
    def _filter_valid_tools(
        tools: list["ToolDefinition"], server_id: str
    ) -> list["ToolDefinition"]:
        """Drop tools with invalid or over-length qualified names."""
        valid = []
        for t in tools:
            qualified = f"{server_id}_{t.name}"
            if len(qualified) <= MAX_TOOL_NAME_LENGTH and validate_tool_name(t.name):
                valid.append(t)
            else:
                logger.warning(
                    f"Skipping tool with invalid name: {t.name!r} "
                    f"(qualified {qualified!r} exceeds {MAX_TOOL_NAME_LENGTH} chars "
                    f"or contains invalid characters)",
                    server_id=server_id,
                )
        return valid

    @staticmethod
    def _stamp_default_workspace(
        tools: list["ToolDefinition"], registration: "ServerRegistration"
    ) -> None:
        """Apply the registration's default workspace to un-scoped tools.

        No-op for global servers — their tools must remain un-scoped
        regardless of how they were discovered.
        """
        if registration.metadata.get("global"):
            return
        default_ws_id = registration.metadata.get("default_workspace_id")
        if default_ws_id:
            for tool in tools:
                if tool.workspace_id is None:
                    tool.workspace_id = default_ws_id

    async def register_server(
        self,
        registration: "ServerRegistration",
        context: "RequestContext",
        introspect: bool = True,
    ) -> "ServerRegistration":
        """Register a new MCP server and optionally introspect its tools.

        A server's tools are only ever what its endpoint answers: read here
        when ``introspect`` is set, and otherwise by a later refresh or
        heartbeat. No caller supplies them.
        """
        logger.info(
            f"Registering server {registration.id}",
            server_id=registration.id,
            name=registration.name,
            introspect=introspect,
        )

        existing = await self.registry.get_server(registration.id)
        if existing:
            logger.info(
                f"Updating existing server registration {registration.id}",
                server_id=registration.id,
            )
        elif (
            context.workspace_id
            and "default_workspace_id" not in registration.metadata
            and not registration.metadata.get("global")
        ):
            registration.metadata["default_workspace_id"] = context.workspace_id

        await self.registry.put_server(registration)

        if introspect:
            try:
                discovered_tools = await self._introspect_and_store(
                    registration, context
                )

                registration.mark_reachable()
                await self.registry.put_server(registration)

                logger.info(
                    f"Indexed {len(discovered_tools)} tools from server "
                    f"{registration.id}",
                    server_id=registration.id,
                    tool_count=len(discovered_tools),
                )

                await self._notify_tools_changed()
            except ServerUnreachableError as e:
                logger.error(
                    f"Failed to introspect server {registration.id}: {e}",
                    server_id=registration.id,
                )
                # Registration is the first look: one failure is enough.
                registration.mark_failed(e, threshold=1)
                await self.registry.put_server(registration)
                raise
        else:
            logger.info(
                f"Registered server {registration.id} without introspection",
                server_id=registration.id,
            )

        return registration

    async def refresh_server(
        self, server_id: str, context: "RequestContext"
    ) -> list["ToolDefinition"]:
        """Re-introspect a server and update tool definitions.

        Every server's tools are what its endpoint answers, so a refresh always
        reads them again; an unreachable endpoint keeps the previous ones.
        """
        logger.info(f"Refreshing server {server_id}", server_id=server_id)

        registration = await self.registry.get_server(server_id)
        if not registration:
            raise ServerNotFoundError(server_id)

        try:
            tools = await self._introspect_and_store(registration, context)

            registration.mark_reachable()
            await self.registry.put_server(registration)

            logger.info(
                f"Refreshed {len(tools)} tools from server {server_id}",
                server_id=server_id,
                tool_count=len(tools),
            )

            await self._notify_tools_changed()

            # Connector output is introspected state. Re-enter through the
            # registry so every refresh consumer receives the effective view:
            # overrides merged, hidden tools removed, and workspace scope
            # enforced. Returning ``tools`` here lets direct invocation and the
            # self-refresh response bypass all three.
            return await self.registry.list_tools(
                server_id=server_id,
                workspace_id=context.workspace_id,
            )

        except ServerUnreachableError as e:
            logger.warning(
                f"Failed to refresh server {server_id}, "
                f"retaining previous definitions: {e}",
                server_id=server_id,
            )

            registration.mark_failed(e, self.failure_threshold)
            await self.registry.put_server(registration)

            return await self.registry.list_tools(server_id)

    async def unregister_server(self, server_id: str) -> bool:
        """Remove a server and its tools from the registry."""
        logger.info(f"Unregistering server {server_id}", server_id=server_id)

        deleted = await self.registry.delete_server(server_id)
        if deleted:
            logger.info(
                f"Server {server_id} unregistered",
                server_id=server_id,
            )
            await self._notify_tools_changed()
        else:
            logger.warning(f"Server {server_id} not found", server_id=server_id)

        return deleted

    async def get_server_health(
        self, server_id: str, context: "RequestContext"
    ) -> HealthStatus:
        """Get current health status for a server (active check)."""
        registration = await self.registry.get_server(server_id)
        if not registration:
            raise ServerNotFoundError(server_id)

        logger.debug(
            f"Checking health for server {server_id}",
            server_id=server_id,
        )

        try:
            status = await self.connector.health_check(registration, context)
        except ServerUnreachableError as e:
            # Keep the connector's real cause (e.g. "connection refused").
            status = HealthStatus.UNREACHABLE
            registration.mark_failed(e, self.failure_threshold)
        else:
            if status == HealthStatus.HEALTHY:
                registration.mark_reachable()
            else:
                registration.health_status = status

        await self.registry.put_server(registration)

        if status == HealthStatus.HEALTHY:
            existing_tools = await self.registry.list_tools(server_id)
            if not existing_tools:
                logger.info(
                    f"Server {server_id} is healthy but has no "
                    "tools — re-introspecting",
                    server_id=server_id,
                )
                try:
                    tools = await self._introspect_and_store(registration, context)
                    logger.info(
                        f"Re-introspected {len(tools)} tools from server {server_id}",
                        server_id=server_id,
                        tool_count=len(tools),
                    )
                    await self._notify_tools_changed()
                except ServerUnreachableError as e:
                    logger.warning(
                        f"Re-introspection failed for {server_id}: {e}",
                        server_id=server_id,
                    )
                    # Ping answered but tools/list did not: record why, or the
                    # server stays HEALTHY with no tools and nobody names it.
                    registration.mark_failed(e, threshold=1)
                    await self.registry.put_server(registration)
                    status = HealthStatus.UNREACHABLE

        logger.info(
            f"Health check for server {server_id}: {status.value}",
            server_id=server_id,
            status=status.value,
            consecutive_failures=registration.consecutive_failures,
        )

        return registration.health_status

    async def check_all_health(
        self, context: "RequestContext"
    ) -> dict[str, HealthStatus]:
        """Check health of all registered servers."""
        logger.info("Checking health of all registered servers")

        servers = await self.registry.list_servers()
        results: dict[str, HealthStatus] = {}

        for server in servers:
            try:
                status = await self.get_server_health(server.id, context)
                results[server.id] = status
            except Exception as e:
                logger.error(
                    f"Error checking health for server {server.id}: {e}",
                    server_id=server.id,
                )
                results[server.id] = HealthStatus.UNKNOWN

        healthy_count = sum(1 for s in results.values() if s == HealthStatus.HEALTHY)
        logger.info(
            f"Health check complete: {healthy_count}/{len(results)} servers healthy",
            total=len(results),
            healthy=healthy_count,
        )

        return results

    async def list_servers(
        self, tool_group: str | None = None
    ) -> list["ServerRegistration"]:
        """List all registered servers."""
        return await self.registry.list_servers(tool_group)

    async def get_server(self, server_id: str) -> "ServerRegistration | None":
        """Get a specific server registration."""
        return await self.registry.get_server(server_id)

    async def update_server(
        self,
        server_id: str,
        updates: dict[str, object],
    ) -> "ServerRegistration | None":
        """Apply a partial update to a server registration.

        No tool-change notification: this changes where a server lives and how
        it is reached, not which tools it advertises, and the invocation path
        re-reads the registration per call. An operator who wants the tool set
        re-read asks for that explicitly, via refresh.
        """
        return await self.registry.update_server(server_id, updates)

    async def count_tools_by_server(
        self,
        workspace_id: str | None = None,
        include_hidden: bool = False,
    ) -> dict[str, int]:
        """Count tools per server, for the inventory facet."""
        return await self.registry.count_tools_by_server(workspace_id, include_hidden)

    async def put_tool_override(
        self,
        server_id: str,
        tool_name: str,
        override: "ToolOverride",
    ) -> bool:
        """Curate one tool, then republish the tool set.

        The notify is here rather than at the call site on purpose. Curation
        changes what agents see, so a write that skipped it would leave the MCP
        passthrough surface serving the old definition until the next refresh —
        the same class of bug as the heartbeat that skipped the workspace stamp
        (see ``_stamp_default_workspace``).
        """
        updated = await self.registry.put_tool_override(server_id, tool_name, override)
        if updated:
            await self._notify_tools_changed()
        return updated

    async def delete_tool_override(self, server_id: str, tool_name: str) -> bool:
        """Revert one tool to what its server advertises, then republish."""
        reverted = await self.registry.delete_tool_override(server_id, tool_name)
        if reverted:
            await self._notify_tools_changed()
        return reverted

    async def list_curated_tools(
        self,
        server_id: str,
        workspace_id: str | None = None,
    ) -> list[tuple["ToolDefinition", "ToolOverride | None"]]:
        """List a server's tools as unmerged (introspected, override) pairs.

        For the tool facet, which reports what an operator changed and must
        include a hidden tool so it can be un-hidden. Callers that just want the
        tools an agent sees use ``list_tools``.
        """
        return await self.registry.list_curated_tools(server_id, workspace_id)

    async def get_tool_curation(
        self,
        server_id: str,
        tool_name: str,
    ) -> tuple["ToolDefinition", "ToolOverride | None"] | None:
        """Get one tool as an unmerged (introspected, override) pair."""
        return await self.registry.get_tool_curation(server_id, tool_name)
