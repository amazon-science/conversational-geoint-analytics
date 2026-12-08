"""Integration tests for Warden audit log API.

Tests the audit query endpoint against real PostgreSQL and Keycloak.
Validates owner-only access, event generation from authorization decisions,
filtering by principal and decision, and pagination.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/warden/test_audit.py -v
"""

import asyncio
import os
from collections.abc import AsyncGenerator

import httpx
import pytest
from fixtures.auth import resolve_user_id
from fixtures.auth_provider import AuthProvider

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    # Gate on Warden so an unhealthy Warden fails clearly (require_warden)
    # instead of surfacing as confusing 503/connection-refused mid-test.
    # require_keycloak no-ops under Cognito (CI) and gates Keycloak locally.
    pytest.mark.usefixtures("require_warden", "require_keycloak"),
]

GATEWAY_URL = os.getenv("FANGORN_GATEWAY_URL", "http://localhost:3000")
WARDEN_URL = f"{GATEWAY_URL}/warden"


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
async def owner_token(auth_provider: AuthProvider) -> str:
    """Get identity JWT for the default test user (analyst) — workspace owner."""
    return await auth_provider.get_token("analyst")


@pytest.fixture
async def viewer_token(auth_provider: AuthProvider) -> str:
    """Get identity JWT for test-user-ws1 (will be added as viewer)."""
    return await auth_provider.get_token("test-user-ws1")


@pytest.fixture
async def member_token(auth_provider: AuthProvider) -> str:
    """Get identity JWT for test-user-ws2 (will be added as member)."""
    return await auth_provider.get_token("test-user-ws2")


@pytest.fixture
async def owner_client(owner_token: str) -> AsyncGenerator[httpx.AsyncClient, None]:
    """Authenticated HTTP client for the workspace owner."""
    async with httpx.AsyncClient(
        timeout=30.0,
        headers={
            "Authorization": f"Bearer {owner_token}",
            "Content-Type": "application/json",
        },
    ) as client:
        yield client


@pytest.fixture
async def viewer_client(viewer_token: str) -> AsyncGenerator[httpx.AsyncClient, None]:
    """Authenticated HTTP client for the viewer user."""
    async with httpx.AsyncClient(
        timeout=30.0,
        headers={
            "Authorization": f"Bearer {viewer_token}",
            "Content-Type": "application/json",
        },
    ) as client:
        yield client


@pytest.fixture
async def member_client(member_token: str) -> AsyncGenerator[httpx.AsyncClient, None]:
    """Authenticated HTTP client for the member user."""
    async with httpx.AsyncClient(
        timeout=30.0,
        headers={
            "Authorization": f"Bearer {member_token}",
            "Content-Type": "application/json",
        },
    ) as client:
        yield client


@pytest.fixture
async def audit_workspace(
    owner_client: httpx.AsyncClient,
    unique_id: str,
) -> AsyncGenerator[dict, None]:
    """Create a workspace for audit testing. Owner is the analyst user."""
    response = await owner_client.post(
        f"{WARDEN_URL}/api/v1/workspaces",
        json={"name": f"Audit Test {unique_id}"},
    )
    assert response.status_code == 201, f"Fixture setup failed: {response.text}"
    workspace = response.json().get("workspace", response.json())
    yield workspace
    await owner_client.delete(f"{WARDEN_URL}/api/v1/workspaces/{workspace['id']}")


@pytest.fixture
async def viewer_user_id(
    http_client: httpx.AsyncClient,
    viewer_token: str,
) -> str:
    """Resolve Keycloak UUID for the viewer user."""
    return await resolve_user_id(http_client, viewer_token)


@pytest.fixture
async def member_user_id(
    http_client: httpx.AsyncClient,
    member_token: str,
) -> str:
    """Resolve Keycloak UUID for the member user."""
    return await resolve_user_id(http_client, member_token)


