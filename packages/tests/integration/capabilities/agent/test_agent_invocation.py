"""LLM evaluation tests for agent execution via unified API.

Tests the full agent execution flow with real LLM calls — submission,
the inference loop, tool use, and event streaming. These tests are
non-deterministic (real Bedrock) and require AWS credentials in Entmoot.

These tests assert on OUTCOMES, not just terminal status: an execution
that ``failed`` is a test failure, a tool-use execution must show
tool_call/tool_return events, and a streamed response must deliver
actual content. "Completed-or-failed" is not a meaningful assertion —
it passes even when the agent crashed.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/agent/test_agent_invocation.py -v
"""

import asyncio

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.capability, pytest.mark.llm]


@pytest.fixture
def llm_agent_data(unique_id: str) -> dict:
    """Create sample agent definition for LLM testing.

    This fixture is specific to LLM eval tests and differs from the shared
    sample_agent_data fixture by using a more concise system prompt.
    """
    return {
        "id": f"llm-test-agent-{unique_id}",
        "name": f"LLM Test Agent {unique_id}",
        "description": "Agent for LLM evaluation tests",
        "system_prompt": "You are a helpful assistant. Be concise.",
        "tool_groups": [
            {
                "name": "xylem-analytics",
                "description": "Analytics tools",
                "tools": [],
            }
        ],
        "model_id": "us.anthropic.claude-sonnet-4-6",
        "max_iterations": 3,
        "metadata": {"test": True},
    }


async def _poll_execution(
    http_client: httpx.AsyncClient,
    entmoot_url: str,
    execution_id: str,
    headers: dict,
    timeout: float = 60.0,
) -> dict:
    """Poll execution status until terminal state."""
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        status_resp = await http_client.get(
            f"{entmoot_url}/executions/{execution_id}/status",
            headers=headers,
        )
        if status_resp.status_code != 200:
            return {"status_code": status_resp.status_code, "text": status_resp.text}
        state = status_resp.json()
        if state["status"] in ("completed", "failed", "cancelled"):
            return state
        await asyncio.sleep(1.0)
    return {"status": "timeout"}


async def _fetch_events(
    http_client: httpx.AsyncClient,
    entmoot_url: str,
    execution_id: str,
    headers: dict,
) -> list[dict]:
    """Return the buffered event list for a finished execution."""
    resp = await http_client.get(
        f"{entmoot_url}/executions/{execution_id}/events",
        params={"format": "json"},
        headers=headers,
        timeout=30.0,
    )
    resp.raise_for_status()
    events = resp.json()
    assert isinstance(events, list), f"Expected event list, got {type(events)}"
    return events


