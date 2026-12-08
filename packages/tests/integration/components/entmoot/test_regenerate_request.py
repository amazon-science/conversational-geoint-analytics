"""Integration tests for regenerate-from-existing-request (#614).

Regeneration resubmits the original request's persisted message ID via
``regenerate_request_id``. Entmoot validates the ID is a request message
the caller owns (scoped through its session to the submitted chat,
workspace, and principal, with matching terminal content), then reuses it
for the worker's final user message so ``ON CONFLICT (message_id) DO
NOTHING`` suppresses a duplicate request row and the new response becomes
a sibling under the original request.

Run with:
    make dev && make port-forward
    uv run pytest \
        packages/tests/integration/components/entmoot/test_regenerate_request.py -v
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

SKIP_LLM = os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes")

REGEN_PROMPT = "Reply with the single word: pineapple"


def _agent_submission(
    content: str,
    session_id: str | None = None,
    regenerate_request_id: str | None = None,
) -> dict:
    """Build a builtin-chat execution submission body."""
    params: dict = {
        "type": "agent",
        "agent_id": "chat",
        "messages": [{"role": "user", "content": content}],
    }
    if session_id is not None:
        params["session_id"] = session_id
    if regenerate_request_id is not None:
        params["regenerate_request_id"] = regenerate_request_id
    return {"params": params}


async def _run_to_completion(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    body: dict,
) -> str:
    """Submit an execution, drain its SSE stream, and assert completion."""
    submit = await client.post(
        f"{entmoot_url}/executions",
        json=body,
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert submit.status_code == 202, (
        f"Submission failed: {submit.status_code} {submit.text}"
    )
    execution_id = submit.json()["execution_id"]

    end_status: str | None = None
    async with client.stream(
        "GET",
        f"{entmoot_url}/executions/{execution_id}/events",
        headers={"X-Fangorn-Workspace": workspace_id},
        timeout=180.0,
    ) as response:
        assert response.status_code == 200
        async for line in response.aiter_lines():
            if line.startswith("data:") and '"response_end"' in line:
                try:
                    end_status = json.loads(line[5:].strip()).get("status")
                except json.JSONDecodeError:
                    continue
                break
    assert end_status == "completed", f"Execution {execution_id} ended {end_status!r}"
    return execution_id


async def _get_chat_messages(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    chat_id: str,
    min_messages: int = 1,
) -> list[dict]:
    """Fetch persisted chat messages, waiting briefly for the async flush."""
    messages: list[dict] = []
    for _ in range(10):
        response = await client.get(
            f"{entmoot_url}/chat/{chat_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200, response.text
        messages = response.json()["messages"]
        if len(messages) >= min_messages:
            return messages
        await asyncio.sleep(0.5)
    return messages


class TestRegenerateValidation:
    """Scoped validation rejects IDs the caller does not own (no LLM needed)."""

    @pytest.mark.failure_mode
    async def test_regenerate_without_session_id_returns_422(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """regenerate_request_id requires a session_id to scope the lookup."""
        response = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json=_agent_submission(
                REGEN_PROMPT,
                regenerate_request_id="some-request-id",
            ),
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 422, (
            f"Expected 422, got {response.status_code}: {response.text}"
        )
        assert "session_id" in response.json()["detail"]

    @pytest.mark.failure_mode
    async def test_regenerate_nonexistent_request_id_returns_422(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """An unknown request ID is rejected before any job is enqueued."""
        response = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json=_agent_submission(
                REGEN_PROMPT,
                session_id=f"trm-{unique_id}",
                regenerate_request_id="nonexistent-request-xyz",
            ),
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 422, (
            f"Expected 422, got {response.status_code}: {response.text}"
        )
        assert "does not reference a request message" in (response.json()["detail"])


class TestRegenerateFlow:
    """Full regenerate lifecycle against persisted chat state."""

    @pytest.mark.llm
    @pytest.mark.slow
    @pytest.mark.timeout(420)
    @pytest.mark.skipif(SKIP_LLM, reason="LLM tests disabled")
    async def test_regenerate_creates_sibling_response_without_duplicate_request(
        self,
        authenticated_client: httpx.AsyncClient,
        ws2_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        ws2_workspace_id: str,
        unique_id: str,
    ) -> None:
        """Regenerate reuses the request row and adds one response sibling.

        One LLM conversation, asserted end to end:
        1. A first turn persists exactly one request and one response.
        2. Regenerating with the request's real ID completes and persists
           ONE new response — parented to the ORIGINAL request — while the
           request row is not duplicated (idempotent by message_id).
        3. The same valid ID is rejected when submitted against a different
           chat (cross-chat) and by a different workspace/principal
           (cross-workspace), both before any job is enqueued.
        """
        # chat_id is a sessions.chat_id primary key, so the test IDs stay
        # within its width (STORABLE_ID_MAX_LENGTH, 64).
        chat_id = f"tr-{unique_id}"

        # --- 1. First turn: establish the original request ---
        await _run_to_completion(
            authenticated_client,
            entmoot_url,
            workspace_id,
            _agent_submission(REGEN_PROMPT, session_id=chat_id),
        )
        messages = await _get_chat_messages(
            authenticated_client,
            entmoot_url,
            workspace_id,
            chat_id,
            min_messages=2,
        )
        requests = [m for m in messages if m["kind"] == "request"]
        responses = [m for m in messages if m["kind"] == "response"]
        assert len(requests) == 1, (
            f"First turn should persist one request, got {len(requests)}"
        )
        assert len(responses) == 1, (
            f"First turn should persist one response, got {len(responses)}"
        )
        request_id = requests[0]["message_id"]

        # --- 3a. Cross-chat rejection (validated before enqueue) ---
        cross_chat = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json=_agent_submission(
                REGEN_PROMPT,
                session_id=f"oc-{unique_id}",
                regenerate_request_id=request_id,
            ),
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert cross_chat.status_code == 422, (
            f"Cross-chat regenerate must be rejected, got "
            f"{cross_chat.status_code}: {cross_chat.text}"
        )
        assert "does not reference a request message" in (cross_chat.json()["detail"])

        # --- 3b. Cross-workspace/principal rejection ---
        cross_ws = await ws2_client.post(
            f"{entmoot_url}/executions",
            json=_agent_submission(
                REGEN_PROMPT,
                session_id=chat_id,
                regenerate_request_id=request_id,
            ),
            headers={"X-Fangorn-Workspace": ws2_workspace_id},
        )
        assert cross_ws.status_code == 422, (
            f"Cross-workspace regenerate must be rejected, got "
            f"{cross_ws.status_code}: {cross_ws.text}"
        )

        # --- 3c. Content-mismatch rejection ---
        mismatch = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json=_agent_submission(
                "A different terminal user message",
                session_id=chat_id,
                regenerate_request_id=request_id,
            ),
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert mismatch.status_code == 422, (
            f"Content-mismatched regenerate must be rejected, got "
            f"{mismatch.status_code}: {mismatch.text}"
        )
        assert "content does not match" in mismatch.json()["detail"]

        # --- 2. The real regenerate: same chat, same content, valid ID ---
        await _run_to_completion(
            authenticated_client,
            entmoot_url,
            workspace_id,
            _agent_submission(
                REGEN_PROMPT,
                session_id=chat_id,
                regenerate_request_id=request_id,
            ),
        )

        messages = await _get_chat_messages(
            authenticated_client,
            entmoot_url,
            workspace_id,
            chat_id,
            min_messages=3,
        )
        requests = [m for m in messages if m["kind"] == "request"]
        responses = [m for m in messages if m["kind"] == "response"]

        # No duplicate request row — the original ID was reused and the
        # insert deduplicated on message_id.
        assert len(requests) == 1, (
            f"Regenerate duplicated the request: "
            f"{[(m['message_id'], m['kind']) for m in messages]}"
        )
        assert requests[0]["message_id"] == request_id

        # Exactly one NEW response, and both responses are siblings under
        # the original request.
        assert len(responses) == 2, (
            f"Expected 2 responses (original + regenerated), got {len(responses)}"
        )
        for response_msg in responses:
            assert response_msg["parent_id"] == request_id, (
                f"Response {response_msg['message_id']} is parented to "
                f"{response_msg['parent_id']!r}, expected the original "
                f"request {request_id!r}"
            )
        assert responses[0]["message_id"] != responses[1]["message_id"]