@pytest.fixture
async def viewer_in_workspace(
    owner_client: httpx.AsyncClient,
    audit_workspace: dict,
    viewer_user_id: str,
) -> str:
    """Add viewer to the audit workspace. Returns user ID."""
    response = await owner_client.post(
        f"{WARDEN_URL}/api/v1/workspaces/{audit_workspace['id']}/members",
        json={"user_id": viewer_user_id, "role": "viewer"},
    )
    assert response.status_code in [201, 409], f"Add viewer failed: {response.text}"
    return viewer_user_id


@pytest.fixture
async def member_in_workspace(
    owner_client: httpx.AsyncClient,
    audit_workspace: dict,
    member_user_id: str,
) -> str:
    """Add member to the audit workspace. Returns user ID."""
    response = await owner_client.post(
        f"{WARDEN_URL}/api/v1/workspaces/{audit_workspace['id']}/members",
        json={"user_id": member_user_id, "role": "member"},
    )
    assert response.status_code in [201, 409], f"Add member failed: {response.text}"
    return member_user_id


@pytest.fixture
async def mixed_events(
    http_client: httpx.AsyncClient,
    owner_client: httpx.AsyncClient,
    owner_token: str,
    viewer_token: str,
    audit_workspace: dict,
    viewer_in_workspace: str,
) -> dict[str, str]:
    """Write an owner 'allowed' and a viewer 'denied' event; return request ids."""
    ws_id = audit_workspace["id"]
    allowed = await _authorize(http_client, owner_token, ws_id, "read")
    assert allowed["authorized"] is True, allowed
    denied = await _authorize(http_client, viewer_token, ws_id, "manage")
    assert denied["authorized"] is False, denied
    ids = {"allowed": allowed["request_id"], "denied": denied["request_id"]}
    await _wait_for_audit(owner_client, ws_id, set(ids.values()))
    return ids


@pytest.fixture
async def three_events(
    http_client: httpx.AsyncClient,
    owner_client: httpx.AsyncClient,
    owner_token: str,
    audit_workspace: dict,
) -> list[dict]:
    """Write three events and return the workspace's full log, newest first."""
    ws_id = audit_workspace["id"]
    request_ids = set()
    for _ in range(3):
        body = await _authorize(http_client, owner_token, ws_id, "read")
        request_ids.add(body["request_id"])
    data = await _wait_for_audit(owner_client, ws_id, request_ids)
    assert data["total"] >= 3
    return data["events"]


async def _authorize(
    http_client: httpx.AsyncClient,
    token: str,
    workspace_id: str,
    action: str,
) -> dict:
    """Call /authorize for a workspace action and return the decision body."""
    response = await http_client.post(
        f"{WARDEN_URL}/api/v1/authorize",
        json={"subject": "", "action": action, "resource": "workspace"},
        headers={
            "Authorization": f"Bearer {token}",
            "X-Fangorn-Workspace": workspace_id,
        },
        timeout=10.0,
    )
    assert response.status_code == 200, f"/authorize failed: {response.text}"
    return response.json()


async def _wait_for_audit(
    owner_client: httpx.AsyncClient,
    workspace_id: str,
    request_ids: set[str],
    params: dict | None = None,
) -> dict:
    """Poll the audit log until every one of ``request_ids`` has been written.

    Audit writes are fire-and-forget, so an event may land a moment after its
    /authorize call returns. Polls the unfiltered log (so a filter under test
    cannot hide a still-pending write) and then returns the filtered query.
    """
    url = f"{WARDEN_URL}/api/v1/workspaces/{workspace_id}/audit"
    seen: set[str] = set()
    for _ in range(20):
        response = await owner_client.get(url, params={"limit": 100})
        assert response.status_code == 200, response.text
        seen = {e["request_id"] for e in response.json()["events"]}
        if request_ids <= seen:
            break
        await asyncio.sleep(0.25)
    assert request_ids <= seen, (
        f"Audit events {request_ids - seen} never appeared in workspace "
        f"{workspace_id}'s audit log"
    )
    response = await owner_client.get(url, params={"limit": 100, **(params or {})})
    assert response.status_code == 200, response.text
    return response.json()


# =============================================================================
# Owner-Only Access
# =============================================================================


