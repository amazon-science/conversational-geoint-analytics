"""Tool-override document semantics and the refresh-survival invariant.

An override is one full document per tool, not a patch: every PUT replaces the
whole document, absent keys fall back to the introspected definition, and a
document that changes nothing is stored as no override at all. A client that
toggles one flag must therefore resend the fields it wants to keep — the
server will not merge them in.

The second half is PDR-002's defining invariant on the route where it is
easiest to lose: ``POST /servers/{id}/refresh`` wipes the server's tool
projection and rebuilds it from live introspection (``put_tools``). The
fixture is a test-owned copy of a live server, the only way a registry row
gets tools, so the refresh genuinely replaces the rows the override must
outlive.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/xylem/test_tool_curation_semantics.py -v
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


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
async def curation_server(
    admin_client: httpx.AsyncClient,
    xylem_url: str,
    admin_workspace_id: str,
    unique_id: str,
) -> AsyncGenerator[dict, None]:
    """A copy of a live server whose tools Xylem read from its endpoint.

    The copy's tools are unscoped, which the audit test relies on. Deleting
    the server on teardown removes its tools and every override with them, so
    no per-test override bookkeeping can be missed on failure.
    """
    headers = {"X-Fangorn-Workspace": admin_workspace_id}
    copy = await register_live_server_copy(
        admin_client,
        xylem_url,
        headers,
        f"test-curation-{unique_id}",
        min_tools=1,
    )
    tool_name = sorted(copy.tools)[0]
    base_url = f"{xylem_url}/gateway/servers/{copy.server_id}"

    yield {
        "server_id": copy.server_id,
        "tool_name": tool_name,
        "advertised": copy.tools[tool_name],
        "headers": headers,
        "base_url": base_url,
        "tool_url": f"{base_url}/tools/{tool_name}",
        "override_url": f"{base_url}/tools/{tool_name}/override",
    }

    deleted = await admin_client.delete(base_url, headers=headers)
    assert deleted.status_code == 200, (
        f"teardown leaked server {copy.server_id} into the shared registry: "
        f"{deleted.status_code} {deleted.text}"
    )


# =============================================================================
# The override is one full document, not a patch
# =============================================================================


class TestOverrideIsAFullDocument:
    """PUT replaces the whole override; nothing is merged from the last one."""

    async def test_a_full_document_carries_curation_through_a_hidden_toggle(
        self,
        admin_client: httpx.AsyncClient,
        curation_server: dict,
    ) -> None:
        """Resending title+description alongside the toggle keeps them.

        This is the write a correct client makes when an operator hides an
        already-reworded tool: the toggle request carries the full current
        document, so the rewording survives the toggle.
        """
        headers = curation_server["headers"]

        curated = await admin_client.put(
            curation_server["override_url"],
            json={"title": "Curated title", "description": "Curated description"},
            headers=headers,
        )
        assert curated.status_code == 200, curated.text

        toggled = await admin_client.put(
            curation_server["override_url"],
            json={
                "title": "Curated title",
                "description": "Curated description",
                "hidden": True,
            },
            headers=headers,
        )
        assert toggled.status_code == 200, toggled.text

        body = (
            await admin_client.get(curation_server["tool_url"], headers=headers)
        ).json()
        assert body["override"]["hidden"] is True
        assert body["definition"]["title"] == "Curated title", (
            "the hidden toggle erased the curated title even though the "
            f"request carried it: {body['override']}"
        )
        assert body["definition"]["description"] == "Curated description", (
            "the hidden toggle erased the curated description even though the "
            f"request carried it: {body['override']}"
        )

    async def test_absent_keys_fall_back_to_the_introspected_definition(
        self,
        admin_client: httpx.AsyncClient,
        curation_server: dict,
    ) -> None:
        """A partial document drops what it omits — PUT is replace, not merge.

        This server-side rule is what makes a toggle-only client write a bug:
        ``{"hidden": false}`` alone changes nothing effective, so the store
        keeps no override at all and the tool reads as upstream advertises.
        """
        headers = curation_server["headers"]

        curated = await admin_client.put(
            curation_server["override_url"],
            json={
                "title": "Curated title",
                "description": "Curated description",
                "hidden": True,
            },
            headers=headers,
        )
        assert curated.status_code == 200, curated.text

        # The buggy-client shape: a bare toggle that resends nothing else.
        toggled = await admin_client.put(
            curation_server["override_url"],
            json={"hidden": False},
            headers=headers,
        )
        assert toggled.status_code == 200, toggled.text

        body = (
            await admin_client.get(curation_server["tool_url"], headers=headers)
        ).json()
        assert body["definition"]["description"] == curation_server["advertised"], (
            f"an omitted description was merged from the previous document: {body}"
        )
        assert body["definition"] == body["introspected"], (
            f"an omitted field was merged from the previous document: {body}"
        )
        # {"hidden": false} overrides nothing, so no override document remains.
        assert body["override"] is None, (
            "a no-op document is sitting on the tool as if it curated "
            f"something: {body['override']}"
        )


# =============================================================================
# The override outlives a real re-introspection
# =============================================================================


class TestOverrideSurvivesRefresh:
    """POST /refresh replaces the tool rows; the override must not go with them."""

    async def test_curated_description_survives_a_real_refresh(
        self,
        admin_client: httpx.AsyncClient,
        curation_server: dict,
    ) -> None:
        headers = curation_server["headers"]
        base = curation_server["base_url"]
        tool_name = curation_server["tool_name"]
        tool_url = f"{base}/tools/{tool_name}"

        before = await admin_client.get(tool_url, headers=headers)
        assert before.status_code == 200, before.text
        advertised = before.json()["introspected"]["description"]
        curated_text = "Curated wording that must outlive a refresh"
        assert advertised != curated_text

        curated = await admin_client.put(
            f"{tool_url}/override",
            json={"description": curated_text},
            headers=headers,
        )
        assert curated.status_code == 200, curated.text

        refreshed = await admin_client.post(f"{base}/refresh", headers=headers)
        assert refreshed.status_code == 200, refreshed.text
        # The refresh response is the effective view: the rebuilt rows already
        # have the override merged back in, not the raw upstream wording.
        by_name = {t["name"]: t for t in refreshed.json()["tools"]}
        assert by_name[tool_name]["description"] == curated_text, (
            "the refresh response serves upstream wording, not the curation — "
            "every refresh consumer reads an uncurated definition"
        )

        after = await admin_client.get(tool_url, headers=headers)
        assert after.status_code == 200, after.text
        body = after.json()
        assert body["override"]["description"] == curated_text, (
            "the refresh erased the override document itself — desired state "
            "died with the observed rows it was meant to outlive"
        )
        assert body["definition"]["description"] == curated_text
        assert body["introspected"]["description"] == advertised, (
            "the refresh did not rebuild the introspected column from the live "
            "server — either the refresh short-circuited (this test then proves "
            f"nothing) or the override froze the whole row: {body}"
        )


# =============================================================================
# The unscoped audit is a platform report, not a workspace one
# =============================================================================


class TestUnscopedAuditIsPlatformGated:
    """GET /tools/audit/unscoped spans every workspace, so it takes the platform role."""

    async def test_admin_reads_a_report_that_names_real_unscoped_tools(
        self,
        admin_client: httpx.AsyncClient,
        xylem_url: str,
        curation_server: dict,
    ) -> None:
        """The report contains the fixture's unscoped tool, not just counts."""
        response = await admin_client.get(
            f"{xylem_url}/gateway/tools/audit/unscoped",
            headers=curation_server["headers"],
        )

        assert response.status_code == 200, response.text
        body = response.json()
        # The route builds this report from a single 500-tool page
        # (search_tools(limit=500, include_hidden=True) in
        # src/xylem/fangorn/xylem/api/rest/routes/tools.py). Once the shared registry
        # outgrows that window the fixture's tool can fall outside it and the
        # containment check below stops being sound — fail loudly on the
        # premise here rather than flaking on the lookup.
        assert body["total_tools"] < 500, (
            "the registry has outgrown the audit route's 500-tool window; "
            "this test's by_server containment assertion no longer holds"
        )
        # The fixture's tool carries no workspace stamp, so the audit must
        # report it under its server — the value, not merely the shape.
        reported = body["by_server"].get(curation_server["server_id"], [])
        assert curation_server["tool_name"] in reported, (
            f"the audit did not report a known unscoped tool: {body['by_server']}"
        )
        assert body["unscoped_count"] >= len(reported)
        assert body["total_tools"] >= body["unscoped_count"]

    @pytest.mark.failure_mode
    async def test_workspace_manage_is_refused_the_audit(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """A workspace owner holds ``manage`` and still may not read it.

        The report crosses every tenant, so the strongest workspace principal
        is exactly the caller the platform gate must refuse. The 403 body is
        asserted because AuthMiddleware also answers 403 for a membership
        denial — without checking which gate spoke, this would pass for a
        caller who simply named a workspace they are not in.
        """
        response = await authenticated_client.get(
            f"{xylem_url}/gateway/tools/audit/unscoped",
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 403, (
            "a workspace owner read the cross-tenant audit: "
            f"{response.status_code} {response.text}"
        )
        assert "platform administrator" in response.json()["detail"].lower(), (
            f"denial did not come from the platform-admin gate: {response.text}"
        )
