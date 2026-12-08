"""Integration test: a conversation stays usable after it spawns (#834).

Spawn, then keep talking. Unit tests pin the transcript shape; the shape itself
comes from what the runtime persists, which only a live multi-turn run covers.

Run with:
    make dev && make port-forward
    uv run pytest \
        packages/tests/integration/components/entmoot/test_spawn_history_continuation.py -v
"""

import json
import os

import httpx
import pytest

from fangorn.entmoot.domain.models.execution import STORABLE_ID_MAX_LENGTH

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
]

SKIP_LLM = os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes")

SPAWN_PROMPT = (
    "Call your spawn tool exactly once with a single task: role 'adder', goal "
    "'Add 1 and 4 and reply with just the sentence: the sum is 5. Answer "
    "directly in text; do not run any code.' After spawn returns, state the "
    "result in one short sentence. Do not skip the spawn call."
)

# Trivial on purpose: a follow-up needing no tools isolates history replay.
FOLLOW_UPS = [
    "In one short sentence, what did the subagent report?",
    "Thanks. Reply with just the word: acknowledged.",
]


def _sse_events(lines: list[str]) -> list[dict]:
    """Parse SSE ``data:`` lines into event dicts."""
    events = []
    for line in lines:
        if line.startswith("data:"):
            try:
                events.append(json.loads(line[5:].strip()))
            except json.JSONDecodeError:
                continue
    return events


async def _run_turn(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    session_id: str,
    prompt: str,
    parent_message_id: str | None = None,
) -> tuple[str, list[dict]]:
    """Submit one chat turn on ``session_id`` and drain its SSE stream.

    ``parent_message_id`` is the PREVIOUS turn's execution id. The server
    rebuilds history by walking parent links up from the current turn, so
    without it the conversation path holds only this turn: nothing is replayed
    and the defect under test cannot appear.
    """
    params: dict = {
        "type": "agent",
        "agent_id": "chat",
        "messages": [{"role": "user", "content": prompt}],
        "session_id": session_id,
    }
    if parent_message_id is not None:
        params["parent_message_id"] = parent_message_id

    submit = await client.post(
        f"{entmoot_url}/executions",
        json={"params": params},
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert submit.status_code == 202, (
        f"Submission failed: {submit.status_code} {submit.text}"
    )
    execution_id = submit.json()["execution_id"]

    lines: list[str] = []
    async with client.stream(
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

    return execution_id, _sse_events(lines)


def _assert_turn_completed(events: list[dict], label: str) -> None:
    """Require a clean terminal, carrying the error text so a failure says
    whether this is #834 returning or an unrelated model error."""
    types = [e.get("type") for e in events]
    assert "response_end" in types, f"{label}: no terminal event. Types: {types}"

    errors = [e for e in events if e.get("type") == "error"]
    end = next(e for e in events if e["type"] == "response_end")

    detail = ""
    if errors:
        detail = " | ".join(
            f"{e.get('error_type')}: {e.get('message')}" for e in errors
        )
    elif end.get("status") != "completed":
        detail = json.dumps(end.get("metadata", {}))

    assert end.get("status") == "completed" and not errors, (
        f"{label} did not complete cleanly: status={end.get('status')!r} {detail}"
    )

    # Name the failure mode, so a same-family defect isn't just "error". These
    # cover a transcript that is still invalid where it can no longer be
    # repaired (the formatted provider request); the shape the conversion itself
    # produces is pinned by strict validation in the unit tests.
    blob = json.dumps(events)
    assert "orphan_tool_result" not in blob, (
        f"{label}: an orphan toolResult reached the provider (#834 regression)"
    )
    assert "missing_tool_result" not in blob, (
        f"{label}: a toolUse was sent with no adjacent result (#834 regression)"
    )
    assert "BedrockTranscriptError" not in blob, (
        f"{label}: invalid Bedrock transcript built from replayed history"
    )


class TestSpawnHistoryContinuation:
    """A spawning turn must not poison the turns that follow it."""

    @pytest.mark.llm
    @pytest.mark.slow
    @pytest.mark.timeout(900)
    @pytest.mark.skipif(SKIP_LLM, reason="LLM tests disabled")
    async def test_conversation_continues_after_spawn(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """Spawn, then keep talking — twice, since the defect killed every
        later turn and one passing continuation could still hide that."""
        # Must fit sessions.chat_id (STORABLE_ID_MAX_LENGTH).
        session_id = f"shc-{unique_id}"[:STORABLE_ID_MAX_LENGTH]

        spawn_id, spawn_events = await _run_turn(
            authenticated_client,
            entmoot_url,
            workspace_id,
            session_id,
            SPAWN_PROMPT,
        )
        _assert_turn_completed(spawn_events, "spawning turn")

        # Without a worker sub-stream the run proves nothing.
        assert any(e.get("source_id") for e in spawn_events), (
            "No worker sub-stream — the agent did not spawn"
        )

        # Chain each turn to the last, so the spawn turn's parts are actually in
        # the history the follow-ups replay.
        parent_id = spawn_id
        for i, prompt in enumerate(FOLLOW_UPS, start=1):
            parent_id, events = await _run_turn(
                authenticated_client,
                entmoot_url,
                workspace_id,
                session_id,
                prompt,
                parent_message_id=parent_id,
            )
            _assert_turn_completed(events, f"follow-up turn {i}")