class TestAuditOwnerAccess:
    """Verify audit endpoint enforces owner-only access."""

    async def test_owner_can_query_audit_events(
        self,
        owner_client: httpx.AsyncClient,
        audit_workspace: dict,
    ) -> None:
        """Workspace owner can query audit events and gets a valid response."""
        response = await owner_client.get(
            f"{WARDEN_URL}/api/v1/workspaces/{audit_workspace['id']}/audit",
        )
        assert response.status_code == 200
        data = response.json()
        assert "events" in data
        assert "total" in data
        assert isinstance(data["events"], list)
        assert isinstance(data["total"], int)

    async def test_viewer_cannot_query_audit_events(
        self,
        viewer_client: httpx.AsyncClient,
        audit_workspace: dict,
        viewer_in_workspace: str,
    ) -> None:
        """Viewer role is denied access to audit events (403)."""
        response = await viewer_client.get(
            f"{WARDEN_URL}/api/v1/workspaces/{audit_workspace['id']}/audit",
        )
        assert response.status_code == 403

    async def test_member_cannot_query_audit_events(
        self,
        member_client: httpx.AsyncClient,
        audit_workspace: dict,
        member_in_workspace: str,
    ) -> None:
        """Member role is denied access to audit events (403)."""
        response = await member_client.get(
            f"{WARDEN_URL}/api/v1/workspaces/{audit_workspace['id']}/audit",
        )
        assert response.status_code == 403

    async def test_unauthenticated_returns_401(
        self,
        http_client: httpx.AsyncClient,
        audit_workspace: dict,
    ) -> None:
        """No token returns 401 from the token check.

        An empty Authorization header gets past FastAPI's required-header
        validation (which would answer 422 before any auth code ran), so this
        reaches the bearer check itself.
        """
        response = await http_client.get(
            f"{WARDEN_URL}/api/v1/workspaces/{audit_workspace['id']}/audit",
            headers={"Authorization": ""},
        )
        assert response.status_code == 401, response.text
        assert response.json()["detail"] == "Authentication required"

    async def test_non_member_returns_403(
        self,
        viewer_client: httpx.AsyncClient,
        audit_workspace: dict,
    ) -> None:
        """Non-member user (not added to workspace) gets 403."""
        # viewer_client is NOT added to workspace here (no viewer_in_workspace dep)
        response = await viewer_client.get(
            f"{WARDEN_URL}/api/v1/workspaces/{audit_workspace['id']}/audit",
        )
        assert response.status_code == 403


# =============================================================================
# Audit Event Content
# =============================================================================


class TestAuditEventContent:
    """Verify audit events are generated and contain expected fields."""

    async def test_authorize_generates_audit_events(
        self,
        http_client: httpx.AsyncClient,
        owner_client: httpx.AsyncClient,
        owner_token: str,
        audit_workspace: dict,
    ) -> None:
        """Authorization calls generate audit events retrievable via the API."""
        ws_id = audit_workspace["id"]
        body = await _authorize(http_client, owner_token, ws_id, "read")

        data = await _wait_for_audit(owner_client, ws_id, {body["request_id"]})
        assert data["total"] >= 1, "Expected at least one audit event"
        assert body["request_id"] in {e["request_id"] for e in data["events"]}

    async def test_audit_event_has_required_fields(
        self,
        http_client: httpx.AsyncClient,
        owner_client: httpx.AsyncClient,
        owner_token: str,
        audit_workspace: dict,
    ) -> None:
        """Each audit event has the required structural fields."""
        ws_id = audit_workspace["id"]
        body = await _authorize(http_client, owner_token, ws_id, "read")

        data = await _wait_for_audit(owner_client, ws_id, {body["request_id"]})
        event = next(e for e in data["events"] if e["request_id"] == body["request_id"])
        assert "id" in event
        assert "event_time" in event
        assert "principal_id" in event
        assert event["decision"] == "allowed"


# =============================================================================
# Filtering
# =============================================================================


