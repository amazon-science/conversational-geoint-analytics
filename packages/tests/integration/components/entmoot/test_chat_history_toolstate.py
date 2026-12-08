"""Integration test: prior-turn work is usable on the next turn (#704 + #701).

Proves cross-turn continuity end to end, through the real HTTP API against the
live cluster (real entmoot worker + real Valkey/Postgres — no fakes). This is the
Dark Vessel demo pattern: the agent builds something on turn 1, and on turn 2 —
whose text-only client transcript no longer carries the tool state — it must
still know what it built and be able to build on it, instead of rediscovering or
fabricating.

Two layers cooperate and this test needs both:
  * #704 (server-side history): the server rebuilds turn-1's tool-call /
    tool-return parts into the model's context, so the model KNOWS the variable
    exists and what it is named. That knowledge lived only in a tool-return the
    client drops.
  * #701 (sandbox namespace): the Python variable itself is still bound in the
    kernel, so once the model references it by name the value is really there.

The value is RANDOM and generated inside the turn-1 sandbox, and turn-2's
transcript replaces turn-1's assistant reply with a bland placeholder — so the
number appears NOWHERE in turn-2's input. Recalling it correctly is only possible
via the server-replayed history (name) + the live namespace (value). If either
layer were broken the agent would have to admit it cannot find the value
(RECALL=MISSING) — the honest answer — and the test fails on the missing value
rather than passing on a fabricated one.

The session_id is kept within the message store's chat_id width
(``STORABLE_ID_MAX_LENGTH``, 64); a longer id is rejected at submission.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/entmoot/test_chat_history_toolstate.py -v
"""

import os
import re

import httpx
import pytest

from fangorn.entmoot.domain.models.execution import STORABLE_ID_MAX_LENGTH

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.requires_entmoot,
]

# Turn 1: create a randomly-named table variable in the sandbox and relay the
# name in prose (a bare print() lands in a nested tool result the content stream
# doesn't surface, so we ask the agent to echo it). The name is produced by — and
# persisted in — the execute_python tool call; turn 2's transcript is what drops
# it. Naming the variable `vessel_table` here means the ONLY record of that name
# for turn 2 is the replayed history (#704), not turn-2's prompt.
_TURN1_USER = (
    "Run this one cell with execute_python:\n"
    "```python\n"
    "import numpy as np\n"
    'vessel_table = f"ais_points_{np.random.default_rng().integers(100000, 1000000)}"\n'  # noqa: E501
    "print(vessel_table)\n"
    "```\n"
    "Then, in your reply, tell me the table name on its own line formatted "
    "EXACTLY as `CREATED_TABLE=<name>` (e.g. `CREATED_TABLE=ais_points_123456`)."
)

# Turn 2: continue the work naturally. We do NOT name the variable or restate the
# value — the agent must recall from the replayed conversation that it made a
# table and what it was called (#704), then read that variable back with
# execute_python (#701) and report it. The explicit MISSING escape means a
# correct system says MISSING when it genuinely lacks the value rather than
# inventing one — so a fabricated pattern-matching value cannot pass.
_TURN2_USER = (
    "Read back the AIS table you created earlier in this conversation and tell "
    "me its exact name, on its own line formatted EXACTLY as `RECALL=<name>`. "
    "Use the variable you already defined for it — do not create a new table or "
    "make up a name. If you genuinely cannot determine the earlier table's name, "
    "reply with `RECALL=MISSING` instead of guessing."
)

# Matched against a WHITESPACE-STRIPPED copy of the prose (see _norm): an LLM
# streams the tagged value with arbitrary line breaks inside it — observed as
# `CREATED_TABLE=ais_points\n_556162` — which defeats any regex that tries to
# guess where the break lands. Collapsing all whitespace first sidesteps that;
# the stream carries no other `ais_points_<6 digits>` token to confuse the match.
_TABLE_RE = re.compile(r"CREATED_TABLE=(ais_points_\d{6})")
_RECALL_RE = re.compile(r"RECALL=(ais_points_\d{6})")


