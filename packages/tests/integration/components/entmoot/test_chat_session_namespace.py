"""Integration test: chat sandbox variables persist across turns (#701).

Proves the durable, Valkey-backed cross-turn namespace end to end, through the
real HTTP API against the live cluster (real entmoot worker + real Valkey — no
fakes). A variable declared in turn 1's ``execute_python`` sandbox must still be
bound in turn 2 of the same session.

Airtight isolation from conversation history (the thing that could give a false
pass) rests on two things:
  1. The token is RANDOMLY generated inside the turn-1 sandbox, so the exact
     value is not derivable from anything in the transcript — even the
     generating expression (which IS in history) re-runs to a *different*
     number. Only the persisted variable holds this specific value.
  2. Turn 2's transcript — which the client controls and must resend, since the
     server is message-stateless — replaces turn-1's assistant reply with a
     bland "DONE", so the number appears nowhere in turn-2's input.
The agent relays the value in its PROSE reply (that is the channel the test
reads — sandbox ``print`` output lands in a nested tool result, not the content
stream). If persistence were broken, ``session_token`` would be undefined in
turn 2 and the agent would report MISSING — a clean negative, not a history echo.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/entmoot/test_chat_session_namespace.py -v
"""

import os
import re

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.requires_entmoot,
]

# Directive prompts. The agent must RELAY the value in its prose reply (tagged),
# because the test reads the content stream — a bare sandbox print() goes to a
# nested tool result the assertion doesn't see. Turn 2 recalls the SAME variable
# (not a new one). Tight wording keeps an LLM turn on-rails.
_TURN1_USER = (
    "Run this one cell with execute_python:\n"
    "```python\n"
    "import numpy as np\n"
    "session_token = int(np.random.default_rng().integers(100000, 1000000))\n"
    "print(session_token)\n"
    "```\n"
    "Then, in your reply, tell me the value on its own line formatted EXACTLY as "
    "`TOKEN=<the number>` (e.g. `TOKEN=123456`)."
)
_TURN2_USER = (
    "Earlier you stored a variable named `session_token`. Using execute_python, "
    "read it back (do NOT generate a new one) and tell me its value in your "
    "reply on its own line, formatted EXACTLY as `RECALL=<the number>`. If "
    "`session_token` is not defined in your notebook, reply with `RECALL=MISSING`."
)


def _strip_ws(s: str) -> str:
    """Remove whitespace so a token an LLM split across a line break
    (``TOKEN\\n=948\\n703``) still matches. The stream carries no other digits
    to worry about, so collapsing whitespace is safe for the 6-digit search."""
    return re.sub(r"\s+", "", s)


def _collect_sse_events(lines: list[str]) -> list[dict]:
    """Parse ``data:`` SSE lines into event dicts (drops keep-alives/garbage)."""
    import json

    events = []
    for line in lines:
        if line.startswith("data:"):
            try:
                events.append(json.loads(line[5:].strip()))
            except json.JSONDecodeError:
                continue
    return events


def _all_text(events: list[dict]) -> str:
    """Concatenate every scrap of text across an event stream we can assert on.

    The load-bearing source is the ``execute_python`` **tool_return** — its
    ``result`` is the cell's stdout, so a ``print(session_token)`` lands there
    DETERMINISTICALLY whether or not the model then echoes the value in prose.
    Reading it here is the fix for the prior flakiness: the test used to depend
    on the LLM choosing to relay the value in its prose reply, so an otherwise-
    correct turn that ran the cell but didn't restate the number produced an
    empty match and failed spuriously.

    We also fold in the prose reply (streamed ``content`` events + terminal
    ``response_end`` metadata — final_content / output_text / content) and the
    nested-SDK ``call_log`` as additional sources. The token is random and never
    in turn-2's input, so a match from ANY of these still proves the persisted
    variable was read back, not echoed from the transcript.
    """
    parts: list[str] = []
    for event in events:
        etype = event.get("type", "")
        if etype in ("content", "response", "delta"):
            parts.append(str(event.get("content") or event.get("text") or ""))
        elif etype == "tool_return":
            # execute_python stdout (the cell's print output) — deterministic,
            # independent of whether the model relays the value in prose.
            result = event.get("result")
            if result is not None:
                parts.append(str(result))
        elif etype == "response_end":
            meta = event.get("metadata") or {}
            for key in ("final_content", "output_text", "content"):
                if meta.get(key):
                    parts.append(str(meta[key]))
            # Nested sandbox tool calls (execute_python stdout / results).
            if meta.get("call_log"):
                parts.append(str(meta["call_log"]))
    return "\n".join(parts)