class TestAgentExecution:
    """Tests for agent execution via unified API with real LLM."""

    async def test_simple_message_response(
        self,
        require_full_stack: None,
        http_client: httpx.AsyncClient,
        entmoot_url: str,
        auth_headers: dict,
        llm_agent_data: dict,
    ) -> None:
        """Agent completes a simple message and emits a non-empty answer."""
        headers = auth_headers

        # Agent creation is deterministic — a failure here is a real bug,
        # not a reason to skip past it.
        create_response = await http_client.post(
            f"{entmoot_url}/agents",
            json=llm_agent_data,
            headers=headers,
        )
        assert create_response.status_code in (200, 201), (
            f"Agent creation failed: {create_response.status_code} "
            f"{create_response.text}"
        )

        try:
            submit_response = await http_client.post(
                f"{entmoot_url}/executions",
                json={
                    "params": {
                        "type": "agent",
                        "agent_id": llm_agent_data["id"],
                        "messages": [
                            {"role": "user", "content": "Say hello in one word."}
                        ],
                    },
                },
                headers=headers,
                timeout=60.0,
            )

            # /executions submission is synchronous-cheap (the LLM is invoked
            # async by the worker), so it always returns 202 on a healthy stack.
            # This class is require_full_stack-gated, so a 5xx here is a real
            # entmoot/gateway regression, not "LLM unavailable" — assert, don't
            # skip. LLM unavailability would instead surface as a 'failed' status
            # during polling below.
            assert submit_response.status_code == 202, (
                f"Submission failed: {submit_response.status_code} "
                f"{submit_response.text}"
            )

            execution_id = submit_response.json()["execution_id"]
            state = await _poll_execution(
                http_client, entmoot_url, execution_id, headers
            )
            # A simple greeting must COMPLETE — "failed" is a failure, not a
            # pass. The old `status in (completed, failed)` was a no-op.
            assert state.get("status") == "completed", (
                f"Execution did not complete: {state}"
            )

            # And it must have produced visible assistant content.
            events = await _fetch_events(
                http_client, entmoot_url, execution_id, headers
            )
            types = [e.get("type", "") for e in events]
            assert "response_end" in types, f"No response_end event. Types: {types}"
            content_events = [e for e in events if e.get("type") == "content"]
            assert content_events, (
                f"Agent produced no content events. Event types: {types}"
            )

        finally:
            await http_client.delete(
                f"{entmoot_url}/agents/{llm_agent_data['id']}",
                headers=headers,
            )

    async def test_tool_use_execution(
        self,
        require_full_stack: None,
        http_client: httpx.AsyncClient,
        entmoot_url: str,
        auth_headers: dict,
        llm_agent_data: dict,
    ) -> None:
        """Agent actually invokes a tool when asked to list datasets."""
        headers = auth_headers

        agent_data = llm_agent_data.copy()
        agent_data["system_prompt"] = (
            "You are a data analyst. Use tools to answer questions."
        )
        agent_data["max_iterations"] = 5

        create_response = await http_client.post(
            f"{entmoot_url}/agents",
            json=agent_data,
            headers=headers,
        )
        assert create_response.status_code in (200, 201), (
            f"Agent creation failed: {create_response.status_code} "
            f"{create_response.text}"
        )

        try:
            submit_response = await http_client.post(
                f"{entmoot_url}/executions",
                json={
                    "params": {
                        "type": "agent",
                        "agent_id": agent_data["id"],
                        "messages": [
                            {"role": "user", "content": "List available datasets."}
                        ],
                    },
                },
                headers=headers,
                timeout=120.0,
            )

            # Submission is async-dispatch (202); a 5xx is a real regression on
            # this require_full_stack-gated path, not LLM unavailability.
            assert submit_response.status_code == 202, (
                f"Unexpected status {submit_response.status_code}: "
                f"{submit_response.text[:300]}"
            )

            execution_id = submit_response.json()["execution_id"]
            state = await _poll_execution(
                http_client, entmoot_url, execution_id, headers, timeout=120.0
            )
            assert state.get("status") == "completed", (
                f"Tool-use execution did not complete: {state}"
            )

            # The whole point of this test: the agent must have CALLED a tool
            # and received a result back. The previous version asserted only
            # terminal status, so an agent that answered "I can't" from
            # general knowledge — calling nothing — passed.
            events = await _fetch_events(
                http_client, entmoot_url, execution_id, headers
            )
            types = [e.get("type", "") for e in events]
            assert "tool_call" in types, (
                f"Agent made no tool call when asked to list datasets. "
                f"Event types: {types}"
            )
            assert "tool_return" in types, (
                f"Agent's tool call produced no return. Event types: {types}"
            )

        finally:
            await http_client.delete(
                f"{entmoot_url}/agents/{agent_data['id']}",
                headers=headers,
            )


class TestStreamingResponses:
    """Tests for streaming execution events."""

    async def test_streaming_returns_events(
        self,
        require_full_stack: None,
        http_client: httpx.AsyncClient,
        entmoot_url: str,
        auth_headers: dict,
        llm_agent_data: dict,
    ) -> None:
        """Execution event stream delivers SSE-framed content, not just a 200."""
        headers = auth_headers

        create_response = await http_client.post(
            f"{entmoot_url}/agents",
            json=llm_agent_data,
            headers=headers,
        )
        assert create_response.status_code in (200, 201), (
            f"Agent creation failed: {create_response.status_code} "
            f"{create_response.text}"
        )

        try:
            submit_response = await http_client.post(
                f"{entmoot_url}/executions",
                json={
                    "params": {
                        "type": "agent",
                        "agent_id": llm_agent_data["id"],
                        "messages": [{"role": "user", "content": "Say hello."}],
                    },
                },
                headers=headers,
                timeout=60.0,
            )

            # Async-dispatch submission always 202 on a healthy stack; a 5xx is a
            # real regression, not LLM unavailability (which surfaces in events).
            assert submit_response.status_code == 202, (
                f"Submission failed: {submit_response.status_code} "
                f"{submit_response.text[:300]}"
            )
            execution_id = submit_response.json()["execution_id"]

            collected: list[str] = []
            async with http_client.stream(
                "GET",
                f"{entmoot_url}/executions/{execution_id}/events",
                headers=headers,
                timeout=60.0,
            ) as response:
                assert response.status_code == 200, (
                    f"Event stream returned {response.status_code}"
                )
                # The endpoint MUST be an SSE stream — the previous
                # `"text/event-stream" in ct OR status == 200` let any 200
                # response pass, defeating the check.
                content_type = response.headers.get("content-type", "")
                assert "text/event-stream" in content_type, (
                    f"Expected SSE content-type, got {content_type!r}"
                )
                async for line in response.aiter_lines():
                    if line.startswith("data:"):
                        collected.append(line)

            # An empty stream means nothing was delivered to the UI.
            assert collected, "Event stream produced no SSE data lines"

        finally:
            await http_client.delete(
                f"{entmoot_url}/agents/{llm_agent_data['id']}",
                headers=headers,
            )
