"""Integration test: artifact lineage spans the whole chat SESSION, not one turn.

Proves the session-scoped lineage path end to end, through the real HTTP API
against the live cluster (real entmoot worker + real Valkey + real Xylem lineage
tables — no fakes). A dataset fetched in turn 1 must appear as a source of an
artifact SAVED in turn 2 of the same session.

Why this is airtight (and why per-turn scope would FAIL it):
  * Turn 1 fetches a dataset and does NOT author an artifact.
  * Turn 2 authors the report in a SEPARATE execution (a fresh execution_id) and
    is told NOT to re-fetch — so the only tool call that consumed the dataset
    lives under turn 1's execution_id.
  * Lineage is recorded keyed by execution_id. Under the old per-turn code the
    turn-2 save would query only turn 2's execution — which fetched nothing —
    and record EMPTY parents. Session scope unions the session's execution_ids,
    so turn 1's dataset is credited (directly, or through a turn-2 query over
    it). The assertion (turn-1 dataset id is an ancestor of the artifact)
    therefore passes only when session scope works, and is a clean negative
    otherwise.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/entmoot/test_artifact_session_lineage.py -v
"""

import asyncio
import os

import httpx
import pytest
from chat_turn_events import call_log, persisted_ids, turn_text
from execution_stream import stream_execution_events

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.requires_entmoot,
]

# Turn 1: fetch a dataset, author NOTHING. The dataset id is read from the
# turn's call log (the object the gateway persisted), not from the agent's text.
_TURN1_USER = (
    "Using execute_python, fetch the M4.5+ earthquakes from the last 24 hours "
    "from USGS into this workspace. Do NOT build a report or artifact."
)
# Turn 2: same session, save a report WITHOUT re-fetching. The artifact id is
# read from the turn's SaveArtifact call.
_TURN2_USER = (
    "Using the earthquake dataset you already fetched a moment ago (do NOT "
    "fetch it again), author a short self-contained HTML report summarizing it "
    "and save it with artifacts.write."
)
_SAVE_ARTIFACT_TOOL = "roots-platform-artifacts_SaveArtifact"


