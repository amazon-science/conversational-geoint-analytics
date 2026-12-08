"""Integration tests for Warden user search API.

Tests the GET /api/v1/users/search directory endpoint (any signed-in user;
partial, case-insensitive match on email or name) and the member-add-via-search
workflow against real PostgreSQL and Keycloak. Users are seeded and removed
through the service-principal client, since Warden's user store (POST/DELETE
/api/v1/user) admits only a service principal.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/warden/test_user_search.py -v
"""

from collections.abc import AsyncGenerator

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    # Gate on Warden so an unhealthy Warden fails clearly (require_warden)
    # instead of surfacing as confusing 503/connection-refused mid-test.
    # require_keycloak no-ops under Cognito (CI) and gates Keycloak locally.
    pytest.mark.usefixtures("require_warden", "require_keycloak"),
]


@pytest.fixture
async def test_workspace(
    authenticated_client: httpx.AsyncClient,
    warden_url: str,
    unique_id: str,
) -> AsyncGenerator[dict, None]:
    """Create a workspace for testing. Cleans up after test."""
    response = await authenticated_client.post(
        f"{warden_url}/api/v1/workspaces",
        json={"name": f"User Search Test {unique_id}"},
    )
    assert response.status_code == 201, f"Fixture setup failed: {response.text}"
    data = response.json()
    workspace = data.get("workspace", data)
    yield workspace
    await authenticated_client.delete(
        f"{warden_url}/api/v1/workspaces/{workspace['id']}"
    )


@pytest.fixture
async def seeded_user(
    service_client: httpx.AsyncClient,
    warden_url: str,
    unique_id: str,
) -> AsyncGenerator[dict, None]:
    """Create a user in Warden for search tests. Cleans up after test."""
    user_data = {
        "id": f"search-test-{unique_id}",
        "email": f"searchtest-{unique_id}@fangorn.dev",
        "name": f"Search TestUser {unique_id}",
    }
    response = await service_client.post(
        f"{warden_url}/api/v1/user",
        json=user_data,
    )
    assert response.status_code == 201, f"Fixture setup failed: {response.text}"
    yield response.json()
    await service_client.delete(f"{warden_url}/api/v1/user/{user_data['id']}")


