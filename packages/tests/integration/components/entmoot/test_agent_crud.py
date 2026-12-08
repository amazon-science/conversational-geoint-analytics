"""Integration tests for agent CRUD operations against real PostgreSQL.

Tests agent create, read, update, delete operations through the Entmoot API.
Validates versioning behavior and soft deletion.

Requirements:
    - 1.1: Store agent with unique identifier, name, description, capability set
    - 1.3: Version definitions and maintain history on update
    - 1.4: Soft deletion retaining definition for audit trail

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/entmoot/test_agent_crud.py -v
"""

import uuid

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


class TestAgentCreate:
    """Tests for agent creation (Requirement 1.1)."""

    async def test_create_agent_returns_201(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        sample_agent_data: dict,
    ) -> None:
        """Creating an agent returns 201 with all fields."""
        response = await authenticated_client.post(
            f"{entmoot_url}/agents",
            json=sample_agent_data,
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 201
        created = response.json()
        assert created["id"] == sample_agent_data["id"]
        assert created["name"] == sample_agent_data["name"]
        assert created["description"] == sample_agent_data["description"]
        assert created["system_prompt"] == sample_agent_data["system_prompt"]
        assert created["version"] == 1

        # Cleanup
        await authenticated_client.delete(
            f"{entmoot_url}/agents/{sample_agent_data['id']}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )


class TestAgentCreateFailureModes:
    """Failure mode tests for agent creation."""

    @pytest.mark.failure_mode
    async def test_create_duplicate_agent_returns_409(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        sample_agent_data: dict,
    ) -> None:
        """Creating an agent with duplicate ID returns 409 Conflict."""
        headers = {"X-Fangorn-Workspace": workspace_id}

        # Create first agent
        response1 = await authenticated_client.post(
            f"{entmoot_url}/agents",
            json=sample_agent_data,
            headers=headers,
        )
        assert response1.status_code == 201

        try:
            # Attempt duplicate creation
            response2 = await authenticated_client.post(
                f"{entmoot_url}/agents",
                json=sample_agent_data,
                headers=headers,
            )
            assert response2.status_code == 409
        finally:
            await authenticated_client.delete(
                f"{entmoot_url}/agents/{sample_agent_data['id']}",
                headers=headers,
            )

    @pytest.mark.failure_mode
    async def test_create_agent_without_auth_returns_401(
        self,
        http_client: httpx.AsyncClient,
        entmoot_url: str,
        sample_agent_data: dict,
    ) -> None:
        """Creating an agent without authentication returns 401."""
        response = await http_client.post(
            f"{entmoot_url}/agents",
            json=sample_agent_data,
        )
        assert response.status_code == 401

    @pytest.mark.failure_mode
    async def test_create_agent_without_workspace_uses_default(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        sample_agent_data: dict,
        workspace_id: str,
    ) -> None:
        """Creating an agent without workspace header uses user's default workspace."""
        response = await authenticated_client.post(
            f"{entmoot_url}/agents",
            json=sample_agent_data,
            # No X-Fangorn-Workspace header - should use default from token
        )
        # API uses user's default workspace from token
        assert response.status_code == 201

        # Cleanup
        await authenticated_client.delete(
            f"{entmoot_url}/agents/{sample_agent_data['id']}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )


class TestAgentRead:
    """Tests for agent retrieval."""

    async def test_get_agent_returns_200(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        test_agent: dict,
    ) -> None:
        """Retrieving an existing agent returns 200 with all fields."""
        response = await authenticated_client.get(
            f"{entmoot_url}/agents/{test_agent['id']}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 200
        retrieved = response.json()
        assert retrieved["id"] == test_agent["id"]
        assert retrieved["name"] == test_agent["name"]

    async def test_list_agents_returns_200(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        test_agent: dict,
    ) -> None:
        """Listing agents returns 200 with created agent included."""
        response = await authenticated_client.get(
            f"{entmoot_url}/agents",
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 200
        agents = response.json()
        if isinstance(agents, list):
            agent_list = agents
        elif "items" in agents:
            agent_list = agents["items"]
        else:
            agent_list = agents.get("agents", [])
        agent_ids = [a["id"] for a in agent_list]
        assert test_agent["id"] in agent_ids


class TestAgentReadFailureModes:
    """Failure mode tests for agent retrieval."""

    @pytest.mark.failure_mode
    async def test_get_nonexistent_agent_returns_404(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Retrieving a nonexistent agent returns 404."""
        response = await authenticated_client.get(
            f"{entmoot_url}/agents/nonexistent-{uuid.uuid4().hex}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 404

    @pytest.mark.failure_mode
    async def test_get_agent_without_auth_returns_401(
        self,
        http_client: httpx.AsyncClient,
        entmoot_url: str,
        test_agent: dict,
    ) -> None:
        """Retrieving an agent without authentication returns 401."""
        response = await http_client.get(
            f"{entmoot_url}/agents/{test_agent['id']}",
        )
        assert response.status_code == 401


class TestAgentUpdate:
    """Tests for agent update and versioning (Requirement 1.3)."""

    async def test_update_agent_increments_version(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        test_agent: dict,
    ) -> None:
        """Updating an agent increments its version number."""
        initial_version = test_agent["version"]

        response = await authenticated_client.put(
            f"{entmoot_url}/agents/{test_agent['id']}",
            json={"name": "Updated Agent Name"},
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 200
        updated = response.json()
        assert updated["version"] == initial_version + 1
        assert updated["name"] == "Updated Agent Name"

    async def test_multiple_updates_increment_version_sequentially(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        test_agent: dict,
    ) -> None:
        """Multiple updates each increment the version."""
        headers = {"X-Fangorn-Workspace": workspace_id}

        update1 = await authenticated_client.put(
            f"{entmoot_url}/agents/{test_agent['id']}",
            json={"name": "Update 1"},
            headers=headers,
        )
        assert update1.status_code == 200
        version1 = update1.json()["version"]

        update2 = await authenticated_client.put(
            f"{entmoot_url}/agents/{test_agent['id']}",
            json={"name": "Update 2"},
            headers=headers,
        )
        assert update2.status_code == 200
        version2 = update2.json()["version"]

        assert version2 == version1 + 1


class TestAgentUpdateFailureModes:
    """Failure mode tests for agent updates."""

    @pytest.mark.failure_mode
    async def test_update_nonexistent_agent_returns_404(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Updating a nonexistent agent returns 404."""
        response = await authenticated_client.put(
            f"{entmoot_url}/agents/nonexistent-{uuid.uuid4().hex}",
            json={"name": "New Name"},
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 404


class TestAgentDelete:
    """Tests for agent soft deletion (Requirement 1.4)."""

    async def test_delete_agent_returns_204(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        sample_agent_data: dict,
    ) -> None:
        """Deleting an agent returns 204 No Content."""
        headers = {"X-Fangorn-Workspace": workspace_id}

        # Create agent for this test
        create_response = await authenticated_client.post(
            f"{entmoot_url}/agents",
            json=sample_agent_data,
            headers=headers,
        )
        assert create_response.status_code == 201

        # Delete agent
        delete_response = await authenticated_client.delete(
            f"{entmoot_url}/agents/{sample_agent_data['id']}",
            headers=headers,
        )
        assert delete_response.status_code == 204

    async def test_deleted_agent_not_retrievable(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        sample_agent_data: dict,
    ) -> None:
        """Deleted agent returns 404 on subsequent GET."""
        headers = {"X-Fangorn-Workspace": workspace_id}

        # Create and delete agent
        await authenticated_client.post(
            f"{entmoot_url}/agents",
            json=sample_agent_data,
            headers=headers,
        )
        await authenticated_client.delete(
            f"{entmoot_url}/agents/{sample_agent_data['id']}",
            headers=headers,
        )

        # Verify not retrievable
        get_response = await authenticated_client.get(
            f"{entmoot_url}/agents/{sample_agent_data['id']}",
            headers=headers,
        )
        assert get_response.status_code == 404

    async def test_deleted_agent_excluded_from_list(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        sample_agent_data: dict,
    ) -> None:
        """Deleted agents are excluded from list results."""
        headers = {"X-Fangorn-Workspace": workspace_id}

        # Create and delete agent
        await authenticated_client.post(
            f"{entmoot_url}/agents",
            json=sample_agent_data,
            headers=headers,
        )
        await authenticated_client.delete(
            f"{entmoot_url}/agents/{sample_agent_data['id']}",
            headers=headers,
        )

        # Verify not in list
        list_response = await authenticated_client.get(
            f"{entmoot_url}/agents",
            headers=headers,
        )
        assert list_response.status_code == 200
        agents = list_response.json()
        if isinstance(agents, list):
            agent_list = agents
        elif "items" in agents:
            agent_list = agents["items"]
        else:
            agent_list = agents.get("agents", [])
        agent_ids = [a["id"] for a in agent_list]
        assert sample_agent_data["id"] not in agent_ids


class TestAgentDeleteFailureModes:
    """Failure mode tests for agent deletion."""

    @pytest.mark.failure_mode
    async def test_delete_nonexistent_agent_returns_404(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Deleting a nonexistent agent returns 404."""
        response = await authenticated_client.delete(
            f"{entmoot_url}/agents/nonexistent-{uuid.uuid4().hex}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 404
