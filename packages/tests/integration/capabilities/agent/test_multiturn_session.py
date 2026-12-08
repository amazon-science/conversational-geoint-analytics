"""Deterministic multi-turn session plumbing for the chat agent.

The judged flow suite (retrieve-vs-fabricate, grounded comparison, deviation
detection) moved to the eval harness — golden / spatial_regression — where a
non-deterministic LLM-judge verdict is scored distributionally against a
baseline, not forced into a per-run pass/fail gate. That is what made those
tests flaky; a boolean merge gate on a single judged run cannot be stable.

What remains worth gating per-MR is the *deterministic* orchestration contract
this exercises without a judge:

  * the chat agent runs multiple turns under one stable ``session_id``,
  * tool calls route through the execution and come back paired with their
    results ({name, input, result}), including the code-native path where the
    real MCP calls happen inside ``execute_python`` and surface on the terminal
    ``response_end`` event's ``call_log``.

Nothing here asserts answer quality or that the agent *recalls* a prior turn —
that is the eval harness's job. The one model-dependent step ("list datasets"
driving a tool call) is the same tool-forcing request the agent-invocation test
relies on: an agent that cannot list a workspace's datasets is a real
regression, not a flake.
"""

from __future__ import annotations

import os
import uuid
from typing import Any

import httpx
import pytest

from ._chat_turns import (
    assert_turn_ok,
    assistant_text,
    run_turn,
    tool_calls,
)

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.capability,
    pytest.mark.llm,
    pytest.mark.timeout(600),
    pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled (SKIP_LLM_TESTS=true)",
    ),
]


def _assert_tools_routed(events: list[dict[str, Any]], label: str) -> None:
    """Tool calls routed and came back paired {name, input, result}.

    Applied to BOTH turns: a "list datasets" request must query a tool, so an
    empty set is a real tool-routing regression — and asserting it on turn 2 is
    what makes this an across-turns check (a session-state regression that
    dropped tools on later turns would otherwise slip past turn-2 liveness).
    """
    calls = tool_calls(events)
    assert calls, (
        f"{label}: drove no tool call — listing workspace datasets must query a "
        "tool, so an empty tool-call set is a real tool-routing regression"
    )
    for call in calls:
        assert set(call) == {"name", "input", "result"}, f"{label}: malformed: {call}"
        assert isinstance(call["name"], str) and call["name"], (
            f"{label}: unnamed: {call}"
        )


async def test_multiturn_session_routes_tools_across_turns(
    authenticated_client: httpx.AsyncClient,
    entmoot_url: str,
    isolated_workspace_id: str,
) -> None:
    """Two self-contained turns in one session; tools route and pair each turn.

    Deterministic orchestration contract only — no answer-quality / recall
    assertions (those live in the eval harness). Runs in an isolated workspace
    (see fixture) so concurrent-CI dataset churn can't flake the liveness check.
    """
    workspace_id = isolated_workspace_id
    session_id = f"cap-mt-{uuid.uuid4().hex[:12]}"
    messages: list[dict[str, str]] = []

    # Turn 1 — a request that must drive a tool call.
    messages.append({
        "role": "user",
        "content": "Use your tools to list the datasets in my workspace, and "
        "tell me how many there are.",
    })
    turn1 = await run_turn(
        authenticated_client, entmoot_url, workspace_id, session_id, messages
    )
    assert_turn_ok(turn1, "turn 1")
    _assert_tools_routed(turn1, "turn 1")

    messages.append({"role": "assistant", "content": assistant_text(turn1)})

    # Turn 2 — self-contained (does not rely on recalling turn 1), same session.
    messages.append({
        "role": "user",
        "content": "List the datasets in my workspace once more and give me the "
        "total count.",
    })
    turn2 = await run_turn(
        authenticated_client, entmoot_url, workspace_id, session_id, messages
    )
    assert_turn_ok(turn2, "turn 2")
    _assert_tools_routed(turn2, "turn 2")  # the across-turns half of the contract
