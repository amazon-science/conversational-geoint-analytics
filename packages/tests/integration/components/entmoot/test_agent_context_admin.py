"""Integration tests for the platform skill, context and base prompt admin API.

Against a deployed Entmoot, through the gateway, Warden's platform-admin gate
and the migrated ``entmoot`` schema:

    /admin/skills          — list, create, edit, reset, delete
    /admin/context-blocks  — list, create, edit, delete (enabled-total budget)
    /admin/system-prompt   — read, override, reset the chat base prompt

What only a cluster can show: the built-ins are present with no deploy step
(Entmoot seeds them at startup), only a platform admin reaches these routes,
and a normal chat agent is still served to a non-admin.

Shared state is protected: every record a test creates is its own, removed in
teardown; context blocks are created disabled so no other test's chat sees
them; the base prompt is probed by writes the API refuses before storing (a
stale revision, a template that cannot render), and the one override a test
stores adds only an inert HTML comment and is undone in teardown.

Admin requests use ``admin_client`` with ``admin_workspace_id``; non-admin
requests send the analyst's own workspace, so a 403 is the platform-admin gate
and not a workspace-membership denial (see ``fixtures/auth.py``).
"""

from collections.abc import AsyncGenerator
from pathlib import Path

import httpx
import pytest

pytestmark = [
    pytest.mark.component,
    pytest.mark.usefixtures("require_entmoot"),
]

_SHIPPED_SKILLS = sorted(
    path.parent.name
    for path in (
        Path(__file__).resolve().parents[5] / "src/entmoot/fangorn/entmoot/skills"
    ).glob("*/SKILL.md")
)

# Entmoot's default ENTMOOT_CONTEXT_MAX_CHARS; one block over it can never be
# enabled, whatever else is enabled.
_CONTEXT_MAX_CHARS = 20_000


@pytest.fixture
def admin_headers(admin_workspace_id: str) -> dict[str, str]:
    return {"X-Fangorn-Workspace": admin_workspace_id}


@pytest.fixture
async def custom_skill(
    admin_client: httpx.AsyncClient,
    entmoot_url: str,
    admin_headers: dict[str, str],
    unique_id: str,
) -> AsyncGenerator[dict, None]:
    """A disabled custom skill this test owns, deleted afterwards."""
    name = f"itest-admin-{unique_id}"
    created = await admin_client.post(
        f"{entmoot_url}/admin/skills",
        json={
            "name": name,
            "description": "Integration test fixture; never offered.",
            "instructions": "# Fixture\n\nNothing to do.",
            "sdk_scopes": ["spatial"],
            "enabled": False,
        },
        headers=admin_headers,
    )
    assert created.status_code == 201, created.text
    try:
        yield created.json()
    finally:
        await admin_client.delete(
            f"{entmoot_url}/admin/skills/{name}", headers=admin_headers
        )


@pytest.fixture
async def disabled_block(
    admin_client: httpx.AsyncClient,
    entmoot_url: str,
    admin_headers: dict[str, str],
    unique_id: str,
) -> AsyncGenerator[dict, None]:
    """A disabled context block too large to ever enable, deleted afterwards."""
    created = await admin_client.post(
        f"{entmoot_url}/admin/context-blocks",
        json={
            "title": f"itest-{unique_id}",
            "body": "x" * (_CONTEXT_MAX_CHARS + 1),
            "enabled": False,
        },
        headers=admin_headers,
    )
    assert created.status_code == 201, created.text
    try:
        yield created.json()
    finally:
        await admin_client.delete(
            f"{entmoot_url}/admin/context-blocks/{created.json()['id']}",
            headers=admin_headers,
        )


@pytest.fixture
async def marked_override(
    admin_client: httpx.AsyncClient,
    entmoot_url: str,
    admin_headers: dict[str, str],
    unique_id: str,
) -> AsyncGenerator[str, None]:
    """An override that is the shipped prompt plus one inert marker line.

    Chats running meanwhile see only an extra HTML comment, and teardown resets
    to the shipped prompt. Skipped when an admin override is already in force,
    so a real override is never overwritten or re-stamped.
    """
    url = f"{entmoot_url}/admin/system-prompt"
    before = (await admin_client.get(url, headers=admin_headers)).json()
    if before["is_modified"]:
        pytest.skip("an admin override is in force")
    marker = f"itest-override-{unique_id}"
    saved = await admin_client.put(
        url,
        json={
            "expected_revision": before["revision"],
            "template": f"{before['template']}\n<!-- {marker} -->\n",
        },
        headers=admin_headers,
    )
    assert saved.status_code == 200, saved.text
    try:
        yield marker
    finally:
        await _restore_prompt(admin_client, url, admin_headers, before, saved)


