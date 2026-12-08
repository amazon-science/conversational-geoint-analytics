"""Integration test: a spawned worker hands the dataset it saved back to the lead.

The unit tests build the gateway receipt by hand; this one checks that a real
xylem save, made inside a real worker sandbox, comes back in the lead's spawn
result as a reference whose id resolves in the workspace.

Run with:
    make dev && make port-forward
    uv run pytest \
        packages/tests/integration/components/entmoot/test_spawn_dataset_handback.py -v
"""

import json
import os

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
]

SKIP_LLM = os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes")


def _spawn_prompt(title: str) -> str:
    return (
        "Call your spawn tool exactly once with a single task: role 'maker', "
        "goal 'In execute_python, run exactly this and nothing else: "
        "import pandas as pd; "
        'workspace.save(pd.DataFrame({"airport": ["AAA", "BBB"], '
        f'"dist_m": [1.0, 2.0]}}), "{title}"). Then reply done.\' '
        "After spawn returns, reply with the id of the dataset the worker made. "
        "Do not skip the spawn call and do not save the dataset yourself."
    )


async def _run_spawning_chat(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    session_id: str,
    prompt: str,
) -> list[dict]:
    """Submit a chat turn and return its live SSE events once it ends."""
    submit = await client.post(
        f"{entmoot_url}/executions",
        json={
            "params": {
                "type": "agent",
                "agent_id": "chat",
                "messages": [{"role": "user", "content": prompt}],
                "session_id": session_id,
            },
        },
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert submit.status_code == 202, (
        f"Submission failed: {submit.status_code} {submit.text}"
    )
    execution_id = submit.json()["execution_id"]

    events: list[dict] = []
    async with client.stream(
        "GET",
        f"{entmoot_url}/executions/{execution_id}/events",
        headers={"X-Fangorn-Workspace": workspace_id},
        timeout=280.0,
    ) as response:
        assert response.status_code == 200
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            try:
                event = json.loads(line[5:].strip())
            except json.JSONDecodeError:
                continue
            events.append(event)
            if event.get("type") == "response_end":
                break

    end = next((e for e in events if e.get("type") == "response_end"), None)
    assert end is not None, "Execution did not complete"
    assert end["status"] == "completed", (
        f"Execution ended {end['status']!r}: {end.get('metadata')}"
    )
    return events


def _spawn_result(events: list[dict]) -> dict:
    """The lead's spawn tool result, parsed."""
    returns = [
        e
        for e in events
        if e.get("type") == "tool_return"
        and e.get("tool_name") == "spawn"
        and not e.get("source_id")
    ]
    assert returns, "The lead never got a spawn result — the agent did not spawn"
    return json.loads(returns[-1]["result"])


class TestSpawnDatasetHandback:
    """The dataset a worker saves reaches the lead by id."""

    @pytest.mark.llm
    @pytest.mark.slow
    @pytest.mark.timeout(360)
    @pytest.mark.skipif(SKIP_LLM, reason="LLM tests disabled")
    async def test_a_saved_dataset_comes_back_as_a_resolvable_reference(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        xylem_url: str,
        isolated_workspace_id: str,
        unique_id: str,
    ) -> None:
        title = f"handback-{unique_id}"
        events = await _run_spawning_chat(
            authenticated_client,
            entmoot_url,
            isolated_workspace_id,
            # sessions.chat_id is VARCHAR(21) — keep the ID nanoid-sized.
            f"tsh-{unique_id}"[:21],
            _spawn_prompt(title),
        )

        [worker] = _spawn_result(events)["workers"]
        assert worker["status"] == "completed", worker
        matching = [d for d in worker["datasets"] if title in d]
        assert matching, f"Saved dataset not handed back: {worker['datasets']}"
        described = matching[0]
        dataset_id = described[1 : described.index("]")]
        assert "airport" in described and "dist_m" in described, described

        found = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": isolated_workspace_id},
        )
        assert found.status_code == 200, (
            f"Handed-back id {dataset_id} does not resolve: {found.status_code}"
        )
