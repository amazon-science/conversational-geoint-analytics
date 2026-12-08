"""Integration test for context window graceful degradation.

Validates that the ChatExecutor completes tool-heavy sessions without
crashing due to ContextWindowOverflowException. These tests exercise
the live executor path with the default conversation manager config
(window_size=40, proactive compression at 70%).

Note: Triggering actual message trimming requires either a very long
multi-turn session or ENTMOOT_CONTEXT_WINDOW_SIZE=4 set on the worker
deployment. The unit tests in test_context_overflow.py validate the
trimming logic and hook behavior directly. These integration tests
confirm the wiring doesn't crash on real Bedrock calls.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/entmoot/test_context_degradation.py -v
"""

import asyncio
import os

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.llm,
    pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled",
    ),
]


class TestContextDegradation:
    """Validate chat executor survives tool-heavy sessions.

    Executions are immutable audit records with no DELETE endpoint,
    so no teardown cleanup is needed.

    Note: a former ``test_tool_heavy_session_completes_without_overflow`` test
    asked the agent to "list all datasets, get the schema/preview/summary of
    each." It was removed deliberately: it ran in the shared analyst workspace,
    so its wall-clock grew without bound as CI accumulated datasets (the agent
    profiles every dataset present), and a heavily-populated workspace pushed it
    past its poll timeout. The context-trimming *logic* is covered by the unit
    tests in ``test_context_overflow.py``; the parallelization guidance that
    keeps such fan-out fast lives in the chat system prompt.
    """

    async def test_events_stream_contains_tool_calls(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """The session exercises at least one tool call (confirms agent loop ran).

        The ListWorkspaceDatasets call is data-independent (works even on
        an empty workspace), so this assertion is stable regardless of
        workspace state or concurrent test interference.
        """
        response = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "params": {
                    "type": "agent",
                    "agent_id": "chat",
                    "messages": [
                        {
                            "role": "user",
                            "content": "List all datasets in this workspace.",
                        }
                    ],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert response.status_code == 202
        execution_id = response.json()["execution_id"]

        # Wait for completion
        body = {}
        for _ in range(60):
            await asyncio.sleep(2)
            status_resp = await authenticated_client.get(
                f"{entmoot_url}/executions/{execution_id}/status",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            if status_resp.status_code == 200:
                body = status_resp.json()
                if body["status"] in ("completed", "failed"):
                    break

        assert body.get("status") == "completed", (
            f"Execution did not complete: status={body.get('status')}, "
            f"error={body.get('error')}"
        )

        # Fetch events as JSON
        events_resp = await authenticated_client.get(
            f"{entmoot_url}/executions/{execution_id}/events",
            params={"format": "json"},
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert events_resp.status_code == 200
        events = events_resp.json()
        tool_calls = [e for e in events if e.get("type") == "tool_call"]
        # ListWorkspaceDatasets is data-independent — always fires
        # regardless of workspace contents
        assert len(tool_calls) >= 1, (
            f"Expected at least 1 tool call, got {len(tool_calls)}"
        )
