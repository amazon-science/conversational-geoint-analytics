"""Integration tests for SSE stream resilience against the live cluster.

Covers the heartbeat stream-death regression and the reconnect contract the
UI watchdog depends on:

- A stream must SURVIVE consecutive idle heartbeat intervals. The original
  bug (asyncio.wait_for around the pubsub listener's __anext__) killed the
  subscription on the FIRST idle timeout — the stream ended cleanly after
  one heartbeat, freezing the UI mid-response.
- On a drop, the client re-attaches with ?after=<lastSeq> and the server
  replays the Valkey buffer from there; ?format=json&after= serves the
  dead-execution tail replay; /status is the liveness probe.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/entmoot/test_stream_resilience.py -v
"""

import asyncio
import json
import os
import time

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
]

# Server-side keepalive cadence (HEARTBEAT_INTERVAL in entmoot's SSE routes).
HEARTBEAT_INTERVAL_S = 15.0


def _collect_sse_events(lines: list[str]) -> list[dict]:
    events = []
    for line in lines:
        if line.startswith("data:"):
            try:
                events.append(json.loads(line[5:].strip()))
            except json.JSONDecodeError:
                continue
    return events


def _count_heartbeats(lines: list[str]) -> int:
    return sum(1 for line in lines if line.startswith(": heartbeat"))


class TestWorkspaceStreamHeartbeatSurvival:
    """The workspace stream is idle-heavy — ideal for the regression probe."""

    @pytest.mark.timeout(90)
    async def test_stream_survives_two_consecutive_heartbeat_intervals(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """The stream must stay open across >= 2 idle heartbeat intervals.

        Under the wait_for bug the server closed the stream cleanly right
        after the FIRST idle heartbeat (~15s in). Reading for just over two
        intervals distinguishes healthy (still open) from regressed (server
        closes early). Survival is the assertion; heartbeat COUNT is not —
        the workspace is shared, and any concurrent test publishing to the
        channel makes get_message return a frame instead of None for that
        interval (the type filter discards it only after the read), so
        heartbeat cadence is nondeterministic here. Deterministic heartbeat
        coverage lives in src/entmoot/tests/api/test_stream_heartbeat.py.

        A type filter no concurrent test emits keeps data frames off the
        wire, so the client observes only heartbeats (if any).
        """
        observe_for = HEARTBEAT_INTERVAL_S * 2 + 10  # two intervals + slack
        lines: list[str] = []
        server_closed_at: float | None = None
        started = time.monotonic()

        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/workspace/{workspace_id}/events"
            "?types=stream-resilience-probe",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=httpx.Timeout(10.0, read=HEARTBEAT_INTERVAL_S + 10),
        ) as response:
            assert response.status_code == 200
            try:
                async with asyncio.timeout(observe_for):
                    async for line in response.aiter_lines():
                        lines.append(line)
                # aiter_lines completed -> the SERVER ended the stream.
                server_closed_at = time.monotonic() - started
            except TimeoutError:
                pass  # still open after the observation window — healthy

        assert server_closed_at is None, (
            f"Server closed the workspace stream after {server_closed_at:.1f}s "
            f"— the heartbeat killed the pubsub subscription (wait_for "
            f"regression). Heartbeats seen: {_count_heartbeats(lines)}. "
            f"Lines: {lines[-5:]}"
        )


@pytest.fixture
async def completed_chat_execution(
    authenticated_client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
) -> dict:
    """Run a builtin chat execution to completion; return id + its events."""
    headers = {"X-Fangorn-Workspace": workspace_id}
    submit = await authenticated_client.post(
        f"{entmoot_url}/executions",
        json={
            "params": {
                "type": "agent",
                "agent_id": "chat",
                "messages": [
                    {"role": "user", "content": "Say hello in one short sentence."}
                ],
            },
        },
        headers=headers,
    )
    assert submit.status_code == 202, (
        f"Fixture setup failed: {submit.status_code} {submit.text}"
    )
    execution_id = submit.json()["execution_id"]

    lines: list[str] = []
    async with authenticated_client.stream(
        "GET",
        f"{entmoot_url}/executions/{execution_id}/events",
        headers=headers,
        timeout=120.0,
    ) as sse:
        assert sse.status_code == 200
        async for line in sse.aiter_lines():
            lines.append(line)

    events = _collect_sse_events(lines)
    types = [e.get("type") for e in events]
    assert "response_end" in types, (
        f"Fixture execution did not complete. Types: {types}"
    )
    return {"execution_id": execution_id, "events": events}


