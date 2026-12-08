"""Chat-turn helpers shared by the agent integration tests.

Submit one turn to the chat agent, drain its SSE stream, and read the answer,
stop reason and tool calls (including the nested calls the code-native agent
records in ``call_log``) back out of the events.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

_FAILED_STOP_REASONS = {"error", "failed", "timeout", "cancelled"}


async def run_turn(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    session_id: str,
    messages: list[dict[str, str]],
    timeout: float = 180.0,
) -> list[dict[str, Any]]:
    """Submit one turn (accumulated messages + a stable session_id), drain SSE."""
    submit = await client.post(
        f"{entmoot_url}/executions",
        json={
            "execution_type": "agent",
            "params": {
                "type": "agent",
                "agent_id": "chat",
                "messages": messages,
                "session_id": session_id,
            },
        },
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert submit.status_code == 202, (
        f"execution submission failed: {submit.status_code} {submit.text}"
    )
    execution_id = submit.json()["execution_id"]

    events: list[dict[str, Any]] = []
    async with client.stream(
        "GET",
        f"{entmoot_url}/executions/{execution_id}/events",
        headers={"X-Fangorn-Workspace": workspace_id},
        timeout=timeout,
    ) as response:
        assert response.status_code == 200, (
            f"event stream failed: {response.status_code}"
        )
        async for line in response.aiter_lines():
            if line.startswith("data:"):
                try:
                    events.append(json.loads(line[5:].strip()))
                except json.JSONDecodeError:
                    continue
    return events


def assistant_text(events: list[dict[str, Any]]) -> str:
    for event in events:
        if event.get("type") == "response_end":
            meta = event.get("metadata") or {}
            text = meta.get("output_text") or meta.get("content")
            if text:
                return str(text)
    return "".join(
        str(e.get("content") or e.get("text") or "")
        for e in events
        if e.get("type") in ("content", "response", "delta")
    )


def _stop_reason(events: list[dict[str, Any]]) -> str | None:
    for event in events:
        if event.get("type") == "response_end":
            return (event.get("metadata") or {}).get("stop_reason") or event.get(
                "status"
            )
    return None


def tool_calls(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pair tool_call/tool_return by id, and splice in code-native call_log calls.

    The code-native chat agent makes its real MCP calls inside ``execute_python``
    via the SDK, so those never appear as top-level ``tool_call`` events — only
    ``execute_python`` does. The executor records the nested invocations on the
    terminal ``response_end`` event's ``metadata.call_log``; we normalise both to
    a flat {name, input, result} so an assertion is blind to which path ran.
    """
    returns = {
        e.get("tool_id", ""): e.get("result")
        for e in events
        if e.get("type") == "tool_return"
    }
    calls = [
        {
            "name": e.get("tool_name", ""),
            "input": e.get("tool_args", {}),
            "result": returns.get(e.get("tool_id", "")),
        }
        for e in events
        if e.get("type") == "tool_call"
    ]
    for event in events:
        if event.get("type") != "response_end":
            continue
        for record in (event.get("metadata") or {}).get("call_log") or []:
            if isinstance(record, dict):
                calls.append({
                    "name": record.get("tool_name", ""),
                    "input": record.get("arguments", {}),
                    "result": record.get("result"),
                })
    return calls


def assert_turn_ok(events: list[dict[str, Any]], label: str) -> None:
    assert events, f"{label}: no SSE events streamed"
    assert assistant_text(events).strip(), f"{label}: agent produced no answer text"
    stop = _stop_reason(events)
    if stop is not None:
        assert stop not in _FAILED_STOP_REASONS, f"{label}: ended in {stop!r}"
