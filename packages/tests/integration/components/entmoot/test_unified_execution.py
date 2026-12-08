"""Integration tests for the unified execution API.

Tests POST /executions, GET /executions/{id}/events, GET /executions/{id},
and POST /executions/{id}/cancel against the live k3s cluster.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/entmoot/test_unified_execution.py -v
"""

import asyncio
import json
import os

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
]


def _collect_sse_events(lines: list[str]) -> list[dict]:
    events = []
    for line in lines:
        if line.startswith("data:"):
            try:
                events.append(json.loads(line[5:].strip()))
            except json.JSONDecodeError:
                continue
    return events


@pytest.fixture
async def simple_agent(
    authenticated_client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    unique_id: str,
) -> dict:
    """Create a simple agent for unified execution tests."""
    agent_data = {
        "id": f"unified-test-{unique_id}",
        "name": f"Unified Exec Test {unique_id}",
        "description": "Agent for unified execution API tests",
        "system_prompt": "You are a helpful analyst. Answer questions directly.",
        "tool_groups": [
            {"name": "xylem-workspace", "description": "Workspace tools"},
        ],
        "execution_mode": "chat",
        "max_iterations": 5,
    }

    response = await authenticated_client.post(
        f"{entmoot_url}/agents",
        json=agent_data,
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert response.status_code == 201, (
        f"Agent creation failed: {response.status_code} {response.text}"
    )

    yield response.json()

    await authenticated_client.delete(
        f"{entmoot_url}/agents/{agent_data['id']}",
        headers={"X-Fangorn-Workspace": workspace_id},
    )


class TestSubmitExecution:
    """Tests for POST /executions."""

    @pytest.mark.llm
    @pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled",
    )
    async def test_submit_agent_execution_returns_202(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        simple_agent: dict,
    ) -> None:
        """POST /executions with agent type returns 202 with execution_id."""
        response = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "execution_type": "agent",
                "params": {
                    "type": "agent",
                    "agent_id": simple_agent["id"],
                    "messages": [{"role": "user", "content": "Say hello."}],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 202, (
            f"Expected 202, got {response.status_code}: {response.text}"
        )
        data = response.json()
        assert "execution_id" in data
        assert data["status"] == "queued"
        # 202 must point the caller at the SSE stream — output never comes
        # back from the POST itself.
        assert data["events_url"] == (
            f"/api/v1/executions/{data['execution_id']}/events"
        )

    async def test_submit_missing_agent_id_returns_422(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """POST /executions without agent_id for agent type returns 422."""
        response = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "execution_type": "agent",
                "params": {
                    "type": "agent",
                    "messages": [{"role": "user", "content": "Hello"}],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 422

    async def test_submit_missing_messages_returns_422(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        simple_agent: dict,
    ) -> None:
        """POST /executions without messages for agent type returns 422."""
        response = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "execution_type": "agent",
                "params": {
                    "type": "agent",
                    "agent_id": simple_agent["id"],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 422

    async def test_submit_nonexistent_agent_returns_404(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """POST /executions with unknown agent_id returns 404."""
        response = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "execution_type": "agent",
                "params": {
                    "type": "agent",
                    "agent_id": "nonexistent-agent-xyz",
                    "messages": [{"role": "user", "content": "Hello"}],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 404
        # The error should guide the caller toward the zero-setup builtin
        # rather than leaving them stuck, as happened in practice.
        assert "chat" in response.json()["detail"]

    @pytest.mark.failure_mode
    @pytest.mark.parametrize("params_type", ["seads", "plan", ""])
    async def test_submit_unknown_params_type_returns_422(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        params_type: str,
    ) -> None:
        """Only the declared params variants are accepted, at the boundary.

        ``params.type`` is the discriminator on the ExecutionParams union, so an
        unrecognised value must fail request-body validation as a clean 422
        rather than reaching a handler and failing late as a 500.
        """
        response = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={"params": {"type": params_type, "intent": "build something"}},
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 422, (
            f"params.type={params_type!r} should be rejected at 422, got "
            f"{response.status_code}: {response.text[:300]}"
        )

    @pytest.mark.failure_mode
    async def test_submit_without_auth_returns_401(
        self,
        http_client: httpx.AsyncClient,
        entmoot_url: str,
    ) -> None:
        """POST /executions without auth returns 401."""
        response = await http_client.post(
            f"{entmoot_url}/executions",
            json={
                "params": {
                    "type": "script",
                    "script_id": "does-not-matter",
                },
            },
        )
        assert response.status_code == 401


class TestStreamEvents:
    """Tests for GET /executions/{id}/events."""

    @pytest.mark.llm
    @pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled",
    )
    async def test_stream_events_completes_with_response_end(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        simple_agent: dict,
    ) -> None:
        """Submit then stream events -- should end with response_end."""
        submit = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "execution_type": "agent",
                "params": {
                    "type": "agent",
                    "agent_id": simple_agent["id"],
                    "messages": [{"role": "user", "content": "Say hello briefly."}],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert submit.status_code == 202
        execution_id = submit.json()["execution_id"]

        lines: list[str] = []
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=120.0,
        ) as response:
            assert response.status_code == 200
            assert response.headers.get("x-execution-id") == execution_id
            async for line in response.aiter_lines():
                lines.append(line)

        events = _collect_sse_events(lines)
        types = [e.get("type", "") for e in events]
        assert "response_end" in types, f"Missing response_end. Types: {types}"

    @pytest.mark.llm
    @pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled",
    )
    async def test_stream_events_json_format(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        simple_agent: dict,
    ) -> None:
        """GET with ?format=json returns buffered events as JSON array."""
        submit = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "execution_type": "agent",
                "params": {
                    "type": "agent",
                    "agent_id": simple_agent["id"],
                    "messages": [{"role": "user", "content": "Say hello briefly."}],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert submit.status_code == 202
        execution_id = submit.json()["execution_id"]

        # Stream first to ensure execution completes
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=120.0,
        ) as response:
            async for _ in response.aiter_lines():
                pass

        # Now fetch as JSON array
        json_response = await authenticated_client.get(
            f"{entmoot_url}/executions/{execution_id}/events",
            params={"format": "json"},
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert json_response.status_code == 200
        events = json_response.json()
        assert isinstance(events, list)
        assert len(events) > 0
        types = [e.get("type", "") for e in events]
        assert "response_end" in types

    async def test_stream_nonexistent_execution_returns_404(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """GET events for nonexistent execution returns 404."""
        response = await authenticated_client.get(
            f"{entmoot_url}/executions/nonexistent-id-xyz/events",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 404


class TestGetExecutionStatus:
    """Tests for GET /executions/{id}/status polling endpoint."""

    async def test_nonexistent_execution_returns_404(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """GET status for nonexistent execution returns 404."""
        response = await authenticated_client.get(
            f"{entmoot_url}/executions/nonexistent-id-xyz/status",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 404

    @pytest.mark.llm
    @pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled",
    )
    async def test_queued_execution_has_events_url(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        simple_agent: dict,
    ) -> None:
        """GET a freshly submitted execution returns queued/running with events_url."""
        submit = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "execution_type": "agent",
                "params": {
                    "type": "agent",
                    "agent_id": simple_agent["id"],
                    "messages": [{"role": "user", "content": "Say hello."}],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert submit.status_code == 202
        execution_id = submit.json()["execution_id"]

        response = await authenticated_client.get(
            f"{entmoot_url}/executions/{execution_id}/status",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["execution_id"] == execution_id
        assert data["status"] in ("queued", "running", "completed")
        assert data["execution_type"] == "agent"
        if data["status"] not in ("completed", "failed", "cancelled"):
            assert data["events_url"] is not None

        # Drain the execution so the agent fixture can clean up
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=120.0,
        ) as sse:
            async for _ in sse.aiter_lines():
                pass

    @pytest.mark.llm
    @pytest.mark.timeout(240)
    @pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled",
    )
    async def test_completed_execution_has_no_events_url(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        simple_agent: dict,
    ) -> None:
        """GET a completed execution returns terminal status with no events_url."""
        submit = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "execution_type": "agent",
                "params": {
                    "type": "agent",
                    "agent_id": simple_agent["id"],
                    "messages": [{"role": "user", "content": "Say hi."}],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert submit.status_code == 202
        execution_id = submit.json()["execution_id"]

        # Wait for completion
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=180.0,
        ) as sse:
            async for _ in sse.aiter_lines():
                pass

        # The SSE stream ending does NOT guarantee the terminal status has
        # been persisted — EventPersistence flushes the ResponseEndEvent to
        # Postgres asynchronously after the stream closes. Poll until the
        # status reaches a terminal state (or the bound trips).
        terminal_states = ("completed", "cancelled", "failed")
        data: dict | None = None
        for _ in range(30):  # 30 × 0.5s = 15s ceiling
            response = await authenticated_client.get(
                f"{entmoot_url}/executions/{execution_id}/status",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert response.status_code == 200
            data = response.json()
            if data["status"] in terminal_states:
                break
            await asyncio.sleep(0.5)

        assert data is not None
        assert data["status"] in ("completed", "cancelled"), (
            f"Execution did not reach terminal status within 15s after SSE close. "
            f"Last status: {data['status']!r}"
        )
        assert data["events_url"] is None
        assert data["completed_at"] is not None


class TestCancelExecution:
    """Tests for POST /executions/{id}/cancel."""

    async def test_cancel_nonexistent_execution_returns_404(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Cancel nonexistent execution returns 404."""
        response = await authenticated_client.post(
            f"{entmoot_url}/executions/nonexistent-id-xyz/cancel",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 404

    @pytest.mark.llm
    @pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled",
    )
    async def test_cancel_completed_execution_returns_409(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        simple_agent: dict,
    ) -> None:
        """Cancel already-completed execution returns 409."""
        submit = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "execution_type": "agent",
                "params": {
                    "type": "agent",
                    "agent_id": simple_agent["id"],
                    "messages": [{"role": "user", "content": "Say hi."}],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert submit.status_code == 202
        execution_id = submit.json()["execution_id"]

        # Wait for execution to complete via event stream
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=120.0,
        ) as response:
            async for _ in response.aiter_lines():
                pass

        # Poll until lifecycle state is terminal (stream ends before
        # the worker commits the final state to the lifecycle hash)
        for _ in range(10):
            status_resp = await authenticated_client.get(
                f"{entmoot_url}/executions/{execution_id}/status",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert status_resp.status_code == 200
            if status_resp.json()["status"] in ("completed", "failed", "cancelled"):
                break
            await asyncio.sleep(0.5)

        cancel = await authenticated_client.post(
            f"{entmoot_url}/executions/{execution_id}/cancel",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert cancel.status_code == 409


class TestSessionThreading:
    """Tests that consecutive executions in the same session thread correctly."""

    @pytest.mark.llm
    @pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled",
    )
    async def test_follow_up_includes_conversation_history(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        simple_agent: dict,
        unique_id: str,
    ) -> None:
        """Second execution in same session gets full conversation context."""
        # MUST fit chat_id (STORABLE_ID_MAX_LENGTH): "sess-" + 12-hex = 17
        # chars. When the column was nanoid-width (21), embedding
        # simple_agent["id"] (already ~25 chars) overflowed it, so the message
        # store silently dropped every write — the turn still ran, so this
        # test passed, but on a non-persisting session.
        session_id = f"sess-{unique_id}"
        headers = {"X-Fangorn-Workspace": workspace_id}

        # First turn
        submit1 = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "execution_type": "agent",
                "params": {
                    "type": "agent",
                    "agent_id": simple_agent["id"],
                    "messages": [{"role": "user", "content": "Say hello."}],
                    "session_id": session_id,
                },
            },
            headers=headers,
        )
        assert submit1.status_code == 202
        exec1_id = submit1.json()["execution_id"]

        # Wait for first execution to complete
        lines1: list[str] = []
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{exec1_id}/events",
            headers=headers,
            timeout=120.0,
        ) as sse:
            async for line in sse.aiter_lines():
                lines1.append(line)

        events1 = _collect_sse_events(lines1)
        end_events = [e for e in events1 if e.get("type") == "response_end"]
        assert len(end_events) > 0, "First execution did not complete"

        # Extract the response content for the follow-up
        final_content = end_events[0].get("metadata", {}).get("final_content", "Hello!")

        # Second turn -- follow-up with conversation history
        submit2 = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "execution_type": "agent",
                "params": {
                    "type": "agent",
                    "agent_id": simple_agent["id"],
                    "messages": [
                        {"role": "user", "content": "Say hello."},
                        {"role": "assistant", "content": final_content},
                        {"role": "user", "content": "Now say goodbye."},
                    ],
                    "session_id": session_id,
                    # Response message_id IS the execution_id — no "agent-"
                    # prefix. With the session_id now short enough to persist
                    # (see above), #704 resolves this branch anchor; a bogus
                    # prefix would raise on an unresolvable path.
                    "parent_message_id": exec1_id,
                },
            },
            headers=headers,
        )
        assert submit2.status_code == 202, (
            f"Follow-up failed: {submit2.status_code} {submit2.text}"
        )
        exec2_id = submit2.json()["execution_id"]

        # Wait for second execution to complete
        lines2: list[str] = []
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{exec2_id}/events",
            headers=headers,
            timeout=120.0,
        ) as sse:
            async for line in sse.aiter_lines():
                lines2.append(line)

        events2 = _collect_sse_events(lines2)
        types2 = [e.get("type", "") for e in events2]
        assert "response_end" in types2, f"Follow-up did not complete. Types: {types2}"

    @pytest.mark.llm
    @pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled",
    )
    async def test_session_id_persists_user_message(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        simple_agent: dict,
        unique_id: str,
    ) -> None:
        """Execution with session_id emits UserMessageEvent for persistence."""
        # MUST fit chat_id (STORABLE_ID_MAX_LENGTH): "sp-" + 12-hex = 15 chars.
        # A longer id is rejected before the persist this test exercises.
        session_id = f"sp-{unique_id}"
        headers = {"X-Fangorn-Workspace": workspace_id}

        submit = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "execution_type": "agent",
                "params": {
                    "type": "agent",
                    "agent_id": simple_agent["id"],
                    "messages": [{"role": "user", "content": "Hello."}],
                    "session_id": session_id,
                },
            },
            headers=headers,
        )
        assert submit.status_code == 202
        execution_id = submit.json()["execution_id"]

        lines: list[str] = []
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers=headers,
            timeout=120.0,
        ) as sse:
            async for line in sse.aiter_lines():
                lines.append(line)

        events = _collect_sse_events(lines)
        types = [e.get("type", "") for e in events]

        assert "response_start" in types, f"Missing response_start. Types: {types}"

        start = next(e for e in events if e["type"] == "response_start")
        assert start.get("chat_id") == session_id, (
            f"response_start.chat_id mismatch: "
            f"expected {session_id}, got {start.get('chat_id')}"
        )


class TestExecutionIdConsistency:
    """Tests that execution_id is consistent across the submit/stream lifecycle."""

    @pytest.mark.llm
    @pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled",
    )
    async def test_execution_id_in_events_matches_submission(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        simple_agent: dict,
    ) -> None:
        """All events carry the execution_id from the submission response."""
        submit = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "execution_type": "agent",
                "params": {
                    "type": "agent",
                    "agent_id": simple_agent["id"],
                    "messages": [{"role": "user", "content": "Say hello."}],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert submit.status_code == 202
        execution_id = submit.json()["execution_id"]

        lines: list[str] = []
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=120.0,
        ) as response:
            async for line in response.aiter_lines():
                lines.append(line)

        events = _collect_sse_events(lines)
        assert len(events) > 0

        expected_event_id = f"agent-{execution_id}"
        for event in events:
            event_id = event.get("execution_id") or event.get("response_id")
            assert event_id in (execution_id, expected_event_id), (
                f"Event {event.get('type')} has mismatched ID: "
                f"execution_id={event.get('execution_id')}, "
                f"response_id={event.get('response_id')}, "
                f"expected={execution_id} or {expected_event_id}"
            )


class TestBuiltinExecutionModes:
    """Tests for builtin agent_id values (chat).

    These agent IDs skip the agent store lookup and use inline
    AgentDefinitions with the corresponding ExecutionMode. Verifies
    the full loop: submit -> worker picks up -> executor runs ->
    events stream back with content.
    """

    @pytest.mark.llm
    @pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled",
    )
    @pytest.mark.parametrize("agent_id", ["chat"])
    async def test_builtin_mode_executes_and_streams_content(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        agent_id: str,
    ) -> None:
        """Builtin agent_id submits, executes, and streams a content event."""
        submit = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "params": {
                    "type": "agent",
                    "agent_id": agent_id,
                    "messages": [
                        {"role": "user", "content": "Say hello in one sentence."}
                    ],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert submit.status_code == 202, (
            f"Expected 202, got {submit.status_code}: {submit.text}"
        )
        execution_id = submit.json()["execution_id"]

        lines: list[str] = []
        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=120.0,
        ) as response:
            assert response.status_code == 200
            async for line in response.aiter_lines():
                lines.append(line)

        events = _collect_sse_events(lines)
        types = [e.get("type", "") for e in events]

        assert "response_end" in types, (
            f"Missing response_end for agent_id={agent_id}. Types: {types}"
        )
        assert "content" in types, (
            f"Missing content event for agent_id={agent_id}. "
            f"Types: {types}. The executor should emit a ContentEvent "
            f"with the assistant's text response."
        )

    @pytest.mark.parametrize("agent_id", ["chat"])
    async def test_builtin_mode_submission_accepted(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        agent_id: str,
    ) -> None:
        """All builtin ExecutionMode values are accepted without store lookup."""
        submit = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "params": {
                    "type": "agent",
                    "agent_id": agent_id,
                    "messages": [{"role": "user", "content": "Hello"}],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert submit.status_code == 202, (
            f"Builtin agent_id={agent_id!r} rejected: "
            f"{submit.status_code} {submit.text}"
        )
        data = submit.json()
        assert "execution_id" in data
        assert data["status"] == "queued"

    @pytest.mark.failure_mode
    async def test_retired_mode_names_rejected_as_agent_id(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """``chat`` is the only builtin agent id; nothing else is special-cased.

        A name that once denoted its own execution mode must fall through to the
        store lookup and 404, not resolve to a builtin.
        """
        for agent_id in ("seads", "plan"):
            submit = await authenticated_client.post(
                f"{entmoot_url}/executions",
                json={
                    "params": {
                        "type": "agent",
                        "agent_id": agent_id,
                        "messages": [{"role": "user", "content": "Hello"}],
                    },
                },
                headers={"X-Fangorn-Workspace": workspace_id},
            )

            assert submit.status_code == 404, (
                f"agent_id={agent_id!r} should be rejected (404) but got "
                f"{submit.status_code}: {submit.text}"
            )