async def _restore_prompt(
    admin_client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    before: dict,
    saved: httpx.Response,
) -> None:
    """Undo a base prompt write: back to the prior override, or the shipped one."""
    revision = saved.json()["revision"]
    if before["is_modified"]:
        restored = await admin_client.put(
            url,
            json={"expected_revision": revision, "template": before["template"]},
            headers=headers,
        )
    else:
        restored = await admin_client.post(
            f"{url}/reset", json={"expected_revision": revision}, headers=headers
        )
    assert restored.status_code == 200, restored.text


class TestBuiltinSkills:
    async def test_every_shipped_builtin_is_present_with_no_deploy_step(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_headers: dict[str, str],
    ) -> None:
        """Entmoot seeds the built-ins it ships at startup; nothing else does."""
        response = await admin_client.get(
            f"{entmoot_url}/admin/skills", headers=admin_headers
        )
        assert response.status_code == 200, response.text
        builtins = sorted(
            skill["name"] for skill in response.json() if skill["origin"] == "builtin"
        )
        assert _SHIPPED_SKILLS, (
            "no SKILL.md found under src/entmoot/fangorn/entmoot/skills"
        )
        assert builtins == _SHIPPED_SKILLS

    async def test_a_builtin_cannot_be_deleted(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_headers: dict[str, str],
    ) -> None:
        response = await admin_client.delete(
            f"{entmoot_url}/admin/skills/{_SHIPPED_SKILLS[0]}", headers=admin_headers
        )
        assert response.status_code == 409, response.text


