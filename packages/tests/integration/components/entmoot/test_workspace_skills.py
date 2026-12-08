"""Integration tests for workspace skills.

Against a deployed Entmoot, through the gateway, Warden and the migrated
``entmoot.workspace_skills`` table:

    /skills — list, read, create, edit, delete (workspace-scoped)

What only a cluster can show: the workspace comes from the request context, an
owner's saved skill is offered to a real chat run in that workspace with no
deploy step, and another workspace never sees it.

Every test works in an ``isolated_workspace_id`` the analyst owns (so holds
``manage`` in) and that is deleted on teardown, so no other test's chat is
offered these skills.

Run with:
    make dev && make port-forward
    uv run pytest \
        packages/tests/integration/components/entmoot/test_workspace_skills.py -v
"""

import json
import os
from collections.abc import AsyncGenerator

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.usefixtures("require_entmoot"),
]

SKIP_LLM = os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes")

# The playbook's own first heading — proves the stored body arrived, not just
# that the activation was accepted.
PLAYBOOK_MARKER = "# Workspace probe playbook"


@pytest.fixture
def owner_headers(isolated_workspace_id: str) -> dict[str, str]:
    return {"X-Fangorn-Workspace": isolated_workspace_id}


@pytest.fixture
async def workspace_skill(
    authenticated_client: httpx.AsyncClient,
    entmoot_url: str,
    owner_headers: dict[str, str],
    unique_id: str,
) -> AsyncGenerator[dict, None]:
    """A workspace skill the analyst saves as owner, deleted afterwards."""
    name = f"itest-ws-{unique_id}"
    created = await authenticated_client.post(
        f"{entmoot_url}/skills",
        json={
            "name": name,
            "description": (
                f"Integration test probe. Activate only when told to load {name}."
            ),
            "instructions": f"{PLAYBOOK_MARKER}\n\nReply that the probe loaded.",
        },
        headers=owner_headers,
    )
    assert created.status_code == 201, created.text
    try:
        yield created.json()
    finally:
        await authenticated_client.delete(
            f"{entmoot_url}/skills/{name}", headers=owner_headers
        )


def _collect_sse_events(lines: list[str]) -> list[dict]:
    """Parse SSE ``data:`` lines into event dicts."""
    events = []
    for line in lines:
        if line.startswith("data:"):
            try:
                events.append(json.loads(line[5:].strip()))
            except json.JSONDecodeError:
                continue
    return events


def _is_rejection(result: object) -> bool:
    """True when the plugin refused the activation rather than loading it."""
    text = result if isinstance(result, str) else json.dumps(result)
    stripped = text.lstrip().lstrip('"')
    return stripped.startswith("Error:") or "not found. Available skills" in text


class TestWorkspaceSkillApi:
    async def test_an_owner_saves_edits_and_lists_a_skill(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        owner_headers: dict[str, str],
        workspace_skill: dict,
    ) -> None:
        name = workspace_skill["name"]
        assert workspace_skill["source"] == "workspace"
        assert workspace_skill["created_by"], "the writer was not recorded"

        listing = await authenticated_client.get(
            f"{entmoot_url}/skills", headers=owner_headers
        )
        assert listing.status_code == 200, listing.text
        body = listing.json()
        assert body["can_manage"] is True
        platform = [i for i in body["items"] if i["source"] == "platform"]
        assert platform, "the enabled platform skills are missing from the list"
        assert all(i["instructions"] is None for i in platform), (
            "platform skill instructions leaked into the workspace listing"
        )
        assert name in {i["name"] for i in body["items"] if i["source"] == "workspace"}

        edited = await authenticated_client.patch(
            f"{entmoot_url}/skills/{name}",
            json={
                "expected_revision": workspace_skill["revision"],
                "description": "Edited probe.",
            },
            headers=owner_headers,
        )
        assert edited.status_code == 200, edited.text
        stale = await authenticated_client.patch(
            f"{entmoot_url}/skills/{name}",
            json={"expected_revision": workspace_skill["revision"], "enabled": False},
            headers=owner_headers,
        )
        assert stale.status_code == 409, stale.text
        assert stale.json()["detail"]["current_revision"] == edited.json()["revision"]

    async def test_a_platform_name_is_taken(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        owner_headers: dict[str, str],
    ) -> None:
        listing = await authenticated_client.get(
            f"{entmoot_url}/skills", headers=owner_headers
        )
        platform = next(i for i in listing.json()["items"] if i["source"] == "platform")

        clash = await authenticated_client.post(
            f"{entmoot_url}/skills",
            json={"name": platform["name"], "description": "d", "instructions": "i"},
            headers=owner_headers,
        )

        assert clash.status_code == 409, clash.text
        assert clash.json()["detail"]["code"] == "SKILL_NAME_TAKEN"

    async def test_another_workspace_never_sees_it(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        workspace_skill: dict,
    ) -> None:
        """The analyst's personal workspace is a different workspace the same
        user owns, so only the workspace boundary can hide the skill."""
        headers = {"X-Fangorn-Workspace": workspace_id}

        listing = await authenticated_client.get(
            f"{entmoot_url}/skills", headers=headers
        )
        one = await authenticated_client.get(
            f"{entmoot_url}/skills/{workspace_skill['name']}", headers=headers
        )

        assert listing.status_code == 200, listing.text
        assert workspace_skill["name"] not in {
            i["name"] for i in listing.json()["items"]
        }
        assert one.status_code == 404, one.text


