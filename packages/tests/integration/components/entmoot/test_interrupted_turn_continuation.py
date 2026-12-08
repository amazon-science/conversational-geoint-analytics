"""Integration test: an interrupted turn must not brick the conversation.

Raised while reviewing the #834 fix. A turn can die between a tool call and its
result — the call is persisted, the result never is — and every later turn
replays that half-paired history. Bedrock rejects an unanswered call outright, so
the pair is completed at the provider boundary; dropping the call during replay
instead would erase from the transcript that the model ever made it.

Unit tests pin that conversion and repair. This drives the real interruption on a
live cluster — cancel while a tool is genuinely in flight — and then keeps
talking, because the failure this guards is never the interrupted turn itself.

Run with:
    make dev && make port-forward
    uv run pytest \
        packages/tests/integration/components/entmoot/test_interrupted_turn_continuation.py -v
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

# A tool that stays in flight long enough that the cancel lands first, so the
# result cannot be persisted. 20s sits under the sandbox's 30s execution budget,
# so the interruption is what ends the call, not a timeout.
SLOW_TOOL_PROMPT = (
    "Run exactly this code with your execute_python tool and nothing else:\n"
    "import time\n"
    "time.sleep(20)\n"
    "print('finished')"
)

# Trivial on purpose: a follow-up needing no tools isolates history replay.
FOLLOW_UPS = [
    "Forget that. In one short sentence, what is a map projection?",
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


async def _submit(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    session_id: str,
    prompt: str,
    parent_message_id: str | None = None,
) -> str:
    """Submit one chat turn on ``session_id`` and return its execution id.

    ``parent_message_id`` is the PREVIOUS turn's execution id, and it is what
    makes this a conversation: the server rebuilds history by walking parent
    links up from the current turn, so without it the path holds only this turn
    and nothing is replayed — the test would pass without exercising replay at
    all.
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
    return submit.json()["execution_id"]


async def _drain(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    execution_id: str,
    cancel_on_tool_call: bool = False,
) -> list[dict]:
    """Drain an execution's SSE stream to its terminal event.

    With ``cancel_on_tool_call``, the execution is cancelled as soon as a tool
    call is seen — the stream stays open so the terminal event remains
    authoritative. That is the interruption under test: the call is already
    persisted, the result never will be.
    """
    lines: list[str] = []
    cancelled = False
    async with client.stream(
        "GET",
        f"{entmoot_url}/executions/{execution_id}/events",
        headers={"X-Fangorn-Workspace": workspace_id},
        timeout=280.0,
    ) as response:
        assert response.status_code == 200
        async for line in response.aiter_lines():
            lines.append(line)
            if not line.startswith("data:"):
                continue
            if cancel_on_tool_call and not cancelled and '"tool_call"' in line:
                cancel = await client.post(
                    f"{entmoot_url}/executions/{execution_id}/cancel",
                    headers={"X-Fangorn-Workspace": workspace_id},
                )
                assert cancel.status_code == 200, (
                    f"Cancel failed: {cancel.status_code} {cancel.text}"
                )
                cancelled = True
            if '"response_end"' in line:
                break

    return _sse_events(lines)


def _assert_turn_completed(events: list[dict], label: str) -> None:
    """Require a clean terminal, carrying the error text so a failure says
    whether this is the transcript defect returning or a model error."""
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

    blob = json.dumps(events)
    assert "orphan_tool_result" not in blob, (
        f"{label}: an unattachable toolResult reached the provider"
    )
    assert "missing_tool_result" not in blob, (
        f"{label}: a toolUse was sent with no adjacent result"
    )
    assert "BedrockTranscriptError" not in blob, (
        f"{label}: invalid Bedrock transcript built from replayed history"
    )


class TestInterruptedTurnContinuation:
    """A turn interrupted mid-tool-call must not poison the turns after it."""

    @pytest.mark.llm
    @pytest.mark.failure_mode
    @pytest.mark.slow
    @pytest.mark.timeout(600)
    @pytest.mark.skipif(SKIP_LLM, reason="LLM tests disabled")
    async def test_conversation_continues_after_a_tool_call_is_interrupted(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """Interrupt a tool mid-flight, then keep talking — twice.

        Two follow-ups, not one: the half-paired turn stays in the replayed
        history for the rest of the conversation, so a defect here fails every
        later turn, and one passing continuation could still hide that.
        """
        # Must fit sessions.chat_id (STORABLE_ID_MAX_LENGTH).
        session_id = f"itc-{unique_id}"[:STORABLE_ID_MAX_LENGTH]

        execution_id = await _submit(
            authenticated_client,
            entmoot_url,
            workspace_id,
            session_id,
            SLOW_TOOL_PROMPT,
        )
        interrupted = await _drain(
            authenticated_client,
            entmoot_url,
            workspace_id,
            execution_id,
            cancel_on_tool_call=True,
        )

        # The scenario only exists if a call was in flight when it died, so
        # assert the half-pair rather than trusting the timing: no tool call, or
        # a call that returned anyway, means this run proved nothing.
        tool_calls = [e for e in interrupted if e.get("type") == "tool_call"]
        assert tool_calls, (
            "No tool call was made, so no tool cycle was interrupted — "
            "the agent did not use execute_python"
        )
        returned_ids = {
            e.get("tool_id") for e in interrupted if e.get("type") == "tool_return"
        }
        assert not returned_ids & {e.get("tool_id") for e in tool_calls}, (
            "Every tool call returned before the cancel landed, so no result "
            "was left unpersisted and the transcript is not half-paired"
        )
        end = next(e for e in interrupted if e["type"] == "response_end")
        assert end.get("status") == "cancelled", (
            f"Turn was not interrupted: status={end.get('status')!r}"
        )

        # Chain each turn to the last, so the half-paired turn is actually in
        # the replayed history of both follow-ups.
        parent_id = execution_id
        for i, prompt in enumerate(FOLLOW_UPS, start=1):
            follow_up_id = await _submit(
                authenticated_client,
                entmoot_url,
                workspace_id,
                session_id,
                prompt,
                parent_message_id=parent_id,
            )
            events = await _drain(
                authenticated_client,
                entmoot_url,
                workspace_id,
                follow_up_id,
            )
            _assert_turn_completed(events, f"follow-up turn {i}")
            parent_id = follow_up_id
