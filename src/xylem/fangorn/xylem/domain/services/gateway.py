"""Gateway service — DEPRECATED facade.

Thin facade that delegates to RegistryService, DiscoveryService,
InvocationService, and ObjectCatalogueService. Preserved for backward
compatibility with existing callers.

New code should import the focused services directly:
    - ObjectCatalogueService: object lifecycle, resolution, persistence
    - RegistryService: server registration, health monitoring
    - DiscoveryService: tool search and listing
    - InvocationService: tool invocation with atomicity guarantee
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import TYPE_CHECKING

from fangorn.xylem.domain.interfaces import ServerRegistry
from fangorn.xylem.domain.services.catalogue import ObjectCatalogueService
from fangorn.xylem.domain.services.dataset_resolver import DatasetReferenceResolver
from fangorn.xylem.domain.services.discovery import DiscoveryService
from fangorn.xylem.domain.services.invocation import InvocationService
from fangorn.xylem.domain.services.registry import RegistryService

if TYPE_CHECKING:
    from fangorn.heartwood.models import (
        HealthStatus,
        ServerRegistration,
        ToolCallMeta,
        ToolDefinition,
        ToolInvocationResult,
        ToolOverride,
        ToolProgressEvent,
        ToolSearchResult,
    )
    from fangorn.heartwood.utils.context import RequestContext
    from fangorn.xylem.domain.interfaces import DatasetGrantCheck, ToolConnector


class GatewayService:
    """DEPRECATED — facade preserving the original GatewayService API.

    Internally delegates to focused domain services. New code should
    use ObjectCatalogueService, RegistryService, DiscoveryService,
    or InvocationService directly.
    """

    def __init__(
        self,
        registry: ServerRegistry,
        connector: "ToolConnector",
        datastore: "ObjectCatalogueService | None" = None,
        failure_threshold: int | None = 3,
        on_tools_changed: Callable[[], Awaitable[None]] | None = None,
        max_preview_chars: int | None = None,
        dataset_grant_check: DatasetGrantCheck | None = None,
    ):
        self.registry = registry
        self.connector = connector

        self._registry_service = RegistryService(
            registry, connector, failure_threshold or 3, on_tools_changed
        )
        self._discovery_service = DiscoveryService(registry)

        # Flush the discovery enumerate cache whenever the registry changes
        # (register / refresh / unregister) so a newly-registered source or a
        # dropped server shows up on the next enumerate rather than after the TTL.
        self._registry_service.add_tools_changed_listener(
            self._invalidate_discovery_cache
        )

        self._catalogue: ObjectCatalogueService | None = None
        if datastore is not None:
            self._catalogue = datastore  # type: ignore[assignment]

        self._invocation_service = InvocationService(
            self._registry_service,
            connector,
            self._catalogue,
            max_preview_chars=max_preview_chars,
            dataset_grant_check=dataset_grant_check,
        )

        # Backward compat attributes
        self.datastore = self._catalogue
        self.failure_threshold = failure_threshold

    def set_lineage_service(self, lineage_service) -> None:
        """Wire lineage recording into the invocation flow."""
        self._invocation_service.lineage = lineage_service

    def add_tools_changed_listener(
        self, callback: Callable[[], Awaitable[None]]
    ) -> None:
        """Register a listener invoked whenever the tool set changes."""
        self._registry_service.add_tools_changed_listener(callback)

    async def _notify_tools_changed(self) -> None:
        await self._registry_service._notify_tools_changed()

    async def _invalidate_discovery_cache(self) -> None:
        """Async listener adapter — flush the discovery enumerate cache.

        Registered on the registry's ``tools_changed`` signal, which awaits
        each listener; the cache flush itself is synchronous.
        """
        self._discovery_service.invalidate_cache()

    async def register_server(
        self, registration, context, introspect=True
    ) -> "ServerRegistration":
        return await self._registry_service.register_server(
            registration, context, introspect
        )

    async def refresh_server(
        self, server_id: str, context: "RequestContext"
    ) -> list["ToolDefinition"]:
        return await self._registry_service.refresh_server(server_id, context)

    async def unregister_server(self, server_id: str) -> bool:
        return await self._registry_service.unregister_server(server_id)

    async def get_server_health(
        self, server_id: str, context: "RequestContext"
    ) -> "HealthStatus":
        return await self._registry_service.get_server_health(server_id, context)

    async def check_all_health(
        self, context: "RequestContext"
    ) -> dict[str, "HealthStatus"]:
        return await self._registry_service.check_all_health(context)

    async def list_servers(
        self, tool_group: str | None = None
    ) -> list["ServerRegistration"]:
        return await self._registry_service.list_servers(tool_group)

    async def get_server(self, server_id: str) -> "ServerRegistration | None":
        return await self._registry_service.get_server(server_id)

    async def update_server(
        self,
        server_id: str,
        updates: dict[str, object],
    ) -> "ServerRegistration | None":
        return await self._registry_service.update_server(server_id, updates)

    async def count_tools_by_server(
        self,
        workspace_id: str | None = None,
        include_hidden: bool = False,
    ) -> dict[str, int]:
        return await self._registry_service.count_tools_by_server(
            workspace_id, include_hidden
        )

    async def put_tool_override(
        self,
        server_id: str,
        tool_name: str,
        override: "ToolOverride",
    ) -> bool:
        return await self._registry_service.put_tool_override(
            server_id, tool_name, override
        )

    async def delete_tool_override(self, server_id: str, tool_name: str) -> bool:
        return await self._registry_service.delete_tool_override(server_id, tool_name)

    async def list_curated_tools(
        self,
        server_id: str,
        workspace_id: str | None = None,
    ) -> list[tuple["ToolDefinition", "ToolOverride | None"]]:
        return await self._registry_service.list_curated_tools(server_id, workspace_id)

    async def get_tool_curation(
        self,
        server_id: str,
        tool_name: str,
    ) -> tuple["ToolDefinition", "ToolOverride | None"] | None:
        return await self._registry_service.get_tool_curation(server_id, tool_name)

    async def search_tools(
        self,
        query=None,
        server_id=None,
        tool_group=None,
        tool_names=None,
        capabilities=None,
        read_only=None,
        workspace_id=None,
        limit=20,
        offset=0,
        include_hidden=False,
    ) -> list["ToolSearchResult"]:
        return await self._discovery_service.search_tools(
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

    async def enumerate_tools(
        self,
        tool_group=None,
        server_id=None,
        workspace_id=None,
    ) -> list["ToolSearchResult"]:
        return await self._discovery_service.enumerate_tools(
            tool_group=tool_group,
            server_id=server_id,
            workspace_id=workspace_id,
        )

    async def list_unavailable_servers(
        self,
        tool_group: str | None = None,
        server_id: str | None = None,
        workspace_id: str | None = None,
    ) -> list["ServerRegistration"]:
        """Registered servers that are currently unreachable, scoped to the caller."""
        return await self._discovery_service.list_unavailable_servers(
            tool_group=tool_group,
            server_id=server_id,
            workspace_id=workspace_id,
        )

    async def list_tools(
        self,
        server_id: str | None = None,
        workspace_id: str | None = None,
    ) -> list["ToolDefinition"]:
        return await self._discovery_service.list_tools(server_id, workspace_id)

    @staticmethod
    def _extract_parent_dataset_ids(arguments: dict) -> list[str]:
        """Extract dataset IDs referenced in tool arguments."""
        return DatasetReferenceResolver.extract_parent_ids(arguments)

    async def invoke_tool(
        self,
        qualified_name: str,
        arguments: dict,
        context: "RequestContext",
        tool_call_meta: "ToolCallMeta | None" = None,
    ) -> "ToolInvocationResult":
        return await self._invocation_service.invoke_tool(
            qualified_name, arguments, context, tool_call_meta
        )

    async def invoke_tool_stream(
        self,
        qualified_name: str,
        arguments: dict,
        context: "RequestContext",
        tool_call_meta: "ToolCallMeta | None" = None,
    ) -> AsyncGenerator["ToolProgressEvent | ToolInvocationResult", None]:
        async for event in self._invocation_service.invoke_tool_stream(
            qualified_name, arguments, context, tool_call_meta
        ):
            yield event
