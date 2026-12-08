"""A chat agent extracts an uploaded document with ``documents.analyze``.

The SDK verb hands ``AnalyzeDocument`` the document's ref and names the chunk
dataset; it is chat-only, so no script or unit test reaches the deployed
gateway and worker through it. The agent runs one directed call and the turn's
call log must show the extraction succeeded.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/agent/test_document_analysis.py -v
"""

import json
import os
import re
from typing import Any

import httpx
import pytest
from conftest import poll_for_dataset_completion

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.capability,
    pytest.mark.llm,
    pytest.mark.timeout(300),
    pytest.mark.usefixtures(
        "require_entmoot", "require_xylem", "require_roots_text_documents"
    ),
    pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled (SKIP_LLM_TESTS=true)",
    ),
]

_TOOL = "roots-text-documents_AnalyzeDocument"


async def _run_chat(
    client: httpx.AsyncClient, entmoot_url: str, workspace_id: str, prompt: str
) -> list[dict[str, Any]]:
    submit = await client.post(
        f"{entmoot_url}/executions",
        json={
            "execution_type": "agent",
            "params": {
                "type": "agent",
                "agent_id": "chat",
                "messages": [{"role": "user", "content": prompt}],
            },
        },
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert submit.status_code == 202, submit.text
    events: list[dict[str, Any]] = []
    async with client.stream(
        "GET",
        f"{entmoot_url}/executions/{submit.json()['execution_id']}/events",
        headers={"X-Fangorn-Workspace": workspace_id},
        timeout=240.0,
    ) as response:
        assert response.status_code == 200, response.status_code
        async for line in response.aiter_lines():
            if line.startswith("data:"):
                try:
                    events.append(json.loads(line[5:].strip()))
                except json.JSONDecodeError:
                    continue
    return events


def _calls(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        record
        for event in events
        if event.get("type") == "response_end"
        for record in (event.get("metadata") or {}).get("call_log") or []
        if isinstance(record, dict)
    ]


class TestAChatAgentExtractsADocument:
    async def test_documents_analyze_extracts_the_upload(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        xylem_url: str,
        workspace_id: str,
        uploaded_pdf: dict,
        tracked_datasets,
        unique_id: str,
    ) -> None:
        title = f"doc-analysis-{unique_id}"
        prompt = (
            "Run this Python once with execute_python and tell me how many "
            "rows it printed. Do not call any other tool.\n\n"
            f'chunks = documents.analyze("{uploaded_pdf["id"]}", title="{title}")\n'
            "print(chunks)"
        )

        events = await _run_chat(
            authenticated_client, entmoot_url, workspace_id, prompt
        )

        calls = [call for call in _calls(events) if call.get("tool_name") == _TOOL]
        for call in calls:
            if persisted := _dataset_id(call.get("result")):
                tracked_datasets.track(workspace_id, persisted)
        assert calls, f"documents.analyze never reached {_TOOL}: {_calls(events)}"
        assert not any(call.get("is_error") for call in calls), calls
        dataset_id = _dataset_id(calls[-1].get("result"))
        assert dataset_id, f"{_TOOL} returned no dataset: {calls[-1]}"
        _, found_location, _ = await poll_for_dataset_completion(
            authenticated_client, xylem_url, dataset_id, workspace_id, 20
        )
        assert found_location, f"{dataset_id} never registered in the catalogue"
        meta = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta.status_code == 200, meta.text
        assert meta.json()["title"] == title


def _dataset_id(result: Any) -> str | None:
    """The chunk dataset's id from the call record's serialised result."""
    if isinstance(result, dict):
        found = result.get("id") or (result.get("artifact") or {}).get("id")
        return found if isinstance(found, str) else None
    match = re.search(r'"id":\s*"([^"]+)"', str(result))
    return match.group(1) if match else None