class TestAuditFiltering:
    """Verify audit query supports filtering by principal and decision.

    Each test writes both an allowed and a denied event, by two different
    principals, so a filter that returned everything (or nothing) fails.
    """

    async def test_filter_by_decision_allowed(
        self,
        owner_client: httpx.AsyncClient,
        audit_workspace: dict,
        mixed_events: dict[str, str],
    ) -> None:
        """Filter for 'allowed' returns the allowed event and not the denied one."""
        data = await _wait_for_audit(
            owner_client,
            audit_workspace["id"],
            set(mixed_events.values()),
            params={"decision": "allowed"},
        )
        request_ids = {e["request_id"] for e in data["events"]}
        assert mixed_events["allowed"] in request_ids
        assert mixed_events["denied"] not in request_ids
        assert all(e["decision"] == "allowed" for e in data["events"])
        assert data["total"] == len(data["events"])

    async def test_filter_by_decision_denied(
        self,
        owner_client: httpx.AsyncClient,
        audit_workspace: dict,
        viewer_in_workspace: str,
        mixed_events: dict[str, str],
    ) -> None:
        """An owner sees a colleague's refused attempt under the 'denied' filter."""
        data = await _wait_for_audit(
            owner_client,
            audit_workspace["id"],
            set(mixed_events.values()),
            params={"decision": "denied"},
        )
        by_request = {e["request_id"]: e for e in data["events"]}
        assert mixed_events["allowed"] not in by_request
        refused = by_request[mixed_events["denied"]]
        assert refused["principal_id"] == viewer_in_workspace
        assert refused["action"] == "manage"
        assert refused["workspace_id"] == audit_workspace["id"]
        assert all(e["decision"] == "denied" for e in data["events"])

    async def test_filter_by_principal_id(
        self,
        owner_client: httpx.AsyncClient,
        audit_workspace: dict,
        viewer_in_workspace: str,
        mixed_events: dict[str, str],
    ) -> None:
        """Filter by principal_id returns that principal's events and no one else's."""
        data = await _wait_for_audit(
            owner_client,
            audit_workspace["id"],
            set(mixed_events.values()),
            params={"principal_id": viewer_in_workspace},
        )
        request_ids = {e["request_id"] for e in data["events"]}
        assert mixed_events["denied"] in request_ids
        assert mixed_events["allowed"] not in request_ids
        assert all(e["principal_id"] == viewer_in_workspace for e in data["events"])


# =============================================================================
# Pagination
# =============================================================================


class TestAuditPagination:
    """Verify audit query supports limit and offset pagination."""

    async def test_limit_restricts_result_count(
        self,
        owner_client: httpx.AsyncClient,
        audit_workspace: dict,
        three_events: list[dict],
    ) -> None:
        """limit caps the page while total still counts every event."""
        response = await owner_client.get(
            f"{WARDEN_URL}/api/v1/workspaces/{audit_workspace['id']}/audit",
            params={"limit": 1},
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data["events"]) == 1
        assert data["total"] == len(three_events)
        assert data["events"][0]["id"] == three_events[0]["id"]

    async def test_offset_skips_events(
        self,
        owner_client: httpx.AsyncClient,
        audit_workspace: dict,
        three_events: list[dict],
    ) -> None:
        """Paging one event at a time walks the log in order with no repeats."""
        paged_ids = []
        for offset in range(len(three_events)):
            response = await owner_client.get(
                f"{WARDEN_URL}/api/v1/workspaces/{audit_workspace['id']}/audit",
                params={"limit": 1, "offset": offset},
            )
            assert response.status_code == 200
            events = response.json()["events"]
            assert len(events) == 1, f"offset={offset} returned {events}"
            paged_ids.append(events[0]["id"])
        assert paged_ids == [e["id"] for e in three_events]

    async def test_archived_workspace_returns_404(
        self,
        owner_client: httpx.AsyncClient,
        audit_workspace: dict,
    ) -> None:
        """Querying audit for an archived workspace returns 404."""
        ws_id = audit_workspace["id"]

        # Archive the workspace
        delete_response = await owner_client.delete(
            f"{WARDEN_URL}/api/v1/workspaces/{ws_id}"
        )
        assert delete_response.status_code == 204

        # Query should return 404 (workspace is archived)
        response = await owner_client.get(
            f"{WARDEN_URL}/api/v1/workspaces/{ws_id}/audit",
        )
        assert response.status_code == 404
