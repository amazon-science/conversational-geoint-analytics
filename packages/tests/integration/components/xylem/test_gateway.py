"""Integration tests for Xylem gateway server registry.

Tests gateway server registration, discovery, and tool passthrough
against real Xylem service with PostgreSQL.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/xylem/test_gateway.py -v
"""

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.usefixtures("require_xylem"),
]


def _extract_servers(data: object) -> list:
    """Normalize the /gateway/servers payload to a list of server dicts."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        if "items" in data:
            return data["items"]
        return data.get("servers", [])
    return []


class TestServerRegistry:
    """Tests for gateway server registration."""

    async def test_list_registered_servers(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """List servers registered with the gateway — the registry is populated."""
        response = await authenticated_client.get(
            f"{xylem_url}/gateway/servers",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=30.0,
        )

        assert response.status_code == 200
        servers = _extract_servers(response.json())
        assert isinstance(servers, list)
        # A working dev/CI stack registers external MCP servers (ESRI/OGC/roots)
        # with the gateway. An EMPTY registry means registration is broken — that
        # must fail, not pass as "well, it returned a list".
        assert servers, (
            "Gateway server registry is empty — no MCP servers registered. "
            "Server registration is part of a working deployment; an empty "
            "registry is a regression."
        )
        # Every entry must be a well-formed server descriptor.
        for server in servers:
            assert isinstance(server, dict) and server.get("id"), (
                f"Malformed server entry in registry: {server}"
            )

    async def test_registered_servers_have_metadata(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """Registered servers have required metadata fields."""
        response = await authenticated_client.get(
            f"{xylem_url}/gateway/servers",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=30.0,
        )

        assert response.status_code == 200
        data = response.json()
        if isinstance(data, list):
            servers = data
        elif "items" in data:
            servers = data["items"]
        else:
            servers = data.get("servers", [])

        # Contract facet: what a server offers. endpoint/metadata are on
        # /operations behind platform admin (PDR-002), so their absence here is
        # the projection working, not a missing field.
        for server in servers:
            assert "id" in server, "Server missing id"
            assert "transport" in server, "Server missing transport"
            assert "health_status" in server, "Server missing health_status"
            assert "endpoint" not in server, "endpoint leaked into the inventory facet"


class TestExternalServerRegistration:
    """Tests for external MCP server registration with gateway.

    These tests verify that external MCP servers (OGC) are registered with the
    gateway. They require those servers to be running. The ESRI equivalent lives
    in components/roots/esri/test_registration.py.
    """

    async def test_ogc_servers_registered(
        self,
        require_ogc_usgs: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """OGC MCP servers are registered with gateway."""
        response = await authenticated_client.get(
            f"{xylem_url}/gateway/servers",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=30.0,
        )

        assert response.status_code == 200
        data = response.json()
        if isinstance(data, list):
            servers = data
        elif "items" in data:
            servers = data["items"]
        else:
            servers = data.get("servers", [])
        server_ids = [s.get("id") for s in servers]

        # Check at least one OGC server is registered
        ogc_servers = [sid for sid in server_ids if sid and "ogc" in sid.lower()]
        assert len(ogc_servers) >= 1, f"Expected OGC servers, found: {server_ids}"


class TestServerHealth:
    """Tests for gateway server health monitoring."""

    async def test_server_health_status(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """Gateway reports server health status when servers are registered."""
        response = await authenticated_client.get(
            f"{xylem_url}/gateway/servers",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=30.0,
        )

        assert response.status_code == 200
        servers = _extract_servers(response.json())

        # The registry is populated in a working stack — an empty list is a
        # registration regression, not a reason to skip the health check.
        assert servers, (
            "Gateway server registry is empty — cannot verify health status. "
            "An empty registry in a deployed stack is a regression."
        )

        # Verify servers have required structure. health_status is the field
        # this test is really about; endpoint moved to the operations facet.
        for server in servers:
            assert "id" in server, "Server missing id field"
            assert "health_status" in server, "Server missing health_status field"


class TestAuditUnscopedEndpoint:
    """The /tools/audit/unscoped admin endpoint works correctly."""

    async def test_audit_unscoped_returns_200(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_workspace_id: str,
    ) -> None:
        """A platform admin reads the report — it is gated on the platform
        role, not a workspace scope (see test_tool_curation_semantics.py for
        the workspace-manage denial)."""
        response = await admin_client.get(
            f"{xylem_url}/gateway/tools/audit/unscoped",
            headers={"X-Fangorn-Workspace": admin_workspace_id},
            timeout=30.0,
        )

        assert response.status_code == 200
        data = response.json()
        assert "total_tools" in data
        assert "unscoped_count" in data
        assert "by_server" in data
        assert isinstance(data["total_tools"], int)
        assert isinstance(data["unscoped_count"], int)
        assert isinstance(data["by_server"], dict)


class TestOutputSchemaInToolSearch:
    """output_schema is included in tool search results."""

    async def test_search_results_include_output_schema_field(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """Tool search results include output_schema (may be null)."""
        response = await authenticated_client.get(
            f"{xylem_url}/gateway/tools/search",
            params={"limit": 5},
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=30.0,
        )

        assert response.status_code == 200
        data = response.json()
        items = data.get("items", [])
        assert items, (
            "Gateway tool index is empty — server registration regression. "
            "Cannot verify the output_schema contract against an empty index; "
            "this must fail, not skip."
        )

        for item in items:
            tool = item["tool"]
            # output_schema should be present as a key (even if null)
            assert "output_schema" in tool, (
                f"Tool {tool.get('name')} missing output_schema field"
            )
