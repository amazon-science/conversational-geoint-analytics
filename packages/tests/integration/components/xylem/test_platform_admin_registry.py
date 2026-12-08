"""A workspace scope and a platform admin role are two different things.

The MCP server registry is platform-global: a registration is visible to every
tenant. It used to be gated on ``require_scope("manage")``, which every
workspace *owner* satisfies — so a workspace-local role decided a
platform-global action. It is now gated on ``require_platform_admin()``, which
reads ``RequestContext.is_platform_admin`` as resolved by Warden from the
identity token's realm roles.

The two axes are deliberately orthogonal:

===============  ==========================  ==========================
                 Platform role               Workspace scope
===============  ==========================  ==========================
Comes from       OIDC claims (realm roles)   Workspace membership
Values           ``admin`` / ``analyst``     read/write/execute/manage
Answers          who is this, platform-wide  what may they do *here*
===============  ==========================  ==========================

The suite's two seeded profiles are exactly this distinction:
``analyst`` holds ``realmRoles: ["analyst"]`` and ``admin`` holds
``["admin", "analyst"]`` (see the seed users in
``packages/infrastructure/helm/auth/templates/realm-import.yaml``). Under
Cognito the same split is expressed as scopes on one resource server —
``fangorn-api/read fangorn-api/write`` versus ``fangorn-api/admin`` (see
``_SCOPES`` in ``fixtures/auth_provider.py``) — so these tests are meaningful
under both providers.

Unit tests cannot make this claim: the vocabularies overlap (``read`` and
``write`` name both a workspace scope and a ``fangorn-api`` OAuth scope), and
whether the two decisions agree depends on the deployed realm's role claims,
Warden's ``platform_admin_roles``, and Xylem's route dependency all lining up.
Only a live stack exercises all three.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/xylem/test_platform_admin_registry.py -v
"""

from collections.abc import AsyncGenerator

import httpx
import pytest
from fixtures.registry import register_live_server_copy

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    # Warden resolves the platform role; Xylem enforces it. Gate on both so an
    # unhealthy service fails clearly instead of surfacing as a confusing 403.
    pytest.mark.usefixtures("require_xylem", "require_warden"),
]

_AUDIT_WINDOW = 500


# =============================================================================
# Helpers
# =============================================================================


def _registration(server_id: str) -> dict:
    """Build a registration that never dials its endpoint and holds no tools.

    These tests assert *authorization* outcomes on the row itself, so the
    endpoint is deliberately unresolvable: a real one would let MCP
    reachability decide whether they pass.
    """
    return {
        "id": server_id,
        "name": "Platform admin gate probe",
        "endpoint": f"http://unreachable.invalid/{server_id}",
        "transport": "sse",
        "introspect": False,
    }


async def _principal(
    client: httpx.AsyncClient,
    warden_url: str,
    workspace_id: str | None = None,
) -> dict:
    """Return the RequestContext Warden resolves for this client's token.

    ``/authorize`` serializes the principal it built, so one call exposes both
    axes: ``scopes`` (workspace-role derived) and ``is_platform_admin``
    (identity-claim derived).
    """
    headers = {"X-Fangorn-Workspace": workspace_id} if workspace_id else {}
    response = await client.post(
        f"{warden_url}/api/v1/authorize",
        json={"subject": "", "action": "read", "resource": "workspace"},
        headers=headers,
        timeout=10.0,
    )
    assert response.status_code == 200, f"Authorize failed: {response.text}"
    data = response.json()
    assert data["authorized"] is True, f"Expected an allowed decision: {data}"
    return data["principal"]


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
async def admin_registered_server(
    admin_client: httpx.AsyncClient,
    xylem_url: str,
    admin_workspace_id: str,
    unique_id: str,
) -> AsyncGenerator[dict, None]:
    """A copy of a live server registered by the platform admin.

    Its tools are what the donor's endpoint answers, read at registration,
    which is the only way a registry row gets tools. ``sibling_tool_name`` is
    a second tool on the SAME server, so a test can prove withholding removed
    exactly one tool without measuring the shared agent menu's total size.
    """
    headers = {"X-Fangorn-Workspace": admin_workspace_id}
    copy = await register_live_server_copy(
        admin_client,
        xylem_url,
        headers,
        f"test-admin-gate-{unique_id}",
        min_tools=2,
    )
    tool_name, sibling_tool_name = sorted(copy.tools)[:2]

    yield {
        "server_id": copy.server_id,
        "tool_name": tool_name,
        "sibling_tool_name": sibling_tool_name,
        "advertised": copy.tools[tool_name],
        "tools": set(copy.tools),
        "endpoint": copy.endpoint,
        "registration": copy.registration(),
        "headers": headers,
    }

    deleted = await admin_client.delete(
        f"{xylem_url}/gateway/servers/{copy.server_id}",
        headers=headers,
    )
    assert deleted.status_code == 200, (
        f"teardown leaked server {copy.server_id} into the shared registry: "
        f"{deleted.status_code} {deleted.text}"
    )