async def _run_turn(
    client: httpx.AsyncClient,
    entmoot_url: str,
    headers: dict,
    messages: list[dict],
    session_id: str,
    parent_message_id: str | None = None,
) -> tuple[str, list[dict]]:
    """Submit one chat turn and stream it to completion; return (exec_id, events)."""
    params: dict = {
        "type": "agent",
        "agent_id": "chat",  # builtin code-native agent (has execute_python)
        "messages": messages,
        "session_id": session_id,
    }
    if parent_message_id is not None:
        params["parent_message_id"] = parent_message_id

    submit = await client.post(
        f"{entmoot_url}/executions",
        json={"execution_type": "agent", "params": params},
        headers=headers,
    )
    assert submit.status_code == 202, (
        f"submit failed: {submit.status_code} {submit.text}"
    )
    execution_id = submit.json()["execution_id"]

    lines: list[str] = []
    async with client.stream(
        "GET",
        f"{entmoot_url}/executions/{execution_id}/events",
        headers=headers,
        timeout=180.0,
    ) as sse:
        assert sse.status_code == 200, f"events stream failed: {sse.status_code}"
        async for line in sse.aiter_lines():
            lines.append(line)

    events = _collect_sse_events(lines)
    types = [e.get("type", "") for e in events]
    assert "response_end" in types, f"turn did not complete; event types: {types}"
    return execution_id, events


