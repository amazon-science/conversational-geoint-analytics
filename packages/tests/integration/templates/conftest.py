"""Fixtures for script (plans-as-code) integration tests.

The "model-template" concept is unified into scripts now: a template is
just a code script the executor runs deterministically. These fixtures persist a
flat script row (``POST /api/v1/scripts``) and drive it through the unified
execution API (``POST /executions`` with ``type=script``). No heartwood Plan
model, no S3/Arrow — a script is a flat row (metadata + Python ``code``).
"""

from __future__ import annotations

import asyncio
from uuid import uuid4

import httpx
import pytest

POLL_INTERVAL_S = 2
POLL_MAX_ITERATIONS = 60  # 2 min max for scripts (much faster than a build)

# A simple two-step computation as ONE code body: compute, verify, echo. Runs
# clean with no SDK namespaces, so it's deterministic and needs no external
# source — the flat-script analogue of the old 2-node Compute→Verify template.
# The trailing bare expression is the script's output.
_TEST_SCRIPT_CODE = (
    "result = 2 + 2\n"
    'print(f"result={result}")\n'
    "assert result == 4\n"
    'print("verified")\n'
    "result"
)

# A script that raises inside the sandbox (division by zero), so the run
# terminates ``failed`` with the real exception on the terminal event — the #372
# real-traceback contract.
_FAILING_SCRIPT_CODE = "x = 1\nprint(f'x={x}')\n1 / 0"


@pytest.fixture
def template_plan() -> dict:
    """A simple, known-good code script (id + code) for testing."""
    return {"id": f"script-integ-tmpl-{uuid4().hex}", "code": _TEST_SCRIPT_CODE}


@pytest.fixture
def failing_template_plan() -> dict:
    """A code script that raises on execution."""
    return {"id": f"script-integ-fail-{uuid4().hex}", "code": _FAILING_SCRIPT_CODE}


async def store_script(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    script: dict,
    auth_token: str = "",
) -> str:
    """Persist a flat script row in entmoot and return its id.

    A script is a flat row (metadata + Python ``code``) — no S3/Parquet write and
    no dataset registration. ``script`` is ``{"id", "code", ...}``; sdk_scopes
    defaults to empty (these trivial scripts touch no SDK namespaces).
    """
    headers = {"X-Fangorn-Workspace": workspace_id}
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"

    body = {
        "id": script["id"],
        "name": script.get("name", "integration-test-script"),
        "code": script["code"],
        "description": script.get("description", "A simple script for integ testing"),
        "params": script.get("params", {}),
        "sdk_scopes": script.get("sdk_scopes", []),
    }
    resp = await client.post(
        f"{entmoot_url}/scripts",
        headers=headers,
        json=body,
        timeout=30.0,
    )
    assert resp.status_code in (200, 201, 409), (
        f"Failed to persist script: {resp.status_code} {resp.text}"
    )
    return script["id"]


async def submit_script_execution(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    script_id: str,
    parameter_overrides: dict | None = None,
    auth_token: str = "",
) -> str:
    """Submit a script execution and return the execution_id."""
    headers = {"X-Fangorn-Workspace": workspace_id}
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"

    resp = await client.post(
        f"{entmoot_url}/executions",
        json={
            "params": {
                "type": "script",
                "script_id": script_id,
                "parameter_overrides": parameter_overrides or {},
            },
            "workspace_id": workspace_id,
        },
        headers=headers,
        timeout=30.0,
    )
    assert resp.status_code == 202, (
        f"Script submission failed: {resp.status_code} {resp.text}"
    )
    return resp.json()["execution_id"]


async def poll_until_terminal(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    execution_id: str,
    auth_token: str = "",
) -> dict:
    """Poll execution status until terminal. Returns final state dict."""
    headers = {"X-Fangorn-Workspace": workspace_id}
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"

    terminal = {"completed", "failed", "cancelled", "timed_out"}
    state: dict = {}

    for _ in range(POLL_MAX_ITERATIONS):
        await asyncio.sleep(POLL_INTERVAL_S)
        resp = await client.get(
            f"{entmoot_url}/executions/{execution_id}/status",
            headers=headers,
            timeout=10.0,
        )
        if resp.status_code == 200:
            state = resp.json()
            if state.get("status") in terminal:
                return state

    return state


async def fetch_events(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    execution_id: str,
    auth_token: str = "",
) -> list[dict]:
    """Fetch all events for an execution as JSON."""
    headers = {"X-Fangorn-Workspace": workspace_id}
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"

    resp = await client.get(
        f"{entmoot_url}/executions/{execution_id}/events",
        params={"format": "json"},
        headers=headers,
        timeout=30.0,
    )
    resp.raise_for_status()
    return resp.json()


@pytest.fixture
async def script_registry(authenticated_client, entmoot_url, workspace_id, auth_token):
    """Track scripts a test persists; delete them (flat-row delete) on teardown.

    Usage: ``script_registry.append(script_id)`` right after ``store_script``.
    Scripts left the dataset catalogue, so they're removed via the scripts
    endpoint. Best-effort — a mid-test failure still cleans up what it created.
    """
    created: list[str] = []
    yield created
    headers = {"X-Fangorn-Workspace": workspace_id}
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"
    for script_id in created:
        try:
            await authenticated_client.delete(
                f"{entmoot_url}/scripts/{script_id}", headers=headers, timeout=10.0
            )
        except Exception:
            pass
