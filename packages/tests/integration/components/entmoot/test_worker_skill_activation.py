"""Integration tests for skill activation inside a spawned chat worker (#566).

Spawned chat workers used to be built with ``execute_python`` and nothing else:
no ``skills`` tool and no ``<available_skills>`` prompt section. A worker handed
specialized work therefore called the SDK from memory — which the lead's own
prompt calls the top cause of failed, thrashing analyses. Workers now get the
skills plugin scoped to the SDK namespaces THAT worker was granted.

This asserts the capability end to end against a live cluster, and the
persistence contract the UI depends on: a worker's activation must round-trip
with both its ``{source, source_id}`` identity AND its ``skill_name`` argument,
because the UI reads that argument to render "Loaded <name> skill" inside the
worker's own section. Lose the argument and a reloaded transcript degrades to an
unnamed statement; lose the identity and it renders against the lead instead.

Run with:
    make dev && make port-forward
    uv run pytest \
        packages/tests/integration/components/entmoot/test_worker_skill_activation.py -v
"""

import asyncio
import json
import os
from collections.abc import AsyncGenerator

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
]

SKIP_LLM = os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes")

# The playbook's own first heading — proves the stored body arrived, not just
# that the call was accepted.
PLAYBOOK_MARKER = "# Integration probe playbook"

# Appended to the instructions by ``skills_util._with_sdk_references``. Proves
# the live signature catalogue rode along with the playbook, which is the whole
# reason a skill-scoped namespace is kept out of the always-on prompt.
SDK_REFERENCE_MARKER = "## SDK reference"


def _spawn_prompt(skill_name: str) -> str:
    """Prescriptive on purpose: the point under test is that the worker CAN
    activate a skill, not that the model chooses to. The worker must also be
    granted the skill's SDK scope, since a worker is only offered skills its
    scopes cover."""
    return (
        "Call your spawn tool exactly once with a single task: role 'geo', "
        f"sdk_scopes ['spatial'], and goal 'Call your skills tool with "
        f'skill_name "{skill_name}". Then reply in one sentence naming the '
        "first markdown heading of the playbook you received. Do not run any "
        "code.' After spawn returns, summarize the worker's reply in one "
        "sentence. Do not skip the spawn call and do not answer the goal yourself."
    )