def _norm(s: str) -> str:
    """Strip all whitespace so an LLM that split a token across line breaks
    (mid-token or around the ``=``) still matches."""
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
    """Concatenate the sources that can carry the table name.

    The load-bearing source is the ``execute_python`` **tool_return** — its
    ``result`` is the cell's stdout, so ``print(vessel_table)`` lands there
    DETERMINISTICALLY, independent of whether the model then relays the name in
    prose. Reading it avoids the flakiness of depending on the LLM to restate the
    value: a turn that ran the cell but didn't echo the name would otherwise
    yield an empty match and fail spuriously. Prose (streamed ``content`` +
    terminal ``response_end`` metadata) and the nested-SDK ``call_log`` are
    folded in as additional sources. The name is random and never in turn-2's
    input, so a match from any source still proves prior-turn state was used."""
    parts: list[str] = []
    for event in events:
        etype = event.get("type", "")
        if etype in ("content", "response", "delta"):
            parts.append(str(event.get("content") or event.get("text") or ""))
        elif etype == "tool_return":
            result = event.get("result")
            if result is not None:
                parts.append(str(result))
        elif etype == "response_end":
            meta = event.get("metadata") or {}
            for key in ("final_content", "output_text", "content"):
                if meta.get(key):
                    parts.append(str(meta[key]))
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
async def test_prior_turn_work_is_usable_next_turn(
    authenticated_client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    unique_id: str,
) -> None:
    """Turn 2 recalls and reads back a table turn 1 created, though turn-2's
    transcript omits its name and value (#704 supplies the name, #701 the value).

    Without server-side history the model would not know the table's name (it
    lived only in a dropped tool-return) and, per the grounding rules, must say
    RECALL=MISSING rather than invent one — so a fabricated value fails the test.
    """
    headers = {"X-Fangorn-Workspace": workspace_id}
    # Session id MUST fit chat_id (STORABLE_ID_MAX_LENGTH).
    # "hist-" + 12-hex unique_id = 17 chars.
    session_id = f"hist-{unique_id}"
    assert len(session_id) <= STORABLE_ID_MAX_LENGTH, (
        f"session_id too long for chat_id: {session_id}"
    )

    # --- Turn 1: create the table variable; agent relays its name in prose ---
    exec1_id, events1 = await _run_turn(
        authenticated_client,
        entmoot_url,
        headers,
        messages=[{"role": "user", "content": _TURN1_USER}],
        session_id=session_id,
    )
    match = _TABLE_RE.search(_norm(_all_text(events1)))
    assert match, (
        "turn 1 did not surface the generated table name; the agent likely "
        f"didn't run the requested cell. Text was:\n{_all_text(events1)[:1500]}"
    )
    table_name = match.group(1)

    # --- Turn 2: SAME session; text-only transcript that OMITS name and value ---
    # Mirrors what the UI resends after #704: prose only, tool state stripped, and
    # turn-1's assistant reply replaced by a bland placeholder. The name/value
    # exist only in the server-persisted turn-1 tool state + the live namespace.
    exec2_messages = [
        {"role": "user", "content": _TURN1_USER},
        {"role": "assistant", "content": "Done — the table has been created."},
        {"role": "user", "content": _TURN2_USER},
    ]
    _, events2 = await _run_turn(
        authenticated_client,
        entmoot_url,
        headers,
        messages=exec2_messages,
        session_id=session_id,
        # Anchor on turn 1's RESPONSE message so the server walks the branch to it
        # and replays turn-1 history. A response message's id IS the execution_id
        # verbatim (ResponseStartEvent.response_id = execution_id, persisted as
        # message_id) — no "agent-" prefix. A wrong anchor yields an empty path.
        parent_message_id=exec1_id,
    )

    turn2_text = _all_text(events2)
    assert "MISSING" not in _norm(turn2_text).upper(), (
        "turn 2 reported it could not determine the earlier table's name — the "
        "prior turn's tool state was NOT available to the model (#704 broken) or "
        f"the namespace did not persist (#701). Text was:\n{turn2_text[:1500]}"
    )
    recall = _RECALL_RE.search(_norm(turn2_text))
    assert recall and recall.group(1) == table_name, (
        f"turn 2 did not recall the exact table name {table_name!r} (which never "
        f"appeared in turn 2's transcript). A different value means the agent "
        f"fabricated one instead of reading the persisted variable. "
        f"Text was:\n{turn2_text[:1500]}"
    )
