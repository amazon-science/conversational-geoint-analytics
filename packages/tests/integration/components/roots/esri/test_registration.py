"""ESRI connector registration with the Xylem gateway.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/roots/esri/test_registration.py -v
"""

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


class TestEsriRegistration:
    """ESRI MCP servers are registered with the gateway."""

    async def test_esri_servers_registered(
        self,
        require_roots_geospatial_esri_1: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """ESRI MCP servers are registered with gateway."""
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

        # Check at least one ESRI server is registered
        esri_servers = [sid for sid in server_ids if sid and "esri" in sid.lower()]
        assert len(esri_servers) >= 1, f"Expected ESRI servers, found: {server_ids}"