# =============================================================================
# The two profiles are distinct
# =============================================================================


class TestProfilesAreDistinct:
    """Warden reports the two axes independently for the two seeded profiles."""

    async def test_analyst_holds_workspace_manage_but_not_platform_admin(
        self,
        authenticated_client: httpx.AsyncClient,
        warden_url: str,
        workspace_id: str,
    ) -> None:
        """The analyst owns its workspace — top workspace scope, no platform role.

        ``manage`` is the highest workspace scope there is, so this is the
        strongest possible workspace principal that must still fail the platform
        gate. If a future change re-derives platform admin from workspace role,
        this assertion is what flips.
        """
        principal = await _principal(authenticated_client, warden_url, workspace_id)

        assert "manage" in principal["scopes"], (
            "Analyst should hold workspace 'manage' in its own workspace "
            f"(owner), got scopes={principal['scopes']}"
        )
        assert principal["platform_role"] == "none", (
            "Holding workspace 'manage' must not confer platform admin — the "
            f"two axes have collapsed: {principal}"
        )

    async def test_platform_admin_is_reported_as_platform_admin(
        self,
        admin_client: httpx.AsyncClient,
        warden_url: str,
        admin_workspace_id: str,
    ) -> None:
        """The admin profile's realm role resolves to platform admin."""
        principal = await _principal(admin_client, warden_url, admin_workspace_id)

        assert principal["platform_role"] == "admin", (
            "The seeded admin holds realm role 'admin', which "
            f"platform_admin_roles must recognise: {principal}"
        )


# =============================================================================
# Registry mutation requires the platform profile
# =============================================================================