class TestCustomSkills:
    async def test_a_stale_edit_conflicts_with_the_current_revision(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_headers: dict[str, str],
        custom_skill: dict,
    ) -> None:
        url = f"{entmoot_url}/admin/skills/{custom_skill['name']}"
        edited = await admin_client.patch(
            url,
            json={
                "expected_revision": custom_skill["revision"],
                "instructions": "# Fixture\n\nEdited.",
            },
            headers=admin_headers,
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["revision"] > custom_skill["revision"]

        stale = await admin_client.patch(
            url,
            json={"expected_revision": custom_skill["revision"], "lead_only": True},
            headers=admin_headers,
        )
        assert stale.status_code == 409, stale.text
        assert stale.json()["detail"]["current_revision"] == edited.json()["revision"]

    async def test_an_unknown_sdk_scope_is_refused(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_headers: dict[str, str],
        custom_skill: dict,
    ) -> None:
        """A typo'd scope would otherwise save and silently hide the skill."""
        response = await admin_client.patch(
            f"{entmoot_url}/admin/skills/{custom_skill['name']}",
            json={
                "expected_revision": custom_skill["revision"],
                "sdk_scopes": ["spatail"],
            },
            headers=admin_headers,
        )
        assert response.status_code == 422, response.text
        assert "spatail" in response.text

    async def test_a_custom_skill_cannot_be_reset(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_headers: dict[str, str],
        custom_skill: dict,
    ) -> None:
        response = await admin_client.post(
            f"{entmoot_url}/admin/skills/{custom_skill['name']}/reset",
            json={"expected_revision": custom_skill["revision"]},
            headers=admin_headers,
        )
        assert response.status_code == 409, response.text

    async def test_delete_removes_it(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_headers: dict[str, str],
        custom_skill: dict,
    ) -> None:
        url = f"{entmoot_url}/admin/skills/{custom_skill['name']}"
        assert (
            await admin_client.delete(url, headers=admin_headers)
        ).status_code == 204
        listed = await admin_client.get(
            f"{entmoot_url}/admin/skills", headers=admin_headers
        )
        assert custom_skill["name"] not in {s["name"] for s in listed.json()}


class TestContextBlocks:
    async def test_enabling_a_block_over_the_budget_is_refused(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_headers: dict[str, str],
        disabled_block: dict,
    ) -> None:
        url = f"{entmoot_url}/admin/context-blocks/{disabled_block['id']}"
        response = await admin_client.patch(
            url,
            json={"expected_revision": disabled_block["revision"], "enabled": True},
            headers=admin_headers,
        )
        assert response.status_code == 422, response.text
        listed = await admin_client.get(
            f"{entmoot_url}/admin/context-blocks", headers=admin_headers
        )
        (stored,) = [b for b in listed.json() if b["id"] == disabled_block["id"]]
        assert stored["enabled"] is False

    async def test_a_stale_edit_conflicts(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_headers: dict[str, str],
        disabled_block: dict,
    ) -> None:
        url = f"{entmoot_url}/admin/context-blocks/{disabled_block['id']}"
        edited = await admin_client.patch(
            url,
            json={"expected_revision": disabled_block["revision"], "position": 7},
            headers=admin_headers,
        )
        assert edited.status_code == 200, edited.text
        stale = await admin_client.patch(
            url,
            json={"expected_revision": disabled_block["revision"], "position": 8},
            headers=admin_headers,
        )
        assert stale.status_code == 409, stale.text
        assert stale.json()["detail"]["current_revision"] == edited.json()["revision"]


class TestSystemPrompt:
    async def test_reads_the_template_in_force(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_headers: dict[str, str],
    ) -> None:
        response = await admin_client.get(
            f"{entmoot_url}/admin/system-prompt", headers=admin_headers
        )
        assert response.status_code == 200, response.text
        prompt = response.json()
        assert prompt["agent_id"] == "chat"
        assert prompt["template"].strip()
        assert prompt["is_modified"] == (prompt["revision"] > 0)

    @pytest.mark.parametrize(
        "template",
        ["Hello {{ no_such_variable }}", "{% if false %}never{% endif %}"],
        ids=["undefined-variable", "renders-blank"],
    )
    async def test_a_template_that_cannot_run_is_refused(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_headers: dict[str, str],
        template: str,
    ) -> None:
        url = f"{entmoot_url}/admin/system-prompt"
        current = (await admin_client.get(url, headers=admin_headers)).json()
        response = await admin_client.put(
            url,
            json={"expected_revision": current["revision"], "template": template},
            headers=admin_headers,
        )
        if response.status_code == 200:
            await _restore_prompt(admin_client, url, admin_headers, current, response)
        assert response.status_code == 422, response.text
        after = await admin_client.get(url, headers=admin_headers)
        assert after.json()["template"] == current["template"]

    async def test_a_stale_save_conflicts(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_headers: dict[str, str],
    ) -> None:
        current = await admin_client.get(
            f"{entmoot_url}/admin/system-prompt", headers=admin_headers
        )
        revision = current.json()["revision"]
        response = await admin_client.put(
            f"{entmoot_url}/admin/system-prompt",
            json={"expected_revision": revision + 1_000_000, "template": "Probe."},
            headers=admin_headers,
        )
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["current_revision"] == revision

    async def test_a_stale_reset_conflicts(
        self,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        admin_headers: dict[str, str],
    ) -> None:
        current = await admin_client.get(
            f"{entmoot_url}/admin/system-prompt", headers=admin_headers
        )
        response = await admin_client.post(
            f"{entmoot_url}/admin/system-prompt/reset",
            json={"expected_revision": current.json()["revision"] + 1_000_000},
            headers=admin_headers,
        )
        assert response.status_code == 409, response.text


class TestNonAdmin:
    # Each body would be harmless if the gate ever let it through: revisions
    # that can never match, disabled records, and a per-run name.
    @pytest.mark.failure_mode
    @pytest.mark.parametrize(
        ("method", "path", "body"),
        [
            ("GET", "/admin/skills", None),
            (
                "POST",
                "/admin/skills",
                {
                    "name": "itest-denied-{unique_id}",
                    "description": "d",
                    "instructions": "i",
                    "enabled": False,
                },
            ),
            ("GET", "/admin/context-blocks", None),
            (
                "POST",
                "/admin/context-blocks",
                {"title": "t", "body": "b", "enabled": False},
            ),
            ("GET", "/admin/system-prompt", None),
            (
                "PUT",
                "/admin/system-prompt",
                {"expected_revision": 1_000_000_000, "template": "t"},
            ),
            (
                "POST",
                "/admin/system-prompt/reset",
                {"expected_revision": 1_000_000_000},
            ),
        ],
    )
    async def test_every_admin_route_is_forbidden(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        unique_id: str,
        method: str,
        path: str,
        body: dict | None,
    ) -> None:
        if body and "name" in body:
            body = {**body, "name": body["name"].format(unique_id=unique_id)}
        response = await authenticated_client.request(
            method,
            f"{entmoot_url}{path}",
            json=body,
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 403, response.text

    async def test_the_agent_listing_never_carries_the_override_text(
        self,
        authenticated_client: httpx.AsyncClient,
        admin_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        admin_headers: dict[str, str],
        marked_override: str,
    ) -> None:
        """The override is admin content: a workspace user sees that one is in
        force, never its text."""
        admin_view = await admin_client.get(
            f"{entmoot_url}/admin/system-prompt", headers=admin_headers
        )
        assert marked_override in admin_view.json()["template"]
        headers = {"X-Fangorn-Workspace": workspace_id}
        for path in ("/agents", "/agents/chat"):
            response = await authenticated_client.get(
                f"{entmoot_url}{path}", headers=headers
            )
            assert response.status_code == 200, response.text
            assert marked_override not in response.text
            body = response.json()
            (chat,) = [a for a in body.get("items", [body]) if a["id"] == "chat"]
            assert chat["base_prompt_state"] == "overridden"

    async def test_the_chat_agent_is_still_served(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """The common path: a non-admin gets the chat agent with a base prompt."""
        response = await authenticated_client.get(
            f"{entmoot_url}/agents/chat",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200, response.text
        assert response.json()["system_prompt"].strip()