class TestUserSearchPartialMatch:
    """Tests for GET /api/v1/users/search partial matching."""

    async def test_search_by_partial_email(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        seeded_user: dict,
    ) -> None:
        """Partial email match returns the seeded user."""
        fragment = seeded_user["email"].split("@")[0][:8]
        response = await authenticated_client.get(
            f"{warden_url}/api/v1/users/search",
            params={"q": fragment},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["count"] >= 1
        found_ids = [u["id"] for u in data["users"]]
        assert seeded_user["id"] in found_ids

    async def test_search_by_partial_name(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        seeded_user: dict,
    ) -> None:
        """Partial name match returns the seeded user."""
        response = await authenticated_client.get(
            f"{warden_url}/api/v1/users/search",
            params={"q": "Search TestUser"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["count"] >= 1
        found_ids = [u["id"] for u in data["users"]]
        assert seeded_user["id"] in found_ids

    async def test_search_is_case_insensitive(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        seeded_user: dict,
    ) -> None:
        """Search is case-insensitive (ILIKE)."""
        fragment = seeded_user["email"].split("@")[0][:8].upper()
        response = await authenticated_client.get(
            f"{warden_url}/api/v1/users/search",
            params={"q": fragment},
        )

        assert response.status_code == 200
        data = response.json()
        found_ids = [u["id"] for u in data["users"]]
        assert seeded_user["id"] in found_ids

    async def test_search_respects_limit(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Limit parameter caps result count."""
        response = await authenticated_client.get(
            f"{warden_url}/api/v1/users/search",
            params={"q": "test", "limit": 2},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["count"] <= 2

    async def test_search_no_results_returns_empty(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Search with no matches returns empty list."""
        response = await authenticated_client.get(
            f"{warden_url}/api/v1/users/search",
            params={"q": "zzz-nonexistent-user-xyz-999"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["count"] == 0
        assert data["users"] == []

    async def test_search_entries_carry_only_directory_fields(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        seeded_user: dict,
    ) -> None:
        """A directory entry is id/email/name only — never role or ban state."""
        response = await authenticated_client.get(
            f"{warden_url}/api/v1/users/search",
            params={"q": seeded_user["email"]},
        )

        assert response.status_code == 200
        entry = next(
            u for u in response.json()["users"] if u["id"] == seeded_user["id"]
        )
        assert entry == {
            "id": seeded_user["id"],
            "email": seeded_user["email"],
            "name": seeded_user["name"],
        }

    async def test_exact_email_still_works(
        self,
        service_client: httpx.AsyncClient,
        warden_url: str,
        seeded_user: dict,
    ) -> None:
        """The adapter's exact-email lookup on GET /user returns one user."""
        response = await service_client.get(
            f"{warden_url}/api/v1/user",
            params={"email": seeded_user["email"]},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["count"] == 1
        assert data["users"][0]["id"] == seeded_user["id"]

    async def test_list_all_without_filter(
        self,
        service_client: httpx.AsyncClient,
        warden_url: str,
        seeded_user: dict,
    ) -> None:
        """The adapter's unfiltered GET /user returns users up to limit."""
        response = await service_client.get(
            f"{warden_url}/api/v1/user",
            params={"limit": 50},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["count"] >= 1
        assert data["count"] <= 50


class TestUserSearchFailureModes:
    """Failure mode tests for user search."""

    @pytest.mark.failure_mode
    async def test_search_without_auth_is_refused(
        self,
        http_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """Search with no token is refused by the token check.

        An empty Authorization header gets past FastAPI's required-header
        validation (a missing one is a 422 before any auth code runs), so this
        reaches the bearer check itself.
        """
        response = await http_client.get(
            f"{warden_url}/api/v1/users/search",
            params={"q": "test"},
            headers={"Authorization": ""},
        )
        assert response.status_code == 401, response.text
        assert response.json()["detail"] == "Authentication required"

    @pytest.mark.failure_mode
    @pytest.mark.parametrize("q", ["", "ab", "  ab  "])
    async def test_search_with_short_q_returns_422(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        q: str,
    ) -> None:
        """A q shorter than 3 characters once trimmed returns 422."""
        response = await authenticated_client.get(
            f"{warden_url}/api/v1/users/search",
            params={"q": q},
        )
        assert response.status_code == 422

    @pytest.mark.failure_mode
    async def test_search_without_q_returns_422(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """q is required: the directory is never listed wholesale."""
        response = await authenticated_client.get(
            f"{warden_url}/api/v1/users/search",
        )
        assert response.status_code == 422

    @pytest.mark.failure_mode
    @pytest.mark.requires_keycloak
    async def test_interactive_user_cannot_list_user_store(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
    ) -> None:
        """GET /user (full rows, incl. role) is the adapter's alone (403).

        Keycloak only: under Cognito every test identity is a client_credentials
        machine client, so the analyst token is itself a service principal.
        """
        response = await authenticated_client.get(
            f"{warden_url}/api/v1/user",
            params={"q": "test"},
        )
        assert response.status_code == 403


class TestSearchAndAddMemberWorkflow:
    """End-to-end: search user → add to workspace → verify membership."""

    async def test_search_then_add_member(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
        seeded_user: dict,
    ) -> None:
        """Search for a user, then add them to a workspace."""
        # Step 1: Search for the user by partial email
        fragment = seeded_user["email"].split("@")[0][:8]
        search_response = await authenticated_client.get(
            f"{warden_url}/api/v1/users/search",
            params={"q": fragment},
        )
        assert search_response.status_code == 200
        found_user = next(
            (
                u
                for u in search_response.json()["users"]
                if u["id"] == seeded_user["id"]
            ),
            None,
        )
        assert found_user is not None, "Seeded user not found in search results"

        # Step 2: Add found user to workspace
        add_response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members",
            json={"user_id": found_user["id"], "role": "member"},
        )
        assert add_response.status_code == 201
        assert add_response.json()["user_id"] == found_user["id"]
        assert add_response.json()["role"] == "member"

        # Step 3: Verify user appears in member list
        members_response = await authenticated_client.get(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members"
        )
        assert members_response.status_code == 200
        member_ids = [m["user_id"] for m in members_response.json()["items"]]
        assert found_user["id"] in member_ids

    async def test_search_excludes_existing_members_client_side(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
        seeded_user: dict,
    ) -> None:
        """After adding a user, search still returns them (client filters)."""
        # Add user to workspace first
        await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members",
            json={"user_id": seeded_user["id"], "role": "viewer"},
        )

        # Search still finds them (server doesn't filter by workspace)
        fragment = seeded_user["email"].split("@")[0][:8]
        search_response = await authenticated_client.get(
            f"{warden_url}/api/v1/users/search",
            params={"q": fragment},
        )
        assert search_response.status_code == 200
        found_ids = [u["id"] for u in search_response.json()["users"]]
        assert seeded_user["id"] in found_ids

        # Client is responsible for filtering existing members —
        # verify we can get the member list for that check
        members_response = await authenticated_client.get(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members"
        )
        assert members_response.status_code == 200
        existing_ids = {m["user_id"] for m in members_response.json()["items"]}
        assert seeded_user["id"] in existing_ids

    async def test_add_searched_user_then_change_role(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
        seeded_user: dict,
    ) -> None:
        """Full flow: search → add as viewer → promote to editor."""
        # Add as viewer
        add_response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members",
            json={"user_id": seeded_user["id"], "role": "viewer"},
        )
        assert add_response.status_code == 201
        assert add_response.json()["role"] == "viewer"

        # Promote to editor
        update_response = await authenticated_client.patch(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members/{seeded_user['id']}",
            json={"role": "member"},
        )
        assert update_response.status_code == 200
        assert update_response.json()["role"] == "member"

    async def test_add_searched_user_then_remove(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
        seeded_user: dict,
    ) -> None:
        """Full flow: search → add → remove → verify gone."""
        # Add
        add_response = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members",
            json={"user_id": seeded_user["id"], "role": "viewer"},
        )
        assert add_response.status_code == 201

        # Remove
        remove_response = await authenticated_client.delete(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members/{seeded_user['id']}"
        )
        assert remove_response.status_code == 204

        # Verify gone
        members_response = await authenticated_client.get(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members"
        )
        assert members_response.status_code == 200
        member_ids = [m["user_id"] for m in members_response.json()["items"]]
        assert seeded_user["id"] not in member_ids


class TestMemberListEnrichment:
    """Tests that list_members returns enriched user profile data (email, name)."""

    async def test_list_members_includes_email_and_name(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
        seeded_user: dict,
    ) -> None:
        """Members response includes email and name from the users table."""
        # Add seeded user to workspace
        await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members",
            json={"user_id": seeded_user["id"], "role": "viewer"},
        )

        # List members
        response = await authenticated_client.get(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members"
        )
        assert response.status_code == 200

        members = response.json()["items"]
        added = next((m for m in members if m["user_id"] == seeded_user["id"]), None)
        assert added is not None
        assert added["email"] == seeded_user["email"]
        assert added["name"] == seeded_user["name"]

    async def test_list_members_owner_has_expected_fields(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
    ) -> None:
        """Owner member entry includes email/name fields (may be null if no user record)."""
        response = await authenticated_client.get(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members"
        )
        assert response.status_code == 200
        members = response.json()["items"]
        owner = next((m for m in members if m["role"] == "owner"), None)
        assert owner is not None
        assert "email" in owner
        assert "name" in owner

    async def test_list_members_without_user_record_returns_null_fields(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        test_workspace: dict,
        unique_id: str,
    ) -> None:
        """Member without a users table row gets null email/name (LEFT JOIN)."""
        orphan_id = f"orphan-no-user-{unique_id}"

        # Add a member that has no corresponding users table entry
        add_resp = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members",
            json={"user_id": orphan_id, "role": "viewer"},
        )
        assert add_resp.status_code == 201

        # List and verify graceful null handling
        response = await authenticated_client.get(
            f"{warden_url}/api/v1/workspaces/{test_workspace['id']}/members"
        )
        assert response.status_code == 200

        members = response.json()["items"]
        orphan = next((m for m in members if m["user_id"] == orphan_id), None)
        assert orphan is not None
        assert orphan["email"] is None
        assert orphan["name"] is None