class TestWorkspaceSkillWriteGate:
    """Only an owner writes: Warden derives ``manage`` from the stored role."""

    async def test_a_member_reads_but_cannot_write(
        self,
        authenticated_client: httpx.AsyncClient,
        role_member_client: httpx.AsyncClient,
        role_member_user_id: str,
        entmoot_url: str,
        warden_url: str,
        isolated_workspace_id: str,
        owner_headers: dict[str, str],
        workspace_skill: dict,
    ) -> None:
        added = await authenticated_client.post(
            f"{warden_url}/api/v1/workspaces/{isolated_workspace_id}/members",
            json={"user_id": role_member_user_id, "role": "member"},
            headers=owner_headers,
        )
        assert added.status_code in (201, 409), added.text
        name = workspace_skill["name"]

        listing = await role_member_client.get(
            f"{entmoot_url}/skills", headers=owner_headers
        )
        assert listing.status_code == 200, listing.text
        assert listing.json()["can_manage"] is False
        assert name in {i["name"] for i in listing.json()["items"]}

        writes = [
            role_member_client.post(
                f"{entmoot_url}/skills",
                json={
                    "name": f"{name}-member",
                    "description": "d",
                    "instructions": "i",
                },
                headers=owner_headers,
            ),
            role_member_client.patch(
                f"{entmoot_url}/skills/{name}",
                json={
                    "expected_revision": workspace_skill["revision"],
                    "description": "Member edit.",
                },
                headers=owner_headers,
            ),
            role_member_client.delete(
                f"{entmoot_url}/skills/{name}", headers=owner_headers
            ),
        ]
        for write in writes:
            response = await write
            assert response.status_code == 403, response.text

        unchanged = await authenticated_client.get(
            f"{entmoot_url}/skills/{name}", headers=owner_headers
        )
        assert unchanged.status_code == 200, unchanged.text
        assert unchanged.json()["revision"] == workspace_skill["revision"]

    async def test_an_owner_deletes_a_skill(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        owner_headers: dict[str, str],
        workspace_skill: dict,
    ) -> None:
        name = workspace_skill["name"]
        deleted = await authenticated_client.delete(
            f"{entmoot_url}/skills/{name}", headers=owner_headers
        )
        assert deleted.status_code == 204, deleted.text
        gone = await authenticated_client.get(
            f"{entmoot_url}/skills/{name}", headers=owner_headers
        )
        assert gone.status_code == 404, gone.text


class TestWorkspaceSkillActivation:
    @pytest.mark.llm
    @pytest.mark.slow
    @pytest.mark.timeout(360)
    @pytest.mark.skipif(SKIP_LLM, reason="LLM tests disabled")
    async def test_a_chat_run_activates_the_saved_skill(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        owner_headers: dict[str, str],
        unique_id: str,
        workspace_skill: dict,
    ) -> None:
        """A chat in the workspace is offered the saved skill and loads its
        playbook — stored, merged into the effective set, and delivered.
        """
        name = workspace_skill["name"]
        # sessions.chat_id is VARCHAR(21) — keep the ID nanoid-sized.
        session_id = f"wsk-{unique_id}"
        submit = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "params": {
                    "type": "agent",
                    "agent_id": "chat",
                    "messages": [
                        {
                            "role": "user",
                            "content": (
                                f'Call your skills tool with skill_name "{name}". '
                                "Then reply in one sentence naming the first "
                                "markdown heading of the playbook you received. "
                                "Do not run any code."
                            ),
                        }
                    ],
                    "session_id": session_id,
                },
            },
            headers=owner_headers,
        )
        assert submit.status_code == 202, submit.text
        execution_id = submit.json()["execution_id"]

        lines: list[str] = []
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers=owner_headers,
            timeout=280.0,
        ) as response:
            assert response.status_code == 200
            async for line in response.aiter_lines():
                lines.append(line)
                if line.startswith("data:") and '"response_end"' in line:
                    break

        events = _collect_sse_events(lines)
        end = next((e for e in events if e.get("type") == "response_end"), None)
        assert end is not None, f"Execution did not complete: {events[-3:]}"
        assert end["status"] == "completed", end.get("metadata")

        calls = [
            e
            for e in events
            if e.get("type") == "tool_call"
            and e.get("tool_name") == "skills"
            and (e.get("tool_args") or {}).get("skill_name") == name
        ]
        assert calls, (
            f"The agent never activated {name}. Tool calls seen: "
            f"{[e.get('tool_name') for e in events if e.get('type') == 'tool_call']}"
        )
        returns = [
            e
            for e in events
            if e.get("type") == "tool_return"
            and e.get("tool_id") == calls[0].get("tool_id")
        ]
        assert returns, f"skills call {calls[0].get('tool_id')} never returned"
        result = returns[0].get("result")
        assert not _is_rejection(result), (
            "The activation was refused — the workspace skill is not in the "
            f"effective set. Result: {str(result)[:400]}"
        )
        assert PLAYBOOK_MARKER in str(result), (
            f"The activation returned no playbook content. Result: {str(result)[:400]}"
        )
