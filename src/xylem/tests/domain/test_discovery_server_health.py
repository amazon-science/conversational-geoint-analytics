"""Discovery says when a registered server is down, instead of going silent.

A server that failed introspection has no tools, so the tool listings omit it
and the agent concludes the source does not exist.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.heartwood.models import (
    HealthStatus,
    ServerRegistration,
    ToolDefinition,
    TransportType,
)
from fangorn.xylem.domain.exceptions import ServerUnreachableError
from fangorn.xylem.domain.services.discovery import DiscoveryService
from fangorn.xylem.domain.services.registry import RegistryService


def _server(
    server_id: str,
    health: HealthStatus,
    *,
    tool_group: str | None = "data-layers",
    metadata: dict | None = None,
) -> ServerRegistration:
    return ServerRegistration(
        id=server_id,
        name=server_id,
        endpoint=f"http://{server_id}/mcp",
        transport=TransportType.STREAMABLE_HTTP,
        tool_group=tool_group,
        health_status=health,
        metadata=metadata or {},
    )


def _tool(server_id: str, workspace_id: str | None) -> ToolDefinition:
    return ToolDefinition(
        name="Layer", server_id=server_id, description="d", workspace_id=workspace_id
    )


def _discovery(
    *servers: ServerRegistration, tools: dict[str, list[ToolDefinition]] | None = None
) -> DiscoveryService:
    """Discovery over fixed servers; ``tools`` maps server id to its tools."""
    tools = tools or {}

    async def list_tools(server_id=None, workspace_id=None, include_hidden=False):
        return [
            t
            for t in tools.get(server_id, [])
            if workspace_id is None or t.workspace_id in (None, workspace_id)
        ]

    registry = MagicMock()
    registry.claim_tools_snapshot = AsyncMock(return_value=None)
    registry.list_servers = AsyncMock(return_value=list(servers))
    registry.list_tools = list_tools
    return DiscoveryService(registry)


class TestListUnavailableServers:
    @pytest.mark.asyncio
    async def test_names_only_unreachable_servers(self):
        discovery = _discovery(
            _server("up", HealthStatus.HEALTHY),
            _server("down", HealthStatus.UNREACHABLE),
            _server("wobbly", HealthStatus.DEGRADED),
            _server("new", HealthStatus.UNKNOWN),
        )

        found = await discovery.list_unavailable_servers()

        assert [s.id for s in found] == ["down"]

    @pytest.mark.asyncio
    async def test_forwards_tool_group_and_filters_server_id(self):
        discovery = _discovery(
            _server("a", HealthStatus.UNREACHABLE),
            _server("b", HealthStatus.UNREACHABLE),
        )

        found = await discovery.list_unavailable_servers(
            tool_group="data-layers", server_id="b"
        )

        assert [s.id for s in found] == ["b"]
        discovery.registry.list_servers.assert_awaited_once_with(
            tool_group="data-layers"
        )

    @pytest.mark.asyncio
    async def test_does_not_name_another_workspaces_server(self):
        discovery = _discovery(
            _server(
                "mine",
                HealthStatus.UNREACHABLE,
                metadata={"default_workspace_id": "ws-1"},
            ),
            _server(
                "theirs",
                HealthStatus.UNREACHABLE,
                metadata={"default_workspace_id": "ws-2"},
            ),
            _server(
                "shared",
                HealthStatus.UNREACHABLE,
                metadata={"default_workspace_id": "ws-2", "global": True},
            ),
            _server("platform", HealthStatus.UNREACHABLE),
        )

        found = await discovery.list_unavailable_servers(workspace_id="ws-1")

        assert [s.id for s in found] == ["mine", "platform", "shared"]

    @pytest.mark.asyncio
    async def test_never_names_a_server_whose_tools_search_would_hide(self):
        """The isolation boundary: a server with no workspace key in its
        metadata but tools scoped to ws-2 is hidden from ws-1 by tool search,
        so this listing must not reveal it either."""
        discovery = _discovery(
            _server("scoped", HealthStatus.UNREACHABLE),
            _server("shared", HealthStatus.UNREACHABLE),
            tools={
                "scoped": [_tool("scoped", "ws-2")],
                "shared": [_tool("shared", None)],
            },
        )

        for_ws1 = await discovery.list_unavailable_servers(workspace_id="ws-1")
        for_ws2 = await discovery.list_unavailable_servers(workspace_id="ws-2")
        admin = await discovery.list_unavailable_servers()

        assert [s.id for s in for_ws1] == ["shared"]
        assert [s.id for s in for_ws2] == ["scoped", "shared"]
        assert [s.id for s in admin] == ["scoped", "shared"]

    @pytest.mark.asyncio
    async def test_carries_last_error_and_last_seen(self):
        down = _server("down", HealthStatus.UNREACHABLE)
        down.record_error("Connection refused")
        down.last_seen = datetime(2026, 11, 16, 9, 0, tzinfo=timezone.utc)

        (found,) = await _discovery(down).list_unavailable_servers()

        assert found.last_error == "Connection refused"
        assert found.last_seen == down.last_seen


class TestRegistrationRecordsWhyItFailed:
    @staticmethod
    def _service(connector: MagicMock) -> tuple[RegistryService, MagicMock]:
        registry = MagicMock()
        registry.claim_tools_snapshot = AsyncMock(return_value=None)
        registry.get_server = AsyncMock(return_value=None)
        registry.put_server = AsyncMock()
        registry.put_tools = AsyncMock()
        registry.list_tools = AsyncMock(return_value=[])
        return RegistryService(registry=registry, connector=connector), registry

    @pytest.mark.asyncio
    async def test_failed_introspection_keeps_the_error_on_the_registration(self):
        connector = MagicMock()
        connector.list_tools = AsyncMock(
            side_effect=ServerUnreachableError("down", "Connection refused")
        )
        service, registry = self._service(connector)

        with pytest.raises(ServerUnreachableError):
            await service.register_server(
                _server("down", HealthStatus.UNKNOWN), MagicMock()
            )

        stored = registry.put_server.await_args.args[0]
        assert stored.health_status == HealthStatus.UNREACHABLE
        assert "Connection refused" in stored.last_error

    @pytest.mark.asyncio
    async def test_recovery_clears_the_error(self):
        connector = MagicMock()
        connector.list_tools = AsyncMock(return_value=[])
        service, registry = self._service(connector)
        server = _server("back", HealthStatus.UNREACHABLE)
        server.record_error("Connection refused")
        registry.get_server = AsyncMock(return_value=server)

        await service.refresh_server("back", MagicMock())

        assert server.health_status == HealthStatus.HEALTHY
        assert server.last_error is None

    def test_error_text_is_bounded(self):
        server = _server("down", HealthStatus.UNREACHABLE)
        server.record_error("x" * 5000)
        assert len(server.last_error) <= 300


class TestARunningServerThatStopsAnswering:
    @pytest.mark.asyncio
    async def test_refresh_failures_record_the_error_and_cross_the_threshold(self):
        connector = MagicMock()
        connector.list_tools = AsyncMock(
            side_effect=ServerUnreachableError("srv", "Connection refused")
        )
        registry = MagicMock()
        registry.claim_tools_snapshot = AsyncMock(return_value=None)
        server = _server("srv", HealthStatus.HEALTHY)
        registry.get_server = AsyncMock(return_value=server)
        registry.put_server = AsyncMock()
        registry.list_tools = AsyncMock(return_value=[])
        service = RegistryService(
            registry=registry, connector=connector, failure_threshold=2
        )

        await service.refresh_server("srv", MagicMock())
        assert server.health_status == HealthStatus.DEGRADED
        assert "Connection refused" in server.last_error

        await service.refresh_server("srv", MagicMock())
        assert server.health_status == HealthStatus.UNREACHABLE
        assert "Connection refused" in server.last_error

    @pytest.mark.asyncio
    async def test_a_failed_health_check_records_the_real_cause(self):
        connector = MagicMock()
        connector.health_check = AsyncMock(
            side_effect=ServerUnreachableError("srv", "connection refused")
        )
        registry = MagicMock()
        registry.claim_tools_snapshot = AsyncMock(return_value=None)
        server = _server("srv", HealthStatus.HEALTHY)
        server.mark_failed("HTTP 401: nope", threshold=5)
        registry.get_server = AsyncMock(return_value=server)
        registry.put_server = AsyncMock()
        service = RegistryService(registry=registry, connector=connector)

        await service.get_server_health("srv", MagicMock())

        assert "connection refused" in server.last_error
        assert "could not reach" not in server.last_error

    @pytest.mark.asyncio
    async def test_ping_ok_but_tools_list_fails_is_listed_as_unavailable(self):
        connector = MagicMock()
        connector.health_check = AsyncMock(return_value=HealthStatus.HEALTHY)
        connector.list_tools = AsyncMock(
            side_effect=ServerUnreachableError("srv", "HTTP 500: tools broke")
        )
        server = _server("srv", HealthStatus.HEALTHY)
        registry = MagicMock()
        registry.claim_tools_snapshot = AsyncMock(return_value=None)
        registry.get_server = AsyncMock(return_value=server)
        registry.put_server = AsyncMock()
        registry.list_tools = AsyncMock(return_value=[])
        registry.list_servers = AsyncMock(return_value=[server])
        service = RegistryService(registry=registry, connector=connector)

        health = await service.get_server_health("srv", MagicMock())

        assert health == HealthStatus.UNREACHABLE
        found = await DiscoveryService(registry).list_unavailable_servers()
        assert [s.id for s in found] == ["srv"]
        assert "HTTP 500: tools broke" in found[0].last_error


class TestMarkingHealth:
    """One place owns the health fields, so they cannot disagree."""

    def test_mark_failed_counts_to_the_threshold(self):
        server = _server("srv", HealthStatus.HEALTHY)

        server.mark_failed("boom", threshold=2)
        assert server.health_status == HealthStatus.DEGRADED
        server.mark_failed("boom again", threshold=2)

        assert server.health_status == HealthStatus.UNREACHABLE
        assert server.consecutive_failures == 2
        assert server.last_error == "boom again"

    def test_mark_reachable_resets_all_of_it(self):
        server = _server("srv", HealthStatus.UNREACHABLE)
        server.mark_failed("boom", threshold=1)

        server.mark_reachable()

        assert server.health_status == HealthStatus.HEALTHY
        assert server.consecutive_failures == 0
        assert server.last_error is None
        assert server.last_seen is not None


class TestInvocationKeepsTheErrorInStep:
    """A call that fails or succeeds moves health and ``last_error`` together."""

    @staticmethod
    def _service():
        from types import SimpleNamespace

        from fangorn.xylem.domain.services.invocation import InvocationService

        service = InvocationService.__new__(InvocationService)
        registry = MagicMock()
        registry.claim_tools_snapshot = AsyncMock(return_value=None)
        registry.put_server = AsyncMock()
        service.registry_service = SimpleNamespace(
            registry=registry, failure_threshold=2
        )
        return service

    @pytest.mark.asyncio
    async def test_failed_calls_record_the_error_and_cross_the_threshold(self):
        service = self._service()
        server = _server("srv", HealthStatus.HEALTHY)

        await service._degrade_server_health(server, ServerUnreachableError("srv", "x"))
        assert server.health_status == HealthStatus.DEGRADED
        await service._degrade_server_health(server, ServerUnreachableError("srv", "y"))

        assert server.health_status == HealthStatus.UNREACHABLE
        assert "y" in server.last_error

    @pytest.mark.asyncio
    async def test_a_successful_call_clears_the_error(self):
        service = self._service()
        server = _server("srv", HealthStatus.UNREACHABLE)
        server.mark_failed("old incident", threshold=1)

        await service._mark_server_healthy(server)

        assert server.health_status == HealthStatus.HEALTHY
        assert server.last_error is None
