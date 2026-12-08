"""The browser's map-state report against a live Entmoot and Valkey.

``PUT /executions/{id}/ui-state`` is how the browser tells the agent what its
maps show after applying a turn's UI actions; ``ui.state()`` reads it back. This
checks the route's contract on a real execution: accepted while the execution
runs, refused once it ended, and 404 for an unknown execution.

Run with:
    make dev && make port-forward
    uv run pytest \\
        packages/tests/integration/components/entmoot/test_ui_state_report.py -v
"""

import asyncio
import os
import time

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
]

SKIP_LLM = os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes")

TERMINAL_STATES = ("completed", "failed", "cancelled")
TERMINAL_DEADLINE_S = 30.0

_STATE = {
    "maps": [
        {
            "viewport_id": "vp-integration",
            "active": True,
            "center": [-77.0, 38.9],
            "zoom": 10,
            "layers": [{"dataset_id": "ds-integration", "feature_count": 3}],
        }
    ]
}


def _headers(workspace_id: str) -> dict[str, str]:
    return {"X-Fangorn-Workspace": workspace_id}


async def _wait_terminal(
    client: httpx.AsyncClient, entmoot_url: str, workspace_id: str, execution_id: str
) -> str:
    status = ""
    deadline = time.monotonic() + TERMINAL_DEADLINE_S
    while time.monotonic() < deadline:
        response = await client.get(
            f"{entmoot_url}/executions/{execution_id}/status",
            headers=_headers(workspace_id),
        )
        assert response.status_code == 200, response.text
        status = response.json()["status"]
        if status in TERMINAL_STATES:
            return status
        await asyncio.sleep(0.5)
    return status


class TestUIStateReport:
    """Marked ``llm``: the submitted turn may reach Bedrock before it is cancelled."""

    @pytest.mark.llm
    @pytest.mark.skipif(SKIP_LLM, reason="LLM tests disabled")
    async def test_report_is_accepted_while_running_and_refused_after(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        submit = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "params": {
                    "type": "agent",
                    "agent_id": "chat",
                    "messages": [
                        {"role": "user", "content": "Write a long essay on maps."}
                    ],
                    "ui_state": _STATE,
                }
            },
            headers=_headers(workspace_id),
        )
        assert submit.status_code == 202, submit.text
        execution_id = submit.json()["execution_id"]

        cancelled = False
        try:
            report = await authenticated_client.put(
                f"{entmoot_url}/executions/{execution_id}/ui-state",
                json={"applied_ui_actions": 1, "state": _STATE},
                headers=_headers(workspace_id),
            )
            assert report.status_code == 204, report.text

            cancel = await authenticated_client.post(
                f"{entmoot_url}/executions/{execution_id}/cancel",
                headers=_headers(workspace_id),
            )
            assert cancel.status_code == 200, cancel.text
            cancelled = True
            status = await _wait_terminal(
                authenticated_client, entmoot_url, workspace_id, execution_id
            )
            assert status in TERMINAL_STATES, f"never ended (last {status!r})"

            late = await authenticated_client.put(
                f"{entmoot_url}/executions/{execution_id}/ui-state",
                json={"applied_ui_actions": 2, "state": _STATE},
                headers=_headers(workspace_id),
            )
            assert late.status_code == 409, late.text
        finally:
            if not cancelled:
                # Never leave the long turn holding a worker; a 409 means it
                # already ended.
                await authenticated_client.post(
                    f"{entmoot_url}/executions/{execution_id}/cancel",
                    headers=_headers(workspace_id),
                )

    @pytest.mark.failure_mode
    async def test_unknown_execution_is_404(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        response = await authenticated_client.put(
            f"{entmoot_url}/executions/no-such-execution/ui-state",
            json={"applied_ui_actions": 0, "state": {"maps": []}},
            headers=_headers(workspace_id),
        )
        assert response.status_code == 404, response.text

    @pytest.mark.failure_mode
    async def test_malformed_report_is_422(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        response = await authenticated_client.put(
            f"{entmoot_url}/executions/no-such-execution/ui-state",
            json={"applied_ui_actions": -1, "state": {"maps": []}},
            headers=_headers(workspace_id),
        )
        assert response.status_code == 422, response.text
