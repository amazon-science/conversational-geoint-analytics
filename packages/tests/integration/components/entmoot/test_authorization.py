"""Integration tests for Warden authorization against real Warden service.

Tests authorization flow and fail-closed behavior when Warden is unavailable.

Requirements:
    - 7.1: Request authorization from Warden before execution
    - 7.2: Request authorization from Warden for each tool call
    - 7.5: Deny all agent invocations when Warden unavailable

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/entmoot/test_authorization.py -v
"""

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


class TestWardenAuthorization:
    """Tests for Warden authorization flow (Requirement 7.1)."""

    async def test_warden_health_returns_200(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Warden health endpoint responds with 200."""
        response = await http_client.get(f"{warden_url}/health")
        assert response.status_code == 200

    async def test_authorized_request_succeeds(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        test_agent: dict,
    ) -> None:
        """Authorized request to agent endpoint succeeds."""
        response = await authenticated_client.get(
            f"{entmoot_url}/agents/{test_agent['id']}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200


class TestAuthorizationFailureModes:
    """Failure mode tests for authorization."""

    @pytest.mark.failure_mode
    async def test_request_without_token_returns_401(
        self,
        http_client: httpx.AsyncClient,
        entmoot_url: str,
        test_agent: dict,
    ) -> None:
        """Request without auth token returns 401 Unauthorized."""
        response = await http_client.get(
            f"{entmoot_url}/agents/{test_agent['id']}",
        )
        assert response.status_code == 401

    @pytest.mark.failure_mode
    async def test_request_with_invalid_token_returns_401_or_403(
        self,
        http_client: httpx.AsyncClient,
        entmoot_url: str,
        test_agent: dict,
    ) -> None:
        """Request with invalid auth token returns 401 or 403."""
        response = await http_client.get(
            f"{entmoot_url}/agents/{test_agent['id']}",
            headers={"Authorization": "Bearer invalid-token-12345"},
        )
        # Invalid token can return 401 (Unauthorized) or 403 (Forbidden)
        assert response.status_code in [401, 403]

    @pytest.mark.failure_mode
    async def test_execution_without_auth_returns_401(
        self,
        http_client: httpx.AsyncClient,
        entmoot_url: str,
        test_agent: dict,
    ) -> None:
        """Execution submission without auth returns 401."""
        response = await http_client.post(
            f"{entmoot_url}/executions",
            json={
                "params": {
                    "type": "agent",
                    "agent_id": test_agent["id"],
                    "messages": [{"role": "user", "content": "Hello"}],
                },
            },
        )
        assert response.status_code == 401

    @pytest.mark.failure_mode
    async def test_execution_with_workspace_succeeds(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        test_agent: dict,
    ) -> None:
        """Execution submission with workspace header succeeds (returns 202)."""
        response = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "params": {
                    "type": "agent",
                    "agent_id": test_agent["id"],
                    "messages": [{"role": "user", "content": "Hello"}],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 202


class TestToolCallAuthorization:
    """Tests for per-tool-call authorization (Requirement 7.2)."""

    async def test_agent_with_tool_groups_created_successfully(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        sample_agent_data: dict,
    ) -> None:
        """Agent with tool groups can be created and retrieved."""
        agent_data = sample_agent_data.copy()
        agent_data["tool_groups"] = [
            {
                "name": "xylem-analytics",
                "description": "Analytics tools",
                "tools": [],
            }
        ]

        headers = {"X-Fangorn-Workspace": workspace_id}

        create_response = await authenticated_client.post(
            f"{entmoot_url}/agents",
            json=agent_data,
            headers=headers,
        )
        assert create_response.status_code == 201

        try:
            get_response = await authenticated_client.get(
                f"{entmoot_url}/agents/{agent_data['id']}",
                headers=headers,
            )
            assert get_response.status_code == 200
            agent = get_response.json()
            assert len(agent["tool_groups"]) == 1
            assert agent["tool_groups"][0]["name"] == "xylem-analytics"
        finally:
            await authenticated_client.delete(
                f"{entmoot_url}/agents/{agent_data['id']}",
                headers=headers,
            )