@pytest.mark.llm
@pytest.mark.skipif(
    os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
    reason="LLM tests disabled",
)
class TestReconnectReplayContract:
    """The server-side contract the UI's reconnect watchdog relies on."""

    async def test_sse_reattach_with_after_resumes_from_sequence(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        completed_chat_execution: dict,
    ) -> None:
        """Re-attaching with ?after=<seq> replays only events past <seq>,
        through response_end — the mid-generation reconnect path."""
        execution_id = completed_chat_execution["execution_id"]
        events = completed_chat_execution["events"]
        sequences = sorted(
            e["sequence"] for e in events if isinstance(e.get("sequence"), int)
        )
        assert len(sequences) >= 2, f"Need >= 2 sequenced events, got {sequences}"
        # Simulate a drop after the first event.
        resume_from = sequences[0]

        lines: list[str] = []
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events"
            f"?format=sse&after={resume_from}",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=60.0,
        ) as response:
            assert response.status_code == 200
            async for line in response.aiter_lines():
                lines.append(line)

        replayed = _collect_sse_events(lines)
        replayed_seqs = [e["sequence"] for e in replayed]
        assert replayed_seqs, "Reconnect replayed nothing"
        assert min(replayed_seqs) > resume_from, (
            f"Replay included events at/before after={resume_from}: "
            f"{replayed_seqs} — the client would double-apply them"
        )
        assert replayed[-1]["type"] == "response_end", (
            f"Replay must run through the terminal event; "
            f"got {[e['type'] for e in replayed]}"
        )

    async def test_json_tail_replay_matches_live_stream(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        completed_chat_execution: dict,
    ) -> None:
        """?format=json&after=<seq> returns exactly the events past <seq> —
        the dead-execution tail replay the watchdog performs after /status
        reports terminal."""
        execution_id = completed_chat_execution["execution_id"]
        events = completed_chat_execution["events"]
        sequences = sorted(
            e["sequence"] for e in events if isinstance(e.get("sequence"), int)
        )
        resume_from = sequences[0]

        response = await authenticated_client.get(
            f"{entmoot_url}/executions/{execution_id}/events",
            params={"format": "json", "after": resume_from},
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200
        tail = response.json()
        assert isinstance(tail, list) and tail, "Tail replay returned nothing"

        tail_seqs = [e["sequence"] for e in tail]
        live_tail_seqs = [s for s in sequences if s > resume_from]
        assert tail_seqs == live_tail_seqs, (
            f"JSON tail replay diverges from the live stream: "
            f"replay={tail_seqs}, live={live_tail_seqs}"
        )
        assert tail[-1]["type"] == "response_end"

    async def test_status_is_pollable_while_stream_is_open(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """/status answers concurrently with an open SSE stream — the
        liveness probe the watchdog fires on every drop. It must report a
        real lifecycle state, not 404/queue-lag, while events still flow."""
        headers = {"X-Fangorn-Workspace": workspace_id}
        submit = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "params": {
                    "type": "agent",
                    "agent_id": "chat",
                    "messages": [
                        {"role": "user", "content": "Count from 1 to 20 slowly."}
                    ],
                },
            },
            headers=headers,
        )
        assert submit.status_code == 202
        execution_id = submit.json()["execution_id"]

        statuses: list[str] = []
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers=headers,
            timeout=120.0,
        ) as sse:
            assert sse.status_code == 200
            polled_midstream = False
            async for line in sse.aiter_lines():
                # Poll status the moment the stream proves it's live.
                if not polled_midstream and line.startswith("data:"):
                    polled_midstream = True
                    status_resp = await authenticated_client.get(
                        f"{entmoot_url}/executions/{execution_id}/status",
                        headers=headers,
                    )
                    assert status_resp.status_code == 200, (
                        f"Status probe failed mid-stream: {status_resp.text}"
                    )
                    statuses.append(status_resp.json()["status"])

        assert statuses, "Stream produced no events to poll against"
        assert statuses[0] in ("queued", "running", "completed"), (
            f"Mid-stream status probe returned unexpected state: {statuses[0]}"
        )
