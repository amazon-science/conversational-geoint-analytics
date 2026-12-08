"""Integration tests for PostgresServerRegistry via Xylem Gateway API.

Tests the PostgreSQL registry implementation through the Xylem REST API.

Registration and unregistration run as the **platform admin**: the registry is
platform-global, so those two routes are gated on ``require_platform_admin()``
rather than a workspace scope (see
``src/xylem/fangorn/xylem/api/rest/routes/servers.py``). Reads stay on ``read``, so the
read-only tests below deliberately keep using the analyst client — that a
non-admin can still see the registry is part of the contract.

That the *gate* behaves correctly for each profile is covered separately in
``test_platform_admin_registry.py``; this module is about the registry's
storage behaviour, so it uses whichever principal each route requires.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/xylem/test_postgres_registry.py -v
"""

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


class TestServerRegistration:
    """Tests for server registration operations."""

    async def test_server_round_trip(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_workspace_id: str,
        unique_id: str,
    ) -> None:
        """Store and retrieve a server registration."""
        server_id = f"test-server-{unique_id}"
        headers = {"X-Fangorn-Workspace": admin_workspace_id}

        registration_data = {
            "id": server_id,
            "name": "Test Server",
            "endpoint": f"http://test-endpoint/{server_id}",
            "transport": "sse",
            "introspect": False,
        }

        # Register server
        register_response = await admin_client.post(
            f"{xylem_url}/gateway/servers",
            json=registration_data,
            headers=headers,
        )
        assert register_response.status_code in [200, 201], (
            f"Failed to register: {register_response.text}"
        )

        try:
            # Retrieve server
            get_response = await admin_client.get(
                f"{xylem_url}/gateway/servers/{server_id}",
                headers=headers,
            )
            assert get_response.status_code == 200

            retrieved = get_response.json()
            assert retrieved["id"] == server_id
            assert retrieved["name"] == "Test Server"
            assert retrieved["transport"] == "sse"

            # The endpoint round-trip moved to the operations facet: it is
            # operational detail, so the contract facet no longer carries it
            # (PDR-002). Asserting it here would only prove the key is absent.
            ops_response = await admin_client.get(
                f"{xylem_url}/gateway/servers/{server_id}/operations",
                headers=headers,
            )
            assert ops_response.status_code == 200, ops_response.text
            assert ops_response.json()["endpoint"] == registration_data["endpoint"]
        finally:
            await admin_client.delete(
                f"{xylem_url}/gateway/servers/{server_id}",
                headers=headers,
            )

    async def test_get_nonexistent_server_returns_404(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """Getting a nonexistent server returns 404."""
        response = await authenticated_client.get(
            f"{xylem_url}/gateway/servers/nonexistent-{unique_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 404


class TestServerDelete:
    """Tests for server deletion (cascade behavior)."""

    async def test_delete_server(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_workspace_id: str,
        unique_id: str,
    ) -> None:
        """Deleting a server removes it from the registry."""
        server_id = f"test-delete-{unique_id}"
        headers = {"X-Fangorn-Workspace": admin_workspace_id}

        # Create server
        create_response = await admin_client.post(
            f"{xylem_url}/gateway/servers",
            json={
                "id": server_id,
                "name": "Delete Test Server",
                "endpoint": f"http://test/{server_id}",
                "transport": "sse",
                "introspect": False,
            },
            headers=headers,
        )
        assert create_response.status_code in [200, 201], (
            f"Failed to register: {create_response.text}"
        )

        # try/finally like every other create-then-delete test in this module.
        # The MCP registry is platform-global and shared with concurrently
        # running component/capability jobs, so an assertion failing before the
        # delete leaked this server into it and a later listing test could see
        # the orphan. unique_id prevents collisions, not the leak.
        try:
            # Verify exists
            get_response = await admin_client.get(
                f"{xylem_url}/gateway/servers/{server_id}",
                headers=headers,
            )
            assert get_response.status_code == 200

            # Delete — the behaviour under test, so it stays in the try.
            delete_response = await admin_client.delete(
                f"{xylem_url}/gateway/servers/{server_id}",
                headers=headers,
            )
            assert delete_response.status_code in [200, 204]

            # Verify gone
            get_after = await admin_client.get(
                f"{xylem_url}/gateway/servers/{server_id}",
                headers=headers,
            )
            assert get_after.status_code == 404
        finally:
            # Best-effort: a 404 here is the success path having already deleted.
            await admin_client.delete(
                f"{xylem_url}/gateway/servers/{server_id}",
                headers=headers,
            )

    async def test_delete_nonexistent_server(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_workspace_id: str,
        unique_id: str,
    ) -> None:
        """Deleting a nonexistent server returns 404."""
        response = await admin_client.delete(
            f"{xylem_url}/gateway/servers/nonexistent-{unique_id}",
            headers={"X-Fangorn-Workspace": admin_workspace_id},
        )
        assert response.status_code == 404


class TestServerUpsert:
    """Tests for server upsert (idempotent registration)."""

    async def test_upsert_creates_single_entry(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_workspace_id: str,
        unique_id: str,
    ) -> None:
        """Registering the same server twice creates only one entry."""
        server_id = f"test-upsert-{unique_id}"
        headers = {"X-Fangorn-Workspace": admin_workspace_id}

        registration_data = {
            "id": server_id,
            "name": "Upsert Test Server",
            "endpoint": f"http://test/{server_id}",
            "transport": "sse",
            "introspect": False,
        }

        # Register first time
        response1 = await admin_client.post(
            f"{xylem_url}/gateway/servers",
            json=registration_data,
            headers=headers,
        )
        assert response1.status_code in [200, 201]

        try:
            # Register second time
            response2 = await admin_client.post(
                f"{xylem_url}/gateway/servers",
                json=registration_data,
                headers=headers,
            )
            assert response2.status_code in [200, 201]

            # List servers and count matches
            list_response = await admin_client.get(
                f"{xylem_url}/gateway/servers",
                headers=headers,
            )
            assert list_response.status_code == 200

            servers = list_response.json()
            if isinstance(servers, list):
                server_list = servers
            elif "items" in servers:
                server_list = servers["items"]
            else:
                server_list = servers.get("servers", [])
            matching = [s for s in server_list if s["id"] == server_id]
            assert len(matching) == 1, f"Expected 1 server, found {len(matching)}"
        finally:
            await admin_client.delete(
                f"{xylem_url}/gateway/servers/{server_id}",
                headers=headers,
            )

    async def test_upsert_updates_fields(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_workspace_id: str,
        unique_id: str,
    ) -> None:
        """Re-registering a server updates its fields."""
        server_id = f"test-upsert-update-{unique_id}"
        headers = {"X-Fangorn-Workspace": admin_workspace_id}

        # Register with initial name
        create_response = await admin_client.post(
            f"{xylem_url}/gateway/servers",
            json={
                "id": server_id,
                "name": "Original Name",
                "endpoint": f"http://test/{server_id}",
                "transport": "sse",
                "introspect": False,
            },
            headers=headers,
        )
        assert create_response.status_code in [200, 201], (
            f"Failed to register: {create_response.text}"
        )

        try:
            # Re-register with updated name
            update_response = await admin_client.post(
                f"{xylem_url}/gateway/servers",
                json={
                    "id": server_id,
                    "name": "Updated Name",
                    "endpoint": f"http://test/{server_id}",
                    "transport": "sse",
                    "introspect": False,
                },
                headers=headers,
            )
            assert update_response.status_code in [200, 201], (
                f"Failed to re-register: {update_response.text}"
            )

            # Verify name was updated
            get_response = await admin_client.get(
                f"{xylem_url}/gateway/servers/{server_id}",
                headers=headers,
            )
            assert get_response.status_code == 200
            assert get_response.json()["name"] == "Updated Name"
        finally:
            await admin_client.delete(
                f"{xylem_url}/gateway/servers/{server_id}",
                headers=headers,
            )


class TestServerList:
    """Tests for listing servers."""

    async def test_list_servers_returns_valid_structure(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """List servers returns valid response structure."""
        response = await authenticated_client.get(
            f"{xylem_url}/gateway/servers",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200

        data = response.json()

        # Verify response structure (supports paginated format)
        if isinstance(data, dict):
            assert "items" in data or "servers" in data, (
                "Response should have 'items' or 'servers' key"
            )
            if "items" in data:
                servers = data["items"]
            else:
                servers = data["servers"]
        else:
            servers = data

        assert isinstance(servers, list), "Servers should be a list"

        # The inventory facet carries what a server offers, not where it lives.
        # Endpoint and metadata are deliberately absent — they are on
        # /operations, behind platform admin (PDR-002) — so this asserts both
        # halves: the contract fields are present AND the plumbing is not.
        for server in servers:
            assert "id" in server, "Server missing 'id' field"
            assert "transport" in server, "Server missing 'transport' field"
            assert "health_status" in server, "Server missing 'health_status' field"
            assert "endpoint" not in server, (
                "endpoint leaked into the inventory facet — operational detail "
                "must stay on /operations"
            )
            assert "metadata" not in server, "metadata leaked into the inventory facet"

    async def test_list_includes_created_server(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_workspace_id: str,
        unique_id: str,
    ) -> None:
        """Created server appears in list."""
        server_id = f"test-list-{unique_id}"
        headers = {"X-Fangorn-Workspace": admin_workspace_id}

        create_response = await admin_client.post(
            f"{xylem_url}/gateway/servers",
            json={
                "id": server_id,
                "name": "List Test Server",
                "endpoint": f"http://test/{server_id}",
                "transport": "sse",
                "introspect": False,
            },
            headers=headers,
        )
        assert create_response.status_code in [200, 201], (
            f"Failed to register: {create_response.text}"
        )

        try:
            list_response = await admin_client.get(
                f"{xylem_url}/gateway/servers",
                headers=headers,
            )
            data = list_response.json()
            if isinstance(data, list):
                servers = data
            elif "items" in data:
                servers = data["items"]
            else:
                servers = data.get("servers", [])
            server_ids = [s["id"] for s in servers]
            assert server_id in server_ids
        finally:
            await admin_client.delete(
                f"{xylem_url}/gateway/servers/{server_id}",
                headers=headers,
            )