class TestRegistryMutationRequiresPlatformAdmin:
    """Register and unregister are platform-admin only."""

    async def test_platform_admin_can_register_and_unregister(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_workspace_id: str,
        unique_id: str,
    ) -> None:
        """Full round trip under the platform profile: create, read, delete."""
        server_id = f"test-admin-roundtrip-{unique_id}"
        headers = {"X-Fangorn-Workspace": admin_workspace_id}

        created = await admin_client.post(
            f"{xylem_url}/gateway/servers",
            json=_registration(server_id),
            headers=headers,
        )
        assert created.status_code == 201, f"Register failed: {created.text}"
        assert created.json()["id"] == server_id

        try:
            fetched = await admin_client.get(
                f"{xylem_url}/gateway/servers/{server_id}",
                headers=headers,
            )
            assert fetched.status_code == 200
            assert fetched.json()["id"] == server_id
        finally:
            deleted = await admin_client.delete(
                f"{xylem_url}/gateway/servers/{server_id}",
                headers=headers,
            )
            assert deleted.status_code == 200, f"Unregister failed: {deleted.text}"

        gone = await admin_client.get(
            f"{xylem_url}/gateway/servers/{server_id}",
            headers=headers,
        )
        assert gone.status_code == 404, "Unregistered server is still readable"

    @pytest.mark.failure_mode
    async def test_analyst_register_is_denied_and_writes_nothing(
        self,
        authenticated_client: httpx.AsyncClient,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_workspace_id: str,
        unique_id: str,
    ) -> None:
        """An analyst registering is refused, and no server is created.

        The 403 body is asserted because AuthMiddleware also answers 403 for a
        workspace-membership denial. Without checking which gate spoke, this
        test would pass even if the analyst were simply not a member of the
        workspace it named.
        """
        server_id = f"test-analyst-register-{unique_id}"
        admin_headers = {"X-Fangorn-Workspace": admin_workspace_id}

        # Cleanup runs even though a passing test creates nothing: when the gate
        # regresses, the registration *succeeds*, and a bare assert would leave
        # the server behind in a shared registry for every later test to see.
        try:
            denied = await authenticated_client.post(
                f"{xylem_url}/gateway/servers",
                json=_registration(server_id),
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert denied.status_code == 403, (
                "Analyst was not refused registration: "
                f"{denied.status_code} {denied.text}"
            )
            assert "platform administrator" in denied.json()["detail"].lower(), (
                "Expected the platform-admin gate to refuse, but the denial came "
                f"from elsewhere: {denied.text}"
            )

            # The refusal must be total, not merely reported.
            leaked = await admin_client.get(
                f"{xylem_url}/gateway/servers/{server_id}",
                headers=admin_headers,
            )
            assert leaked.status_code == 404, (
                "A denied registration still created the server — the gate "
                f"rejects the response but not the write: {leaked.text}"
            )
        finally:
            await admin_client.delete(
                f"{xylem_url}/gateway/servers/{server_id}",
                headers=admin_headers,
            )

    @pytest.mark.failure_mode
    async def test_analyst_unregister_is_denied_and_server_survives(
        self,
        authenticated_client: httpx.AsyncClient,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_registered_server: dict,
    ) -> None:
        """An analyst cannot delete a registration, and it is still there after."""
        server_id = admin_registered_server["server_id"]

        denied = await authenticated_client.delete(
            f"{xylem_url}/gateway/servers/{server_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert denied.status_code == 403, (
            f"Analyst was not refused unregistration: {denied.status_code} "
            f"{denied.text}"
        )
        assert "platform administrator" in denied.json()["detail"].lower(), (
            f"Denial did not come from the platform-admin gate: {denied.text}"
        )

        survived = await admin_client.get(
            f"{xylem_url}/gateway/servers/{server_id}",
            headers=admin_registered_server["headers"],
        )
        assert survived.status_code == 200, (
            "A denied unregistration still removed the server: "
            f"{survived.status_code} {survived.text}"
        )


# =============================================================================
# What the analyst keeps
# =============================================================================


class TestAnalystRetainsNonAdminAccess:
    """The gate is narrow: reading and refreshing stay on workspace scopes.

    Over-restricting here is the opposite failure to the one being fixed, and it
    would be quiet — the registry would simply look empty to every non-admin,
    and every non-admin's newly built capability would stay invisible until the
    next periodic refresh.
    """

    async def test_analyst_can_read_the_platform_registry(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_registered_server: dict,
    ) -> None:
        """An analyst lists servers and sees one only an admin could register.

        This is also what makes the registry platform-global rather than
        workspace-scoped: the registrar and the reader are different principals
        in different workspaces.
        """
        response = await authenticated_client.get(
            f"{xylem_url}/gateway/servers",
            params={"limit": 100},
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200, f"Analyst cannot list: {response.text}"

        data = response.json()
        servers = data["items"] if isinstance(data, dict) else data
        server_ids = [s["id"] for s in servers]
        assert admin_registered_server["server_id"] in server_ids, (
            "Analyst cannot see the admin-registered server. Either read was "
            f"caught by the admin gate, or the registry is not global: "
            f"{server_ids}"
        )

    async def test_analyst_cannot_refresh_a_server(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_registered_server: dict,
    ) -> None:
        """Refresh is platform-admin only: it rebuilds a global projection.

        It reads as non-destructive but wipes the server's whole tool set and
        replaces it with whatever the target answers to *this* caller, then
        returned that set unfiltered. Under the old ``write`` gate any workspace
        member could do that to any server.
        """
        response = await authenticated_client.post(
            f"{xylem_url}/gateway/servers/{admin_registered_server['server_id']}"
            "/refresh",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 403, (
            f"Analyst could refresh a server: {response.status_code} {response.text}"
        )
        assert "Platform administrator" in response.json()["detail"]

    async def test_self_refresh_is_not_a_softer_generic_refresh(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_registered_server: dict,
    ) -> None:
        """``/refresh/self`` must only accept a self-publishing server.

        Otherwise it would hand back exactly the authority the admin gate on
        the generic route just removed. This fixture server is not marked
        ``self_publishing``, so it is a 404 — not a 403, since which servers
        self-publish is not something a non-admin needs to learn by probing.
        """
        response = await authenticated_client.post(
            f"{xylem_url}/gateway/servers/{admin_registered_server['server_id']}"
            "/refresh/self",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 404, response.text

    async def test_admin_refresh_returns_the_registered_tool_set(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_registered_server: dict,
    ) -> None:
        """The behaviour the gate protects still works for an administrator."""
        response = await admin_client.post(
            f"{xylem_url}/gateway/servers/{admin_registered_server['server_id']}"
            "/refresh",
            headers=admin_registered_server["headers"],
        )
        assert response.status_code == 200, (
            f"Admin cannot refresh: {response.status_code} {response.text}"
        )

        tool_names = {t["name"] for t in response.json()["tools"]}
        assert tool_names >= admin_registered_server["tools"], (
            f"Refresh did not return the registered tool set — got {tool_names}"
        )


# =============================================================================
# Progressive disclosure: the contract facet vs the operations facet
# =============================================================================


class TestServerFacetsDiscloseByRole:
    """The projection from PDR-002, against a live registry.

    A user needs to know what a server can do; they do not need to know where it
    lives or how it authenticates. Unit tests pin the shape — only a live stack
    proves the deployed routes and the deployed platform_admin_roles agree.
    """

    async def test_inventory_withholds_operational_detail(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """An analyst listing servers gets the contract, not the plumbing."""
        response = await authenticated_client.get(
            f"{xylem_url}/gateway/servers",
            params={"limit": 100},
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200, response.text

        servers = response.json()["items"]
        assert servers, "registry is empty — cannot verify the projection"
        for server in servers:
            assert {"id", "name", "transport", "health_status"} <= set(server)
            assert "endpoint" not in server, (
                f"endpoint leaked to a non-admin for {server['id']}"
            )
            assert "metadata" not in server, (
                f"metadata leaked to a non-admin for {server['id']}"
            )

    @pytest.mark.failure_mode
    async def test_analyst_is_refused_the_operations_facet(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_registered_server: dict,
    ) -> None:
        """Operational detail is platform-admin only."""
        response = await authenticated_client.get(
            f"{xylem_url}/gateway/servers/"
            f"{admin_registered_server['server_id']}/operations",
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 403, (
            f"analyst reached the operations facet: {response.status_code} "
            f"{response.text}"
        )
        assert "platform administrator" in response.json()["detail"].lower(), (
            f"denial did not come from the platform-admin gate: {response.text}"
        )

    async def test_admin_reads_the_operations_facet(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_registered_server: dict,
    ) -> None:
        """An operator gets the endpoint back — the value, not just a 200."""
        server_id = admin_registered_server["server_id"]

        response = await admin_client.get(
            f"{xylem_url}/gateway/servers/{server_id}/operations",
            headers=admin_registered_server["headers"],
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["id"] == server_id
        assert body["endpoint"] == admin_registered_server["endpoint"]
        assert "tools_editable" not in body


class TestToolFacet:
    """GET /servers/{id}/tools — the facet that makes the registry explorable."""

    async def test_analyst_reads_a_servers_tools(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_registered_server: dict,
    ) -> None:
        """Read-gated, so exploring what an agent can do is ordinary work.

        Asserts the registered tool comes back by name, not merely that a list
        arrived — this route exists because the previous UI rendered a tools
        list from fields the API never returned.
        """
        response = await authenticated_client.get(
            f"{xylem_url}/gateway/servers/{admin_registered_server['server_id']}/tools",
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 200, response.text
        body = response.json()
        names = {t["definition"]["name"] for t in body["tools"]}
        assert names >= admin_registered_server["tools"]
        assert body["tool_count"] == len(names)
        assert body["hidden_count"] == 0

    async def test_analyst_is_not_shown_the_curation(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_registered_server: dict,
    ) -> None:
        """Curation is invisible to a non-admin — the point of curating."""
        body = (
            await authenticated_client.get(
                f"{xylem_url}/gateway/servers/"
                f"{admin_registered_server['server_id']}/tools",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
        ).json()

        for entry in body["tools"]:
            assert entry["override"] is None
            assert entry["introspected"] is None

    async def test_admin_sees_the_introspected_definition_alongside(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_registered_server: dict,
    ) -> None:
        """An operator can compare effective against advertised."""
        body = (
            await admin_client.get(
                f"{xylem_url}/gateway/servers/"
                f"{admin_registered_server['server_id']}/tools",
                headers=admin_registered_server["headers"],
            )
        ).json()

        by_name = {t["definition"]["name"]: t for t in body["tools"]}
        entry = by_name[admin_registered_server["tool_name"]]
        assert entry["introspected"] is not None
        assert entry["introspected"]["name"] == admin_registered_server["tool_name"]
        # Nothing curated yet, so effective matches advertised exactly.
        assert entry["definition"] == entry["introspected"]
        assert entry["override"] is None

    @pytest.mark.failure_mode
    async def test_unknown_server_tools_is_404(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        response = await authenticated_client.get(
            f"{xylem_url}/gateway/servers/no-such-{unique_id}/tools",
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 404


# =============================================================================
# Tool curation: desired state that outlives observed state
# =============================================================================


class TestSingleToolFacet:
    """GET /servers/{id}/tools/{tool} — one tool's effective definition."""

    async def test_analyst_reads_one_tool_by_name(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_registered_server: dict,
    ) -> None:
        server_id = admin_registered_server["server_id"]
        tool_name = admin_registered_server["tool_name"]

        response = await authenticated_client.get(
            f"{xylem_url}/gateway/servers/{server_id}/tools/{tool_name}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 200, response.text
        assert response.json()["definition"]["name"] == tool_name

    async def test_unknown_tool_on_a_known_server_is_404(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_registered_server: dict,
    ) -> None:
        """404, not 200-with-null and not 500."""
        response = await authenticated_client.get(
            f"{xylem_url}/gateway/servers/"
            f"{admin_registered_server['server_id']}/tools/no_such_tool",
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 404, response.text

    async def test_a_withheld_tool_reads_404_not_403_for_an_analyst(
        self,
        admin_client: httpx.AsyncClient,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_registered_server: dict,
    ) -> None:
        """A withheld tool must be indistinguishable from one that never existed.

        403 would confirm the tool exists and tell an analyst there is something
        an operator chose to hide from them — which is itself the disclosure
        withholding is meant to prevent.
        """
        server_id = admin_registered_server["server_id"]
        tool_name = admin_registered_server["tool_name"]

        withheld = await admin_client.put(
            f"{xylem_url}/gateway/servers/{server_id}/tools/{tool_name}/override",
            json={"hidden": True},
            headers=admin_registered_server["headers"],
        )
        assert withheld.status_code == 200, withheld.text

        response = await authenticated_client.get(
            f"{xylem_url}/gateway/servers/{server_id}/tools/{tool_name}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 404, response.text
        # And an operator can still see it, or they could never un-hide it.
        admin_view = await admin_client.get(
            f"{xylem_url}/gateway/servers/{server_id}/tools/{tool_name}",
            headers=admin_registered_server["headers"],
        )
        assert admin_view.status_code == 200, admin_view.text
        assert admin_view.json()["override"]["hidden"] is True


class TestCurationSurvivesToolSetReplacement:
    """The property the whole two-column design exists for.

    put_tools replaces a server's tool set wholesale, so anything an operator
    edited in the introspected columns would survive until the next replacement
    and then vanish. Re-registering the copy at its own address re-reads the
    endpoint and drives that replacement through the deployed upsert. Only a
    live stack proves the deployed route, the deployed store and a real
    replacement agree on which column is whose. That the introspected columns
    track an endpoint whose wording changes is proven against a real
    PostgreSQL in ``src/xylem/tests/db/test_tool_override_preservation.py``,
    since no deployed endpoint rewords a tool on demand.
    """

    @staticmethod
    async def _reregister(
        admin_client: httpx.AsyncClient, xylem_url: str, server: dict
    ) -> None:
        replaced = await admin_client.post(
            f"{xylem_url}/gateway/servers",
            json=server["registration"],
            headers=server["headers"],
        )
        assert replaced.status_code in (200, 201), replaced.text

    async def test_curated_description_survives_replacement(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_registered_server: dict,
    ) -> None:
        server_id = admin_registered_server["server_id"]
        tool_name = admin_registered_server["tool_name"]
        headers = admin_registered_server["headers"]

        curated = await admin_client.put(
            f"{xylem_url}/gateway/servers/{server_id}/tools/{tool_name}/override",
            json={"description": "Curated wording an agent should read"},
            headers=headers,
        )
        assert curated.status_code == 200, curated.text

        await self._reregister(admin_client, xylem_url, admin_registered_server)

        after = await admin_client.get(
            f"{xylem_url}/gateway/servers/{server_id}/tools/{tool_name}",
            headers=headers,
        )
        assert after.status_code == 200, after.text
        body = after.json()
        assert body["definition"]["description"] == (
            "Curated wording an agent should read"
        ), (
            "the tool-set replacement erased the curation — desired state is "
            "sitting in a column that observed state owns"
        )
        assert body["override"]["description"] == (
            "Curated wording an agent should read"
        )

    async def test_hidden_survives_replacement_and_stays_withheld(
        self,
        admin_client: httpx.AsyncClient,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_registered_server: dict,
    ) -> None:
        """A withheld tool must not reappear to an analyst after a replacement."""
        server_id = admin_registered_server["server_id"]
        tool_name = admin_registered_server["tool_name"]
        headers = admin_registered_server["headers"]

        await admin_client.put(
            f"{xylem_url}/gateway/servers/{server_id}/tools/{tool_name}/override",
            json={"hidden": True},
            headers=headers,
        )
        await self._reregister(admin_client, xylem_url, admin_registered_server)

        analyst_view = await authenticated_client.get(
            f"{xylem_url}/gateway/servers/{server_id}/tools",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert analyst_view.status_code == 200, analyst_view.text
        body = analyst_view.json()
        names = {t["definition"]["name"] for t in body["tools"]}
        assert tool_name not in names, (
            f"the withheld tool came back after a replacement: {sorted(names)}"
        )
        assert admin_registered_server["sibling_tool_name"] in names
        assert body["hidden_count"] == 1, (
            f"the withheld tool stopped being counted after a replacement: {body}"
        )

    async def test_curation_does_not_overwrite_the_introspected_definition(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_registered_server: dict,
    ) -> None:
        """Preservation carries the override, it does not pin the whole row.

        After a replacement the introspected column holds what the endpoint
        answered again, and the curated value sits beside it untouched.
        """
        server_id = admin_registered_server["server_id"]
        tool_name = admin_registered_server["tool_name"]
        headers = admin_registered_server["headers"]

        await admin_client.put(
            f"{xylem_url}/gateway/servers/{server_id}/tools/{tool_name}/override",
            json={"title": "Curated title", "description": "Curated wording"},
            headers=headers,
        )
        await self._reregister(admin_client, xylem_url, admin_registered_server)

        body = (
            await admin_client.get(
                f"{xylem_url}/gateway/servers/{server_id}/tools/{tool_name}",
                headers=headers,
            )
        ).json()

        advertised = admin_registered_server["advertised"]
        assert body["introspected"]["description"] == advertised
        assert body["override"]["title"] == "Curated title"
        assert body["definition"]["title"] == "Curated title"
        assert body["definition"]["description"] == "Curated wording"

    async def test_revert_restores_the_advertised_definition(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_registered_server: dict,
    ) -> None:
        server_id = admin_registered_server["server_id"]
        tool_name = admin_registered_server["tool_name"]
        headers = admin_registered_server["headers"]
        url = f"{xylem_url}/gateway/servers/{server_id}/tools/{tool_name}/override"

        await admin_client.put(url, json={"description": "Curated"}, headers=headers)
        reverted = await admin_client.delete(url, headers=headers)

        assert reverted.status_code == 200, reverted.text
        body = reverted.json()
        assert body["override"] is None
        advertised = admin_registered_server["advertised"]
        assert body["definition"]["description"] == advertised

    @pytest.mark.failure_mode
    async def test_analyst_cannot_curate_a_global_tool(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_registered_server: dict,
    ) -> None:
        """The fixture's tools are unscoped, so platform admin is required.

        A workspace owner holds `write` and `manage` and still cannot curate a
        tool every tenant shares — workspace authority is not platform authority.
        """
        response = await authenticated_client.put(
            f"{xylem_url}/gateway/servers/"
            f"{admin_registered_server['server_id']}/tools/"
            f"{admin_registered_server['tool_name']}/override",
            json={"hidden": True},
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 403, (
            f"analyst curated a globally visible tool: {response.status_code} "
            f"{response.text}"
        )
        assert "platform administrator" in response.json()["detail"].lower()


# =============================================================================
# The invariant that decides whether curation means anything
# =============================================================================


async def _menu(mcp_url: str, headers: dict[str, str], timeout: float) -> dict:
    """One MCP session, one ``list_tools`` — deliberately never a poll.

    The agent tool menu is authoritative at request time: every
    ``ListToolsRequest`` read-repairs the serving replica from the registry
    before answering (``PassthroughToolManager.build_list_tools_filter``), so a
    single read reflects every registration, withhold, revert and rewording
    that committed before it — on whichever replica the round-robin picks.

    These tests once polled here, to a "convergence bound" derived from the
    per-replica refresh timer. That poll encoded the defect as if it were the
    contract: curation is a single API call, and an external caller must not
    have to wait for a distributed cache to settle. If an assertion over this
    single read flakes again, the read-repair has regressed — fix xylem, do not
    reintroduce a poll (or a retry) here.
    """
    from conftest import create_mcp_session

    async with create_mcp_session(mcp_url, headers, timeout) as session:
        return {t.name: t for t in (await session.list_tools()).tools}


class TestCurationReachesTheAgentToolMenu:
    """A withheld tool must leave the MCP surface, not just the REST facet.

    PDR-002 invariant 2. An override that only reached REST would do nothing to
    the thing it exists to control — the tool menu an agent is handed. The REST
    facet, the store's search and the store's enumeration are each covered
    elsewhere; none of them is the surface an agent actually connects to.

    Driven over MCP for that reason. This is the same shape of gap as the
    unscoped-tool audit: proving the store can withhold a tool does not prove
    the path an agent uses does.
    """

    async def test_withheld_tool_disappears_from_the_mcp_tool_list(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        auth_headers: dict[str, str],
        mcp_timeout_standard: float,
        admin_registered_server: dict,
    ) -> None:
        from conftest import xylem_gateway_mcp_url

        server_id = admin_registered_server["server_id"]
        tool_name = admin_registered_server["tool_name"]
        qualified = f"{server_id}_{tool_name}"
        mcp_url = xylem_gateway_mcp_url(xylem_url)

        # A single read straight after registration. Appearance is request-time
        # too — the list read-repairs the serving replica from the registry —
        # so the tool must be present on the FIRST read no matter which replica
        # answers. This is the direction the merge-train failure proved: the
        # read landed on a replica whose timer hadn't pulled a 2-second-old
        # registration. Present before curation also keeps the withhold
        # assertion honest — an absent tool would "pass" for the wrong reason.
        before = set(await _menu(mcp_url, auth_headers, mcp_timeout_standard))
        assert qualified in before, (
            f"{qualified} missing from the first menu read after registration — "
            "a registered tool must appear on the next list on every replica, "
            "not after the per-replica cache refreshes"
        )

        withheld = await admin_client.put(
            f"{xylem_url}/gateway/servers/{server_id}/tools/{tool_name}/override",
            json={"hidden": True},
            headers=admin_registered_server["headers"],
        )
        assert withheld.status_code == 200, withheld.text

        # A single read straight after the withhold. The registry snapshot the
        # list repairs from excludes hidden tools, so the tool is gone from the
        # very next list on whichever replica serves it. Polling here would let
        # the test pass on eventual convergence and would not gate this
        # guarantee — it would still be green if the read-repair were removed
        # and the menu fell back to the 10s per-replica cache.
        after = set(await _menu(mcp_url, auth_headers, mcp_timeout_standard))
        assert qualified not in after, (
            f"{qualified} is still in the agent tool menu on the first read after "
            "being withheld — curation must be authoritative at request time, not "
            "merely eventually consistent through the per-replica menu cache"
        )
        # Only that tool goes. A curation write that emptied the menu would also
        # satisfy the assertion above, so this has to check something survived.
        #
        # Scoped to this test's OWN server rather than the menu's total size: a
        # count delta over the shared menu breaks whenever a neighbouring
        # component test unregisters a server between the two snapshots, which
        # fails on unrelated MRs sharing the review cluster. A sibling tool on
        # the same registration cannot be perturbed by that churn.
        sibling = f"{server_id}_{admin_registered_server['sibling_tool_name']}"
        assert sibling in before, (
            f"{sibling} was not in the menu to begin with, so its survival "
            "proves nothing"
        )
        assert sibling in after, (
            f"withholding {qualified} also removed its sibling {sibling} — "
            "curation took out more than the one tool it was aimed at"
        )

    async def test_reverting_returns_the_tool_to_the_agent_menu(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        auth_headers: dict[str, str],
        mcp_timeout_standard: float,
        admin_registered_server: dict,
    ) -> None:
        """Withholding must be reversible on the agent surface too.

        A one-way door would make `hidden` unusable in practice: an operator who
        withheld a tool to triage an incident could never put it back.
        """
        from conftest import xylem_gateway_mcp_url

        server_id = admin_registered_server["server_id"]
        tool_name = admin_registered_server["tool_name"]
        qualified = f"{server_id}_{tool_name}"
        mcp_url = xylem_gateway_mcp_url(xylem_url)
        url = f"{xylem_url}/gateway/servers/{server_id}/tools/{tool_name}/override"

        await admin_client.put(
            url, json={"hidden": True}, headers=admin_registered_server["headers"]
        )
        reverted = await admin_client.delete(
            url, headers=admin_registered_server["headers"]
        )
        assert reverted.status_code == 200, reverted.text

        menu = await _menu(mcp_url, auth_headers, mcp_timeout_standard)
        assert qualified in menu, (
            f"{qualified} did not come back on the first menu read after the "
            "override was reverted — un-hiding must be as request-time "
            "authoritative as hiding"
        )

    async def test_a_curated_description_is_what_the_agent_reads(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        auth_headers: dict[str, str],
        mcp_timeout_standard: float,
        admin_registered_server: dict,
    ) -> None:
        """Rewording is the other half — and the one an LLM actually consumes.

        A description is what an agent reads to decide whether to call a tool, so
        an override that REST honours but MCP ignores would leave the agent
        reading wording no operator approved.
        """
        from conftest import xylem_gateway_mcp_url

        server_id = admin_registered_server["server_id"]
        tool_name = admin_registered_server["tool_name"]
        qualified = f"{server_id}_{tool_name}"
        curated = "Curated wording the agent must read"

        applied = await admin_client.put(
            f"{xylem_url}/gateway/servers/{server_id}/tools/{tool_name}/override",
            json={"description": curated},
            headers=admin_registered_server["headers"],
        )
        assert applied.status_code == 200, applied.text

        tools = await _menu(
            xylem_gateway_mcp_url(xylem_url), auth_headers, mcp_timeout_standard
        )

        assert qualified in tools, f"{qualified} missing from the agent menu"
        described = tools[qualified].description or ""

        # Containment, not equality: the passthrough prefixes every description
        # with "[Passthrough: <server_id>]" so an agent can see which server a
        # tool came from. That prefix is intended, so the property under test is
        # that the curated wording is what got wrapped — and that the wording it
        # replaced is gone.
        assert curated in described, (
            f"the agent is not reading the curated description: {described!r}"
        )
        assert admin_registered_server["advertised"] not in described, (
            "the server's original wording is still what the agent reads: "
            f"{described!r}"
        )


# =============================================================================
# Surfaces that had unit coverage but no live coverage
# =============================================================================


class TestServerUpdate:
    """PATCH /servers/{id} against the deployed route.

    Store tests prove a partial update writes only the columns named. Only a live
    run proves the deployed route is gated, reachable, and does not clobber what
    the caller left out.
    """

    async def test_admin_patches_one_field_and_the_rest_survive(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_registered_server: dict,
    ) -> None:
        server_id = admin_registered_server["server_id"]
        headers = admin_registered_server["headers"]

        before = (
            await admin_client.get(
                f"{xylem_url}/gateway/servers/{server_id}/operations",
                headers=headers,
            )
        ).json()

        patched = await admin_client.patch(
            f"{xylem_url}/gateway/servers/{server_id}",
            json={"heartbeat_interval_seconds": 120},
            headers=headers,
        )
        assert patched.status_code == 200, patched.text

        after = patched.json()
        assert after["heartbeat_interval_seconds"] == 120
        # Everything unmentioned is untouched — the property a full-replacement
        # upsert would silently break.
        assert after["endpoint"] == before["endpoint"]
        assert after["metadata"] == before["metadata"]
        assert after["heartbeat_enabled"] == before["heartbeat_enabled"]

    @pytest.mark.failure_mode
    async def test_analyst_cannot_patch_a_server(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_registered_server: dict,
    ) -> None:
        response = await authenticated_client.patch(
            f"{xylem_url}/gateway/servers/{admin_registered_server['server_id']}",
            json={"heartbeat_interval_seconds": 120},
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 403, (
            f"analyst patched a server: {response.status_code} {response.text}"
        )
        assert "platform administrator" in response.json()["detail"].lower()

    @pytest.mark.failure_mode
    async def test_id_cannot_be_patched(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_registered_server: dict,
    ) -> None:
        """422, not a silently ignored key — id is what tool rows reference."""
        response = await admin_client.patch(
            f"{xylem_url}/gateway/servers/{admin_registered_server['server_id']}",
            json={"id": "renamed-out-from-under-its-tools"},
            headers=admin_registered_server["headers"],
        )

        assert response.status_code == 422, response.text


class TestCuratableByMeIsHonest:
    """The facet's `curatable_by_me` must agree with the deployed write gate.

    Unit tests assert they agree because the flag calls the gate. This asserts it
    on a real deployment, where the gate depends on Warden's resolution of the
    caller — which no unit test exercises.
    """

    async def test_the_flag_matches_what_the_write_actually_does(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_registered_server: dict,
    ) -> None:
        server_id = admin_registered_server["server_id"]
        tool_name = admin_registered_server["tool_name"]

        listed = await authenticated_client.get(
            f"{xylem_url}/gateway/servers/{server_id}/tools",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert listed.status_code == 200, listed.text
        entry = next(
            t for t in listed.json()["tools"] if t["definition"]["name"] == tool_name
        )

        attempted = await authenticated_client.put(
            f"{xylem_url}/gateway/servers/{server_id}/tools/{tool_name}/override",
            json={"hidden": True},
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        permitted = attempted.status_code == 200
        assert permitted == entry["curatable_by_me"], (
            f"facet said curatable_by_me={entry['curatable_by_me']} but the "
            f"write returned {attempted.status_code} — the flag and the gate "
            "disagree on a real deployment"
        )
        # Curation is platform-admin only on one axis, so an analyst is offered
        # nothing here regardless of the tool's workspace stamp.
        assert entry["curatable_by_me"] is False

    async def test_an_operator_is_told_they_may_curate(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_registered_server: dict,
    ) -> None:
        listed = await admin_client.get(
            f"{xylem_url}/gateway/servers/{admin_registered_server['server_id']}/tools",
            headers=admin_registered_server["headers"],
        )

        assert listed.status_code == 200, listed.text
        assert listed.json()["tools"], "operator saw no tools to curate"
        assert all(t["curatable_by_me"] for t in listed.json()["tools"])


class TestUnscopedAuditSeesWithheldTools:
    """The audit must report a withheld tool, not omit it.

    A withheld tool is still unscoped and still a scoping concern. The existing
    audit test asserts only the response shape, so this is the behaviour guard.
    """

    async def test_a_withheld_unscoped_tool_is_still_audited(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        admin_registered_server: dict,
    ) -> None:
        server_id = admin_registered_server["server_id"]
        tool_name = admin_registered_server["tool_name"]
        headers = admin_registered_server["headers"]

        await admin_client.put(
            f"{xylem_url}/gateway/servers/{server_id}/tools/{tool_name}/override",
            json={"hidden": True},
            headers=headers,
        )

        audit = await admin_client.get(
            f"{xylem_url}/gateway/tools/audit/unscoped", headers=headers
        )

        assert audit.status_code == 200, audit.text
        assert audit.json()["total_tools"] < _AUDIT_WINDOW, (
            f"the registry holds at least {_AUDIT_WINDOW} tools, the most the "
            "audit reads, so a missing tool proves nothing about withholding"
        )
        reported = audit.json()["by_server"].get(server_id, [])
        assert tool_name in reported, (
            "the audit omitted a withheld unscoped tool, so it under-reports "
            f"exactly what it exists to find: {audit.json()}"
        )