async def _run_turn(
    client: httpx.AsyncClient,
    entmoot_url: str,
    headers: dict,
    messages: list[dict],
    session_id: str,
    parent_message_id: str | None = None,
) -> tuple[str, list[dict]]:
    """Submit one chat turn, stream to completion; return (execution_id, events)."""
    params: dict = {
        "type": "agent",
        "agent_id": "chat",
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

    # Re-attaches with ?after= if the serving pod is evicted mid-turn (a node
    # consolidation cut this stream on 2026-10-31).
    events = await stream_execution_events(client, entmoot_url, execution_id, headers)
    assert "response_end" in [e.get("type", "") for e in events], (
        f"turn did not complete; types: {[e.get('type') for e in events]}"
    )
    return execution_id, events


@pytest.mark.llm
@pytest.mark.timeout(600)
@pytest.mark.skipif(
    os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
    reason="LLM tests disabled",
)
async def test_artifact_lineage_spans_the_session(
    authenticated_client: httpx.AsyncClient,
    entmoot_url: str,
    xylem_url: str,
    workspace_id: str,
    unique_id: str,
) -> None:
    """A dataset fetched in turn 1 is a recorded source of an artifact saved in
    turn 2 of the same session — only possible with session-scoped lineage."""
    headers = {"X-Fangorn-Workspace": workspace_id}
    # Fit chat_id (STORABLE_ID_MAX_LENGTH): "al-" + 12-hex = 15 chars.
    session_id = f"al-{unique_id}"

    # Every object created here lands in the shared workspace; collect ids as
    # they are minted and reap them in `finally`, mirroring the sibling
    # TestArtifactLineageRecording (test_lineage.py). The `try` opens before
    # turn 1 so a failure at ANY step — a turn that raises, or one that
    # persists nothing usable — still deletes whatever was created.
    created: list[str] = []
    graph: dict = {}
    try:
        # --- Turn 1: fetch the dataset (no artifact) ---
        exec1_id, events1 = await _run_turn(
            authenticated_client,
            entmoot_url,
            headers,
            messages=[{"role": "user", "content": _TURN1_USER}],
            session_id=session_id,
        )
        # The fetch is turn 1's first persisted object; any query over it
        # comes after.
        turn1_ids = persisted_ids(call_log(events1))
        created += turn1_ids
        assert turn1_ids, (
            "turn 1 persisted no dataset (agent didn't fetch as asked). Text "
            f"was:\n{turn_text(events1)[:1500]}"
        )
        dataset_id = turn1_ids[0]

        # --- Turn 2: same session, save a report WITHOUT re-fetching ---
        # The transcript replaces turn 1's reply with a bland "DONE" so nothing
        # in turn 2's input names the dataset — it lives only under turn 1's
        # execution.
        exec2_messages = [
            {"role": "user", "content": _TURN1_USER},
            {"role": "assistant", "content": "DONE"},
            {"role": "user", "content": _TURN2_USER},
        ]
        _, events2 = await _run_turn(
            authenticated_client,
            entmoot_url,
            headers,
            messages=exec2_messages,
            session_id=session_id,
            parent_message_id=exec1_id,
        )
        turn2_log = call_log(events2)
        created += persisted_ids(turn2_log)
        saved = persisted_ids(turn2_log, _SAVE_ARTIFACT_TOOL)
        assert saved, (
            "turn 2 saved no artifact (agent didn't call artifacts.write). Text "
            f"was:\n{turn_text(events2)[:1500]}"
        )
        artifact_id = saved[-1]
        assert artifact_id != dataset_id, "artifact and dataset ids must differ"

        # --- Assert: turn-1's dataset is an ANCESTOR of the turn-2 artifact ---
        # Lineage is best-effort/async on the save, so poll briefly for the edge.
        # Walk more than one hop: an artifact is credited to the results its
        # analysis ended on, so when turn 2 aggregates before writing, the turn-1
        # fetch is reachable THROUGH that query rather than directly. Either shape
        # proves session scope; only depth would differ.
        dataset_is_ancestor = False
        for _ in range(10):
            resp = await authenticated_client.get(
                f"{xylem_url}/lineage/{artifact_id}",
                params={"direction": "ancestors", "depth": 5},
                headers=headers,
            )
            assert resp.status_code == 200, f"lineage query failed: {resp.status_code}"
            graph = resp.json()
            ancestor_ids = {
                n["id"]
                for n in graph.get("nodes", [])
                if n.get("type") == "dataset" and n["id"] != graph.get("root_id")
            }
            if dataset_id in ancestor_ids:
                dataset_is_ancestor = True
                break
            await asyncio.sleep(1.0)

        assert dataset_is_ancestor, (
            f"artifact {artifact_id!r} lineage did not credit the turn-1 dataset "
            f"{dataset_id!r} as a source — session-scoped lineage FAILED (per-turn "
            f"scope would miss it). Lineage graph nodes: "
            f"{[(n.get('id'), n.get('type')) for n in graph.get('nodes', [])]}"
        )

        # --- Assert: one save is ONE node ---
        # The parents hang off the invocation that saved the artifact. A node
        # keyed by the artifact id is the phantom second save that drew the graph
        # twice.
        node_ids = {n["id"] for n in graph.get("nodes", [])}
        assert f"inv-{artifact_id}" not in node_ids, (
            f"artifact {artifact_id!r} has a second invocation node keyed by its "
            f"own id — the save is drawn twice (parented + childless duplicate). "
            f"Nodes: {sorted(node_ids)}"
        )
    finally:
        # Reap the captured ids plus any intermediate query results the run left
        # in the graph (turn 2 may aggregate before writing — a third object).
        reap = set(created) | {
            n["id"] for n in graph.get("nodes", []) if n.get("type") == "dataset"
        }
        for reap_id in reap:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{reap_id}", headers=headers
            )