@pytest.mark.llm
@pytest.mark.timeout(420)
@pytest.mark.skipif(
    os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
    reason="LLM tests disabled",
)
async def test_sandbox_variable_persists_across_turns(
    authenticated_client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    unique_id: str,
) -> None:
    """A variable set in turn 1's sandbox is still bound in turn 2 (real Valkey).

    End-to-end through the API: submit turn 1, capture the sandbox-generated
    token from its output, then submit turn 2 in the SAME session with a
    transcript that does NOT contain the token, and assert the agent recalls the
    exact value — which is only possible if the Python namespace was persisted
    to Valkey and rehydrated by whichever worker served turn 2.
    """
    headers = {"X-Fangorn-Workspace": workspace_id}
    # Unique per run so a stale Valkey key from a prior run can't yield a false
    # pass (and so concurrent runs don't collide on the same session). MUST fit
    # chat_id (STORABLE_ID_MAX_LENGTH): "ns-" + 12-hex unique_id = 15 chars.
    # An over-long id once made every message-store write silently fail, which
    # starved the turn and produced the empty-response failures this test hit.
    session_id = f"ns-{unique_id}"

    # --- Turn 1: generate + store the token in the sandbox ---
    exec1_id, events1 = await _run_turn(
        authenticated_client,
        entmoot_url,
        headers,
        messages=[{"role": "user", "content": _TURN1_USER}],
        session_id=session_id,
    )
    # The token is captured deterministically from the execute_python
    # tool_return (the cell's `print` stdout), so this no longer depends on the
    # model echoing TOKEN=… in prose (the old flaky path). Either the tagged
    # prose or the bare 6-digit stdout yields the value now in `session_token`.
    turn1_text = _all_text(events1)
    # Match against a whitespace-stripped copy: an LLM sometimes splits the
    # tagged token across line breaks (``TOKEN\n=948\n703``), which defeats both
    # the tagged and bare-digit regexes on the raw text.
    turn1_flat = _strip_ws(turn1_text)
    match = re.search(r"TOKEN=(\d{6})", turn1_flat) or re.search(r"(\d{6})", turn1_flat)
    assert match, (
        "turn 1 did not surface the generated 6-digit token even in the "
        "execute_python stdout — the agent did not run the requested cell. "
        f"Text was:\n{turn1_text[:1500]}"
    )
    token = match.group(1)

    # --- Turn 2: SAME session; transcript deliberately omits the token ---
    # The assistant reply is a bland "DONE" (not the real number), so the value
    # exists nowhere in turn 2's input — only in the persisted namespace.
    exec2_messages = [
        {"role": "user", "content": _TURN1_USER},
        {"role": "assistant", "content": "DONE"},
        {"role": "user", "content": _TURN2_USER},
    ]
    # Anchor turn 2 on turn 1's RESPONSE message. Its id IS the execution_id
    # verbatim (ResponseStartEvent.response_id = execution_id, persisted as
    # message_id) — there is NO "agent-" prefix. The bogus prefix used to be
    # tolerated by the old silent fallback, but #704 now RAISES on an
    # unresolvable branch anchor, so a wrong id makes turn 2 error out with an
    # empty stream (the failure this had been hitting).
    _, events2 = await _run_turn(
        authenticated_client,
        entmoot_url,
        headers,
        messages=exec2_messages,
        session_id=session_id,
        parent_message_id=exec1_id,
    )

    turn2_text = _all_text(events2)
    assert "RECALL=MISSING" not in _strip_ws(turn2_text), (
        "turn 2 reported the variable was undefined — cross-turn namespace "
        f"persistence did NOT carry it over. Text was:\n{turn2_text[:1500]}"
    )
    # The token is a random value that never appeared in turn 2's input, so ANY
    # appearance (tagged prose or bare sandbox stdout) proves the persisted
    # variable was read back. Match on the whitespace-stripped copy so a
    # line-split recall still counts.
    assert token in _strip_ws(turn2_text), (
        f"turn 2 did not recall the persisted token {token!r} (which never "
        f"appeared in turn 2's transcript). Text was:\n{turn2_text[:1500]}"
    )


@pytest.mark.llm
@pytest.mark.timeout(420)
@pytest.mark.skipif(
    os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
    reason="LLM tests disabled",
)
async def test_distinct_sessions_do_not_share_namespace(
    authenticated_client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    unique_id: str,
) -> None:
    """A variable in session A must NOT be visible in session B (isolation).

    Guards the session part of the ``(workspace_id, user_id, session_id)`` key:
    a second session, same workspace and user, must start with a clean namespace.
    """
    headers = {"X-Fangorn-Workspace": workspace_id}
    # Fit chat_id (STORABLE_ID_MAX_LENGTH): "nsA-"/"nsB-" + 12-hex = 16 chars.
    session_a = f"nsA-{unique_id}"
    session_b = f"nsB-{unique_id}"

    # Session A stores a token.
    _, events_a = await _run_turn(
        authenticated_client,
        entmoot_url,
        headers,
        messages=[{"role": "user", "content": _TURN1_USER}],
        session_id=session_a,
    )
    text_a = _all_text(events_a)
    flat_a = _strip_ws(text_a)
    match_a = re.search(r"TOKEN=(\d{6})", flat_a) or re.search(r"(\d{6})", flat_a)
    assert match_a, f"session A setup failed. Text was:\n{text_a[:1500]}"
    token_a = match_a.group(1)

    # Session B (different session_id) asks for the same variable — must be
    # missing. Isolation holds iff A's specific token does NOT appear in B.
    _, events_b = await _run_turn(
        authenticated_client,
        entmoot_url,
        headers,
        messages=[{"role": "user", "content": _TURN2_USER}],
        session_id=session_b,
    )
    text_b = _all_text(events_b)
    assert token_a not in _strip_ws(text_b), (
        f"session B saw session A's token {token_a!r} — namespace isolation "
        f"broken. Text was:\n{text_b[:1500]}"
    )
