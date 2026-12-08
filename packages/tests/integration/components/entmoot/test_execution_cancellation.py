"""Integration tests for execution cancellation (#615).

The cancel endpoint must terminate the real execution: the worker races
``executor.run()`` against the durable ``cancel:{execution_id}`` key, so a
Stop reaches a blocked executor in bounded time, exactly one
``response_end(status="cancelled")`` is emitted, and nothing is published
after the terminal event (spawned workers stop with the lead).

Run with:
    make dev && make port-forward
    uv run pytest \
        packages/tests/integration/components/entmoot/test_execution_cancellation.py -v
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

SKIP_LLM = os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes")

# Bound between the cancel request and the authoritative terminal event.
# The worker polls the durable cancel key every 0.5s, then cancels and
# awaits the executor task — 30s is generous headroom for a loaded cluster.
CANCEL_CONFIRM_SECONDS = 30.0

TERMINAL_STATES = ("completed", "failed", "cancelled")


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


async def _submit_chat(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    content: str,
) -> str:
    """Submit a builtin chat execution and return its execution_id."""
    response = await client.post(
        f"{entmoot_url}/executions",
        json={
            "params": {
                "type": "agent",
                "agent_id": "chat",
                "messages": [{"role": "user", "content": content}],
            },
        },
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert response.status_code == 202, (
        f"Submission failed: {response.status_code} {response.text}"
    )
    return response.json()["execution_id"]


async def _poll_terminal_status(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    execution_id: str,
    deadline_s: float = CANCEL_CONFIRM_SECONDS,
) -> str:
    """Poll the status endpoint until a terminal state or the deadline."""
    status = ""
    deadline = time.monotonic() + deadline_s
    while time.monotonic() < deadline:
        response = await client.get(
            f"{entmoot_url}/executions/{execution_id}/status",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200, response.text
        status = response.json()["status"]
        if status in TERMINAL_STATES:
            return status
        await asyncio.sleep(0.5)
    return status


async def _read_event_replay(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    execution_id: str,
) -> list[dict]:
    """Fetch the buffered event replay as a JSON array."""
    response = await client.get(
        f"{entmoot_url}/executions/{execution_id}/events",
        params={"format": "json"},
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert response.status_code == 200, response.text
    events = response.json()
    assert isinstance(events, list)
    return events


def _assert_single_cancelled_terminal(events: list[dict]) -> None:
    """The replay ends with exactly one response_end(status='cancelled')."""
    assert events, "Event replay is empty — no terminal event was stored"
    end_events = [e for e in events if e.get("type") == "response_end"]
    assert len(end_events) == 1, (
        f"Expected exactly one response_end, got {len(end_events)}: "
        f"{[e.get('status') for e in end_events]}"
    )
    assert end_events[0]["status"] == "cancelled", (
        f"Terminal status was {end_events[0]['status']!r}, expected 'cancelled'"
    )
    # Nothing may be published after terminal finalization — a content or
    # tool event after response_end means a worker outlived the lead.
    assert events[-1].get("type") == "response_end", (
        f"Events were published after the terminal event: "
        f"{[e.get('type') for e in events]}"
    )


class TestCancelQueuedExecution:
    """Cancel lands before (or as) the worker picks the job up.

    Marked ``llm``: whether the worker reaches Bedrock before the cancel
    key is noticed is a race, so deterministic 'cancelled' (not 'failed')
    requires live AWS credentials for the case where the model call wins
    the pickup race.
    """

    @pytest.mark.llm
    @pytest.mark.skipif(SKIP_LLM, reason="LLM tests disabled")
    async def test_cancel_immediately_after_submit_reaches_cancelled(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """A cancel issued right after submit yields one cancelled terminal.

        Regression for #615: the UI used to cancel with an empty execution
        ID during the submit race, so the real execution kept running (and
        spending tokens). Cancelling the real ID must terminate it whether
        the worker has started or not.
        """
        execution_id = await _submit_chat(
            authenticated_client,
            entmoot_url,
            workspace_id,
            "Write a detailed 2000-word essay on the history of cartography.",
        )

        cancel = await authenticated_client.post(
            f"{entmoot_url}/executions/{execution_id}/cancel",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert cancel.status_code == 200, (
            f"Cancel of a fresh execution failed: {cancel.status_code} {cancel.text}"
        )
        assert cancel.json()["status"] == "cancelling"

        status = await _poll_terminal_status(
            authenticated_client, entmoot_url, workspace_id, execution_id
        )
        assert status == "cancelled", (
            f"Execution did not reach 'cancelled' within "
            f"{CANCEL_CONFIRM_SECONDS}s (last status: {status!r})"
        )

        events = await _read_event_replay(
            authenticated_client, entmoot_url, workspace_id, execution_id
        )
        _assert_single_cancelled_terminal(events)

    @pytest.mark.failure_mode
    @pytest.mark.llm
    @pytest.mark.skipif(SKIP_LLM, reason="LLM tests disabled")
    async def test_cancel_already_cancelled_execution_returns_409(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """A second cancel after the terminal state is a clean 409."""
        execution_id = await _submit_chat(
            authenticated_client,
            entmoot_url,
            workspace_id,
            "Write a detailed 2000-word essay on the history of longitude.",
        )
        first = await authenticated_client.post(
            f"{entmoot_url}/executions/{execution_id}/cancel",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert first.status_code == 200, first.text

        status = await _poll_terminal_status(
            authenticated_client, entmoot_url, workspace_id, execution_id
        )
        assert status == "cancelled", f"Setup did not reach cancelled: {status!r}"

        second = await authenticated_client.post(
            f"{entmoot_url}/executions/{execution_id}/cancel",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert second.status_code == 409, (
            f"Expected 409 for cancel of a cancelled execution, got "
            f"{second.status_code}: {second.text}"
        )


class TestCancelRunningExecution:
    """Cancel interrupts a live model stream in bounded time."""

    @pytest.mark.llm
    @pytest.mark.timeout(300)
    @pytest.mark.skipif(SKIP_LLM, reason="LLM tests disabled")
    async def test_cancel_mid_stream_emits_single_cancelled_response_end(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Stop during generation reaches confirmed 'cancelled' in bounded time.

        The worker races the executor against the durable cancel key, so a
        blocked Bedrock stream is interrupted within the poll interval — not
        only between agent iterations.
        """
        execution_id = await _submit_chat(
            authenticated_client,
            entmoot_url,
            workspace_id,
            "Write a very detailed 3000-word essay about the history of "
            "map projections, covering at least twelve distinct projections.",
        )

        lines: list[str] = []
        cancelled_at: float | None = None
        end_seen_at: float | None = None
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=180.0,
        ) as response:
            assert response.status_code == 200
            async for line in response.aiter_lines():
                lines.append(line)
                if not line.startswith("data:"):
                    continue
                if cancelled_at is None:
                    # First real event — the execution is live. Cancel now,
                    # keeping the SSE stream open so the terminal event stays
                    # authoritative.
                    cancel = await authenticated_client.post(
                        f"{entmoot_url}/executions/{execution_id}/cancel",
                        headers={"X-Fangorn-Workspace": workspace_id},
                    )
                    assert cancel.status_code == 200, (
                        f"Cancel of a running execution failed: "
                        f"{cancel.status_code} {cancel.text}"
                    )
                    cancelled_at = time.monotonic()
                if '"response_end"' in line:
                    end_seen_at = time.monotonic()
                    break

        assert cancelled_at is not None, "SSE stream produced no events"
        assert end_seen_at is not None, (
            "SSE stream closed without a response_end after cancellation"
        )
        elapsed = end_seen_at - cancelled_at
        assert elapsed < CANCEL_CONFIRM_SECONDS, (
            f"response_end arrived {elapsed:.1f}s after cancel — the "
            f"executor was not interrupted in bounded time"
        )

        stream_events = _collect_sse_events(lines)
        stream_ends = [e for e in stream_events if e.get("type") == "response_end"]
        assert len(stream_ends) == 1
        assert stream_ends[0]["status"] == "cancelled", (
            f"Live terminal status was {stream_ends[0]['status']!r}"
        )

        status = await _poll_terminal_status(
            authenticated_client, entmoot_url, workspace_id, execution_id
        )
        assert status == "cancelled"

        # The durable replay must agree with the live stream: one terminal
        # event, nothing after it.
        events = await _read_event_replay(
            authenticated_client, entmoot_url, workspace_id, execution_id
        )
        _assert_single_cancelled_terminal(events)

    @pytest.mark.llm
    @pytest.mark.slow
    @pytest.mark.timeout(300)
    @pytest.mark.skipif(SKIP_LLM, reason="LLM tests disabled")
    async def test_cancel_stops_spawned_workers_with_the_lead(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Cancelling the lead also stops in-flight spawned chat workers.

        Task cancellation propagates through chat spawn's ``asyncio.gather``,
        so after the single cancelled terminal event NO worker event (content,
        tool call, worker bracket) may appear in the durable replay.
        """
        execution_id = await _submit_chat(
            authenticated_client,
            entmoot_url,
            workspace_id,
            "Before doing anything else, call your spawn tool exactly once "
            "with two tasks: role 'alpha' with goal 'Use execute_python to "
            "compute the sum of squares of the integers 1 through 5000000, "
            "one million at a time, printing progress after each chunk' and "
            "role 'beta' with the same goal. Do not answer directly and do "
            "not skip the spawn call.",
        )

        cancelled_at: float | None = None
        saw_worker_start = False
        end_status: str | None = None
        deadline = time.monotonic() + 240.0
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=250.0,
        ) as response:
            assert response.status_code == 200
            async for line in response.aiter_lines():
                if time.monotonic() > deadline:
                    break
                if not line.startswith("data:"):
                    continue
                try:
                    event = json.loads(line[5:].strip())
                except json.JSONDecodeError:
                    continue
                if event.get("type") == "worker_start" and cancelled_at is None:
                    saw_worker_start = True
                    cancel = await authenticated_client.post(
                        f"{entmoot_url}/executions/{execution_id}/cancel",
                        headers={"X-Fangorn-Workspace": workspace_id},
                    )
                    assert cancel.status_code == 200, cancel.text
                    cancelled_at = time.monotonic()
                if event.get("type") == "response_end":
                    end_status = event.get("status")
                    break

        assert saw_worker_start, (
            "The lead never spawned a worker (no worker_start event) — "
            "cannot exercise worker cancellation propagation"
        )
        assert end_status == "cancelled", (
            f"Terminal status was {end_status!r}, expected 'cancelled'"
        )
        assert cancelled_at is not None

        status = await _poll_terminal_status(
            authenticated_client, entmoot_url, workspace_id, execution_id
        )
        assert status == "cancelled"

        events = await _read_event_replay(
            authenticated_client, entmoot_url, workspace_id, execution_id
        )
        _assert_single_cancelled_terminal(events)

        # No worker may publish after the terminal event, and the workers'
        # own (swallowed) response ends must never surface: the single
        # terminal event above already proves the latter, this proves the
        # sub-streams went quiet with the lead.
        terminal_seq = next(
            e["sequence"] for e in events if e.get("type") == "response_end"
        )
        late_worker_events = [
            e
            for e in events
            if e.get("source_id") and e.get("sequence", 0) > terminal_seq
        ]
        assert not late_worker_events, (
            f"Worker events were published after cancellation: "
            f"{[(e.get('type'), e.get('source_id')) for e in late_worker_events]}"
        )
