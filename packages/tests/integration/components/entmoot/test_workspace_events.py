"""Integration tests for the workspace events SSE streaming endpoint.

Tests GET /workspace/{workspace_id}/events against the live k3s cluster.
Validates:
- SSE connection setup and content-type
- Heartbeat delivery on idle connections
- Type filtering via query param
- Replay via ?after= sequence parameter
- Auth enforcement (workspace mismatch → 403, no auth → 401)

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/entmoot/test_workspace_events.py -v
"""

import json

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
]


def _collect_sse_events(lines: list[str]) -> list[dict]:
    """Parse SSE data: lines into event dicts."""
    events = []
    for line in lines:
        if line.startswith("data:"):
            try:
                events.append(json.loads(line[5:].strip()))
            except json.JSONDecodeError:
                continue
    return events


def _has_heartbeat(lines: list[str]) -> bool:
    """Check if any line is an SSE heartbeat comment."""
    return any(line.startswith(": heartbeat") for line in lines)


class TestWorkspaceEventsEndpoint:
    """Tests for GET /workspace/{workspace_id}/events."""

    async def test_returns_sse_content_type(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Endpoint returns 200 with text/event-stream content type."""
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/workspace/{workspace_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=10.0,
        ) as response:
            assert response.status_code == 200
            content_type = response.headers.get("content-type", "")
            assert "text/event-stream" in content_type

    async def test_returns_workspace_id_header(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Response includes X-Workspace-Id header."""
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/workspace/{workspace_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=10.0,
        ) as response:
            assert response.status_code == 200
            assert response.headers.get("x-workspace-id") == workspace_id

    async def test_returns_no_cache_headers(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Response includes cache-control: no-cache for SSE."""
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/workspace/{workspace_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=10.0,
        ) as response:
            assert response.status_code == 200
            assert "no-cache" in response.headers.get("cache-control", "")

    async def test_heartbeat_on_idle_connection(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """An idle connection receives a wall-clock heartbeat within the interval.

        Subscribes with a synthetic type filter that matches no real event. The
        endpoint's heartbeat runs on a wall-clock deadline that only a
        *delivered* event resets; a type-filtered-out event is discarded without
        resetting it (workspace.py). So filtering to a never-emitted type makes
        the connection idle from the client's view regardless of what concurrent
        tests publish to the shared workspace — which is exactly the busy-channel
        case the wall-clock design exists to serve. This was previously
        xfail(strict=False) because an UNFILTERED stream on a shared workspace
        had every heartbeat deadline reset by concurrent alert events; the filter
        removes that coupling without needing an isolated workspace.
        HEARTBEAT_INTERVAL is 15s, comfortably inside the 60s budget.
        """
        lines: list[str] = []
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/workspace/{workspace_id}/events"
            "?types=__heartbeat_probe_never_emitted__",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=60.0,
        ) as response:
            assert response.status_code == 200
            try:
                async for line in response.aiter_lines():
                    lines.append(line)
                    if _has_heartbeat(lines):
                        break
            except httpx.ReadTimeout:
                pass

        assert _has_heartbeat(lines), (
            f"Expected heartbeat within 60s, got: {lines[-10:]}"
        )

    async def test_type_filter_accepted(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Types query parameter is accepted without error."""
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/workspace/{workspace_id}/events"
            "?types=alert_triggered,scheduled_execution_completed",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=10.0,
        ) as response:
            assert response.status_code == 200

    async def test_after_param_accepted(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """After query parameter is accepted for replay."""
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/workspace/{workspace_id}/events?after=0",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=10.0,
        ) as response:
            assert response.status_code == 200


class TestWorkspaceEventsAuth:
    """Authorization tests for the workspace events endpoint."""

    @pytest.mark.failure_mode
    async def test_no_auth_returns_401(
        self,
        http_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Request without auth token returns 401."""
        response = await http_client.get(
            f"{entmoot_url}/workspace/{workspace_id}/events",
            timeout=10.0,
        )
        assert response.status_code == 401

    @pytest.mark.failure_mode
    async def test_wrong_workspace_returns_403(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Request for a workspace the user doesn't belong to returns 403."""
        fake_workspace = "ws-nonexistent-000000"
        response = await authenticated_client.get(
            f"{entmoot_url}/workspace/{fake_workspace}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=10.0,
        )
        assert response.status_code == 403

    @pytest.mark.failure_mode
    async def test_invalid_after_param_returns_422(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Negative after param returns 422 validation error."""
        response = await authenticated_client.get(
            f"{entmoot_url}/workspace/{workspace_id}/events?after=-1",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=10.0,
        )
        assert response.status_code == 422
