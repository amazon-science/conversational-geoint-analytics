"""Integration tests for chat worker source identity (#609).

Spawned chat workers publish their events as source-tagged sub-streams:
every worker event carries an execution-unique ``source_id``
(``<role>#<ordinal>``), the sub-stream is bracketed by
``worker_start``/``worker_end`` events, and ``{source, source_id}`` is
merged into the metadata of every persisted message part so a database
reload reconstructs the same per-worker grouping as the live stream.

Run with:
    make dev && make port-forward
    uv run pytest \
        packages/tests/integration/components/entmoot/test_worker_source_identity.py -v
"""

import asyncio
import json
import os
import re

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
]

SKIP_LLM = os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes")

# Live event types that persistence converts into durable message parts
# (see fangorn.entmoot.application.persistence.EventPersistence._event_to_part).
MESSAGE_PART_TYPES = {
    "content",
    "tool_call",
    "tool_return",
    "reasoning",
    "error",
    "document",
    "citation",
}

SOURCE_ID_PATTERN = re.compile(r"^.+#(\d+)$")

SPAWN_PROMPT = (
    "Before doing anything else, call your spawn tool exactly once with two "
    "tasks that BOTH use the role 'alpha': the first with goal 'Reply with "
    "the single sentence: alpha one reporting done. Answer directly in "
    "text; do not run any code.' and the second with goal 'Reply with the "
    "single sentence: alpha two reporting done. Answer directly in text; "
    "do not run any code.' After spawn returns, summarize both worker "
    "results in one sentence. Do not skip the spawn call and do not answer "
    "the goals yourself."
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


async def _run_spawning_chat(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    session_id: str,
) -> tuple[str, list[dict]]:
    """Submit a spawning chat execution and drain its live SSE stream.

    Returns:
        Tuple of (execution_id, live events in stream order).
    """
    submit = await client.post(
        f"{entmoot_url}/executions",
        json={
            "params": {
                "type": "agent",
                "agent_id": "chat",
                "messages": [{"role": "user", "content": SPAWN_PROMPT}],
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

    events = _collect_sse_events(lines)
    types = [e.get("type") for e in events]
    assert "response_end" in types, f"Execution did not complete. Types: {types}"
    end = next(e for e in events if e["type"] == "response_end")
    assert end["status"] == "completed", (
        f"Execution ended {end['status']!r}: {end.get('metadata')}"
    )
    return execution_id, events


def _worker_ids(events: list[dict]) -> set[str]:
    return {e["source_id"] for e in events if e.get("source_id")}


def _worker_text(events: list[dict], source_id: str) -> str:
    return "".join(
        e.get("content", "")
        for e in events
        if e.get("source_id") == source_id and e.get("type") == "content"
    )


class TestWorkerSourceIdentity:
    """Live-stream identity, brackets, persistence round-trip, and parity."""

    @pytest.mark.llm
    @pytest.mark.slow
    @pytest.mark.timeout(360)
    @pytest.mark.skipif(SKIP_LLM, reason="LLM tests disabled")
    async def test_worker_events_carry_identity_and_round_trip(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """Two same-role workers stay distinct live and after reload.

        One LLM run, asserted end to end:
        1. Every worker event carries ``source_id`` (role#ordinal) and a
           ``source`` role; duplicate roles get distinct ordinals.
        2. Each worker sub-stream is bracketed by worker_start/worker_end.
        3. Lead output contains no worker content.
        4. Persisted message parts round-trip ``{source, source_id}`` and a
           reload groups content exactly as the live stream did.
        """
        # Must fit sessions.chat_id (STORABLE_ID_MAX_LENGTH): "twi-" + 12-hex.
        session_id = f"twi-{unique_id}"
        _, events = await _run_spawning_chat(
            authenticated_client, entmoot_url, workspace_id, session_id
        )

        # --- 1. Identity: two distinct role#ordinal ids, unique ordinals ---
        worker_ids = _worker_ids(events)
        assert len(worker_ids) == 2, (
            f"Expected exactly 2 spawned workers, got source_ids={worker_ids}"
        )
        ordinals = set()
        for source_id in worker_ids:
            match = SOURCE_ID_PATTERN.match(source_id)
            assert match, f"source_id {source_id!r} is not '<role>#<ordinal>' shaped"
            ordinals.add(int(match.group(1)))
        assert ordinals == {1, 2}, (
            f"Worker ordinals must be execution-unique and 1-based, "
            f"got {ordinals} from {worker_ids}"
        )

        # Every worker event must carry a source (its role, or the parent
        # sandbox step's tool id for nested SDK calls) alongside source_id.
        untagged = [
            e["type"]
            for e in events
            if e.get("source_id") in worker_ids and not e.get("source")
        ]
        assert not untagged, (
            f"Worker events missing 'source' alongside source_id: {untagged}"
        )

        # --- 2. Brackets: start opens and end closes each sub-stream ---
        for source_id in worker_ids:
            sub_stream = [e for e in events if e.get("source_id") == source_id]
            assert sub_stream[0]["type"] == "worker_start", (
                f"{source_id}: sub-stream must open with worker_start, "
                f"got {[e['type'] for e in sub_stream]}"
            )
            assert sub_stream[-1]["type"] == "worker_end", (
                f"{source_id}: sub-stream must close with worker_end, "
                f"got {[e['type'] for e in sub_stream]}"
            )
            assert sub_stream[-1]["status"] == "completed", (
                f"{source_id}: worker ended {sub_stream[-1]['status']!r}"
            )
            # A worker's own response_end is swallowed — only the lead may
            # end the execution.
            assert not any(e["type"] == "response_end" for e in sub_stream), (
                f"{source_id}: worker leaked a response_end into the stream"
            )

        # --- 3. Lead/worker separation: goals were answered by workers ---
        lead_text = "".join(
            e.get("content", "")
            for e in events
            if e.get("type") == "content" and not e.get("source_id")
        )
        worker_texts = {sid: _worker_text(events, sid) for sid in worker_ids}
        combined_worker_text = " ".join(worker_texts.values())
        assert "reporting done" in combined_worker_text, (
            f"Workers did not produce their goal text. Worker texts: {worker_texts}"
        )
        assert lead_text.strip(), "Lead produced no summary content"

        # --- 4. Persistence round-trip: reload groups like the live stream ---
        # The durable write is a pre-emit barrier for response_end, but give
        # the API a short grace window for read-your-writes via the gateway.
        response_msg: dict | None = None
        for _ in range(10):
            chat = await authenticated_client.get(
                f"{entmoot_url}/chat/{session_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert chat.status_code == 200, chat.text
            messages = chat.json()["messages"]
            responses = [m for m in messages if m["kind"] == "response"]
            if responses:
                response_msg = responses[0]
                break
            await asyncio.sleep(0.5)
        assert response_msg is not None, (
            "Completed chat has no persisted response message"
        )

        parts = response_msg["parts"]
        persisted_ids = {
            p["metadata"]["source_id"]
            for p in parts
            if p.get("metadata", {}).get("source_id")
        }
        assert persisted_ids == worker_ids, (
            f"Persisted part source_ids {persisted_ids} != live worker "
            f"ids {worker_ids} — reload would group differently"
        )

        for part in parts:
            metadata = part.get("metadata", {})
            if metadata.get("source_id"):
                assert metadata.get("source"), (
                    f"Persisted part lost 'source' from "
                    f"{{source, source_id}}: {part['part_kind']} {metadata}"
                )

        # Per-worker text content must round-trip byte-for-byte, so replaying
        # a completed execution renders each worker box with the same text.
        for source_id in worker_ids:
            persisted_text = "".join(
                p.get("content") or ""
                for p in parts
                if p["part_kind"] == "text"
                and p.get("metadata", {}).get("source_id") == source_id
            )
            assert persisted_text == worker_texts[source_id], (
                f"{source_id}: persisted text differs from live stream.\n"
                f"live:      {worker_texts[source_id]!r}\n"
                f"persisted: {persisted_text!r}"
            )

        # Lead text must round-trip into parts WITHOUT worker identity, so
        # a reload keeps lead output out of the worker boxes.
        persisted_lead_text = "".join(
            p.get("content") or ""
            for p in parts
            if p["part_kind"] == "text" and not p.get("metadata", {}).get("source_id")
        )
        assert persisted_lead_text == lead_text, (
            f"Lead text did not round-trip.\n"
            f"live:      {lead_text!r}\n"
            f"persisted: {persisted_lead_text!r}"
        )

        # Live message-part events and persisted parts must agree per group
        # (same kinds, same order) — the projection contract for reload.
        kind_by_type = {
            "content": "text",
            "tool_call": "tool-call",
            "tool_return": "tool-return",
            "reasoning": "reasoning",
            "error": "error",
            "document": "document",
            "citation": "citation",
        }
        for source_id in worker_ids:
            live_kinds = [
                kind_by_type[e["type"]]
                for e in events
                if e.get("source_id") == source_id
                and e.get("type") in MESSAGE_PART_TYPES
            ]
            persisted_kinds = [
                p["part_kind"]
                for p in parts
                if p.get("metadata", {}).get("source_id") == source_id
            ]
            assert persisted_kinds == live_kinds, (
                f"{source_id}: persisted part kinds {persisted_kinds} != "
                f"live message-part kinds {live_kinds}"
            )