@pytest.fixture
async def custom_skill(
    admin_client: httpx.AsyncClient,
    entmoot_url: str,
    admin_workspace_id: str,
    unique_id: str,
) -> AsyncGenerator[str, None]:
    """A custom skill an admin adds at runtime, deleted afterwards.

    The test's own skill, not a shared built-in an admin may have edited, and
    it proves an admin-added skill reaches a worker with no deploy.
    """
    name = f"itest-probe-{unique_id}"
    headers = {"X-Fangorn-Workspace": admin_workspace_id}
    created = await admin_client.post(
        f"{entmoot_url}/admin/skills",
        json={
            "name": name,
            "description": (
                f"Integration test probe. Activate only when told to load {name}."
            ),
            "instructions": f"{PLAYBOOK_MARKER}\n\nReply that the probe loaded.",
            "sdk_scopes": ["spatial"],
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    try:
        yield name
    finally:
        await admin_client.delete(f"{entmoot_url}/admin/skills/{name}", headers=headers)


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
    """True when the plugin refused the activation rather than loading it.

    The plugin reports both failure modes as ordinary prose, not an error
    shape, so a refusal is indistinguishable from a successful load unless the
    text is inspected.
    """
    text = result if isinstance(result, str) else json.dumps(result)
    stripped = text.lstrip().lstrip('"')
    return stripped.startswith("Error:") or "not found. Available skills" in text


class TestWorkerSkillActivation:
    """A spawned worker can activate a skill, and it round-trips for reload."""

    @pytest.mark.llm
    @pytest.mark.slow
    @pytest.mark.timeout(360)
    @pytest.mark.skipif(SKIP_LLM, reason="LLM tests disabled")
    async def test_worker_activates_a_skill_and_it_round_trips(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        unique_id: str,
        custom_skill: str,
    ) -> None:
        """One LLM run, asserted end to end:

        1. A ``skills`` tool call happens INSIDE a worker sub-stream (carries a
           ``source_id``) — impossible before workers got the plugin.
        2. The activation is accepted, not refused: the worker really holds the
           skill its scopes cover.
        3. The call names the skill, so the UI can state which one loaded.
        4. The persisted parts keep both the worker identity and the skill
           name, so a reload renders the same statement in the same section.
        """
        # Must fit sessions.chat_id (STORABLE_ID_MAX_LENGTH): "wsa-" + 12-hex.
        session_id = f"wsa-{unique_id}"

        submit = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "params": {
                    "type": "agent",
                    "agent_id": "chat",
                    "messages": [
                        {"role": "user", "content": _spawn_prompt(custom_skill)}
                    ],
                    "session_id": session_id,
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert submit.status_code == 202, (
            f"Submission failed: {submit.status_code} {submit.text}"
        )
        execution_id = submit.json()["execution_id"]

        lines: list[str] = []
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=280.0,
        ) as response:
            assert response.status_code == 200
            async for line in response.aiter_lines():
                lines.append(line)
                if line.startswith("data:") and '"response_end"' in line:
                    break

        events = _collect_sse_events(lines)
        types = [e.get("type") for e in events]
        assert "response_end" in types, f"Execution did not complete. Types: {types}"
        end = next(e for e in events if e["type"] == "response_end")
        assert end["status"] == "completed", (
            f"Execution ended {end['status']!r}: {end.get('metadata')}"
        )

        # --- 1. A skills activation happened inside a worker ----------------
        worker_skill_calls = [
            e
            for e in events
            if e.get("type") == "tool_call"
            and e.get("tool_name") == "skills"
            and e.get("source_id")
        ]
        assert worker_skill_calls, (
            "No 'skills' tool call carried a source_id — the spawned worker "
            "did not activate a skill. Worker sub-stream tool calls seen: "
            f"{[(e.get('tool_name'), e.get('source_id')) for e in events if e.get('type') == 'tool_call']}"
        )
        call = worker_skill_calls[0]
        source_id = call["source_id"]

        # --- 2. The activation was accepted, not refused -------------------
        returns = [
            e
            for e in events
            if e.get("type") == "tool_return"
            and e.get("tool_id") == call.get("tool_id")
        ]
        assert returns, f"skills call {call.get('tool_id')} never returned"
        result = returns[0].get("result")
        assert not _is_rejection(result), (
            "The worker's skill activation was refused — the worker was not "
            f"offered the skill its scopes cover. Result: {str(result)[:400]}"
        )
        # "Not refused" is too weak on its own: the plugin also answers
        # "Skill 'x' activated (no instructions available)." for a skill it
        # found but could not read, which passes a negative check while
        # delivering no playbook. Assert the real thing came back.
        assert PLAYBOOK_MARKER in str(result), (
            f"The activation returned no playbook content — expected "
            f"{PLAYBOOK_MARKER!r} from the {custom_skill} skill. "
            f"Result: {str(result)[:400]}"
        )
        assert SDK_REFERENCE_MARKER in str(result), (
            "The playbook arrived without its live SDK reference, so the worker "
            "got methodology but no signatures — the signatures are deliberately "
            "kept out of the worker's always-on prompt because they ride here"
        )
        assert returns[0].get("source_id") == source_id, (
            "The skills tool_return lost the worker identity its call carried, "
            "so the UI would render the result outside the worker's section"
        )

        # --- 3. The call names the skill (the UI's label depends on it) -----
        assert call.get("tool_args", {}).get("skill_name") == custom_skill, (
            "The skills call must carry skill_name for the UI to state which "
            f"skill loaded; got args={call.get('tool_args')}"
        )

        # --- 4. Persistence round-trip -------------------------------------
        # The durable write is a pre-emit barrier for response_end; allow a
        # short grace window for read-your-writes through the gateway.
        response_msg: dict | None = None
        for _ in range(10):
            chat = await authenticated_client.get(
                f"{entmoot_url}/chat/{session_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert chat.status_code == 200, chat.text
            responses = [m for m in chat.json()["messages"] if m["kind"] == "response"]
            if responses:
                response_msg = responses[0]
                break
            await asyncio.sleep(0.5)
        assert response_msg is not None, (
            "Completed chat has no persisted response message"
        )

        skill_parts = [
            p
            for p in response_msg["parts"]
            if p["part_kind"] == "tool-call" and p.get("tool_name") == "skills"
        ]
        assert skill_parts, (
            "The worker's skill activation was not persisted as a tool-call "
            "part, so a reloaded transcript would not show it at all"
        )
        # Select THIS worker's part by identity. The lead may activate skills
        # of its own, and its part sorts first, which would make an index-based
        # pick fail with a misleading "lost the worker identity".
        worker_parts = [
            p
            for p in skill_parts
            if (p.get("metadata") or {}).get("source_id") == source_id
        ]
        assert worker_parts, (
            f"No persisted skills part carries the worker's source_id "
            f"{source_id!r} — a reload would render the activation against the "
            f"lead, not the worker. Persisted skills parts: "
            f"{[(p.get('metadata') or {}).get('source_id') for p in skill_parts]}"
        )
        persisted = worker_parts[0]
        metadata = persisted.get("metadata") or {}
        assert metadata.get("source"), (
            f"Persisted skills part lost 'source' from {{source, source_id}}: {metadata}"
        )
        assert (persisted.get("tool_args") or {}).get("skill_name") == custom_skill, (
            "Persisted skills part lost skill_name, so a reloaded transcript "
            f"would show an unnamed skill statement; got {persisted.get('tool_args')}"
        )
