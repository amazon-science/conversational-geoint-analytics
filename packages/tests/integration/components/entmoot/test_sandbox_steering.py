"""A saved script's cell gets the sandbox the agent is taught.

Each script here is pure Python run through the real path: saved over REST, run
by the worker fleet, its status polled. Nothing reaches an external source, so
every outcome is deterministic. A script that should run asserts its own
expectations and completes; one that should be refused fails with the message
the agent reads.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/entmoot/test_sandbox_steering.py -v
"""

from __future__ import annotations

import json
from uuid import uuid4

import httpx
import pytest
from fixtures.scripts import (
    execute_script_rest,
    poll_execution_rest,
    run_script_rest,
    save_script_rest,
)

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.timeout(300),
    pytest.mark.usefixtures("require_entmoot", "require_xylem", "require_warden"),
]

DENIED_BUILTINS = ("open", "eval", "exec", "compile", "input", "breakpoint")
GUESSED_TOOL = "ListWorkspaceDataset"
CLOSEST_TOOL = "ListWorkspaceDatasets"
KNOWN_SERVER = "xylem-workspace"


async def _run(
    client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    auth_token: str,
    sweeper: list[str],
    code: str,
) -> dict:
    """Save ``code`` as a script, run it, and return its terminal status."""
    script = await save_script_rest(
        client,
        entmoot_url,
        workspace_id,
        auth_token,
        name=f"sandbox-steering-{uuid4().hex[:8]}",
        code=code,
    )
    sweeper.append(script["id"])
    return await run_script_rest(
        client, entmoot_url, workspace_id, auth_token, script["id"]
    )


class TestImportsBindWhatPythonBinds:
    async def test_an_aliased_dotted_import_binds_the_submodule(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        status = await _run(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_sweeper,
            "import shapely.geometry as g\n"
            "from shapely.geometry import Point\n"
            "assert g.Point is Point\n"
            "assert Point(1, 2).x == 1.0\n",
        )

        assert status["status"] == "completed", status

    async def test_a_dotted_import_leaves_the_package_bound(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        status = await _run(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_sweeper,
            "import shapely.geometry\n"
            "assert shapely.__name__ == 'shapely', shapely.__name__\n"
            "assert shapely.geometry.Point(1, 2).y == 2.0\n",
        )

        assert status["status"] == "completed", status

    async def test_an_sdk_namespace_imports_as_the_object_in_scope(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        status = await _run(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_sweeper,
            "in_scope = data\n"
            "import data\n"
            "import data as d\n"
            "from data import sources\n"
            "assert data is in_scope and d is in_scope\n"
            "assert sources is in_scope.sources\n",
        )

        assert status["status"] == "completed", status

    async def test_a_dotted_import_under_an_sdk_namespace_names_the_attribute(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        status = await _run(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_sweeper,
            "import data.sources\n",
        )

        assert status["status"] == "failed", status
        assert "'sources' is an attribute of it, not a module" in status["error"]


class TestACellHasNoFileOrEvalBuiltins:
    @pytest.mark.parametrize("name", DENIED_BUILTINS)
    async def test_the_builtin_is_undefined(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
        name: str,
    ) -> None:
        status = await _run(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_sweeper,
            f"{name}\n",
        )

        assert status["status"] == "failed", status
        assert f"name '{name}' is not defined" in status["error"]


class TestAGuessedToolNameIsAnsweredWithTheServersTools:
    async def test_the_error_lists_the_closest_real_tools(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
        script_sweeper: list[str],
    ) -> None:
        status = await _run(
            authenticated_client,
            entmoot_url,
            workspace_id,
            auth_token,
            script_sweeper,
            f"tools.call('{KNOWN_SERVER}_{GUESSED_TOOL}')\n",
        )

        hint = (
            f"Server '{KNOWN_SERVER}' has no tool '{GUESSED_TOOL}'. Its tools closest "
            f"to that name:\n  - {KNOWN_SERVER}_{CLOSEST_TOOL}\n"
        )
        assert status["status"] == "failed", status
        assert hint in status["error"]


class TestARunWhoseScriptIsGone:
    async def test_it_fails_with_an_error_event_before_its_end(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        missing = f"script-{uuid4().hex}"
        execution_id = await execute_script_rest(
            authenticated_client, entmoot_url, workspace_id, auth_token, missing
        )
        status = await poll_execution_rest(
            authenticated_client, entmoot_url, workspace_id, auth_token, execution_id
        )
        events = await authenticated_client.get(
            f"{entmoot_url}/executions/{execution_id}/events",
            params={"format": "json"},
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert status["status"] == "failed", status
        assert events.status_code == 200, events.text
        kinds = [
            (event["type"], event.get("message") or event.get("status"))
            for event in map(_parsed, events.json())
            if event["type"] in ("error", "response_end")
        ]
        assert kinds == [
            ("error", f"Script {missing} not found"),
            ("response_end", "failed"),
        ]


def _parsed(raw: str | dict) -> dict:
    return json.loads(raw) if isinstance(raw, str) else raw
