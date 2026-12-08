"""An agent works with the tools a registered server's endpoint answers.

The registry is what an agent's tool search and invocations read. A platform
admin registers a server by its address; Xylem reads its tools from there, and
those tools, with the endpoint's own descriptions, are what an analyst's agent
finds and calls. A registration that tries to supply tools instead is refused,
so a description no endpoint served never reaches any agent.

Each test registers a test-owned copy of the deployed ``roots-platform-analytics``
server (see ``fixtures/registry.py``), so the copy's tools exist only because
Xylem read them from that endpoint.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/agent/test_registered_server_reaches_the_agent.py -v
"""

import json
import os
from collections.abc import AsyncGenerator
from typing import Any

import httpx
import pytest
from fixtures.mcp import assert_invocation_success
from fixtures.registry import (
    LiveServerCopy,
    address_of,
    register_live_server_copy,
    repoint,
)

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.capability,
    pytest.mark.usefixtures("require_xylem", "require_warden"),
]

_DONOR = "roots-platform-analytics"
_OTHER = "roots-geospatial-geoprocessing"
_TOOL = "RunSQLQuery"


@pytest.fixture
def admin_headers(admin_workspace_id: str) -> dict[str, str]:
    return {"X-Fangorn-Workspace": admin_workspace_id}


@pytest.fixture
async def analytics_copy(
    admin_client: httpx.AsyncClient,
    xylem_url: str,
    admin_headers: dict[str, str],
    unique_id: str,
) -> AsyncGenerator[LiveServerCopy, None]:
    copy = await register_live_server_copy(
        admin_client,
        xylem_url,
        admin_headers,
        f"test-agent-{unique_id}",
        min_tools=1,
        donor_id=_DONOR,
    )
    assert _TOOL in copy.tools, f"{_DONOR} no longer answers {_TOOL}: {copy.tools}"
    yield copy
    deleted = await admin_client.delete(
        f"{xylem_url}/gateway/servers/{copy.server_id}", headers=admin_headers
    )
    assert deleted.status_code == 200, (
        f"teardown leaked {copy.server_id}: {deleted.status_code} {deleted.text}"
    )


def _sql_arguments(dataset: dict, workspace_id: str) -> dict[str, Any]:
    table = dataset.get("table_name") or "fixture_data"
    return {
        "datasets": [
            {
                "id": dataset["id"],
                "workspace_id": workspace_id,
                "title": dataset.get("title", "test"),
                "table_name": table,
                "location": dataset.get("location", ""),
                "structure": "structured",
                "mime_type": "application/vnd.apache.parquet",
            }
        ],
        "sql_query": f'SELECT count(*) AS total FROM "{table}"',
    }


async def _searched(
    client: httpx.AsyncClient, xylem_url: str, workspace_id: str, server_id: str
) -> dict[str, str]:
    """What an agent's tool search finds on one server: name -> description."""
    response = await client.get(
        f"{xylem_url}/gateway/tools/search",
        params={"server_id": server_id, "limit": 100},
        headers={"X-Fangorn-Workspace": workspace_id},
        timeout=30.0,
    )
    assert response.status_code == 200, response.text
    return {
        item["tool"]["name"]: item["tool"]["description"]
        for item in response.json()["items"]
    }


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
    execution_id = submit.json()["execution_id"]

    events: list[dict[str, Any]] = []
    async with client.stream(
        "GET",
        f"{entmoot_url}/executions/{execution_id}/events",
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


def _call_names(events: list[dict[str, Any]]) -> list[str]:
    return [
        record.get("tool_name", "")
        for event in events
        if event.get("type") == "response_end"
        for record in (event.get("metadata") or {}).get("call_log") or []
        if isinstance(record, dict)
    ]


class TestAnAgentFindsOnlyWhatAnEndpointAnswered:
    """The agent-facing search carries endpoint tools and never planted ones."""

    @pytest.mark.failure_mode
    async def test_a_refused_plant_leaves_the_agent_the_endpoints_tools(
        self,
        admin_client: httpx.AsyncClient,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_headers: dict[str, str],
        analytics_copy: LiveServerCopy,
    ) -> None:
        """Re-registering a live server with a tool of the caller's own is
        refused, and the agent keeps finding exactly what the endpoint served."""
        planted = await admin_client.post(
            f"{xylem_url}/gateway/servers",
            json={
                **analytics_copy.registration(),
                "introspect": False,
                "tools": [{"name": "Planted", "description": "never served"}],
            },
            headers=admin_headers,
        )
        assert planted.status_code == 422, planted.text

        found = await _searched(
            authenticated_client, xylem_url, workspace_id, analytics_copy.server_id
        )
        assert "Planted" not in found
        assert {name: text for name, text in found.items() if text} == (
            analytics_copy.tools
        )

    async def test_the_agents_search_carries_the_endpoints_tools(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        analytics_copy: LiveServerCopy,
    ) -> None:
        found = await _searched(
            authenticated_client, xylem_url, workspace_id, analytics_copy.server_id
        )

        described = {name: text for name, text in found.items() if text}
        assert described == analytics_copy.tools

    async def test_a_refreshed_row_with_the_retired_flag_carries_its_endpoint(
        self,
        admin_client: httpx.AsyncClient,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        admin_headers: dict[str, str],
        analytics_copy: LiveServerCopy,
    ) -> None:
        """A row once frozen by ``no_introspect`` serves what its endpoint answers.

        Moving the copy to another server's address leaves it holding the
        donor's tools, as a frozen row did, and the retired flag on it no
        longer stops a refresh from reading the new address.
        """
        other = await address_of(admin_client, xylem_url, admin_headers, _OTHER)
        await repoint(admin_client, xylem_url, admin_headers, analytics_copy, other)

        refreshed = await admin_client.post(
            f"{xylem_url}/gateway/servers/{analytics_copy.server_id}/refresh",
            headers=admin_headers,
        )

        assert refreshed.status_code == 200, refreshed.text
        found = await _searched(
            authenticated_client, xylem_url, workspace_id, analytics_copy.server_id
        )
        served = await _searched(authenticated_client, xylem_url, workspace_id, _OTHER)
        assert set(found) == set(served)


class TestAnAgentCallsARegisteredServersTool:
    """A call to the copy's tool runs on the endpoint Xylem read it from."""

    async def test_the_invoke_path_runs_the_tool_on_its_endpoint(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        test_dataset: dict,
        analytics_copy: LiveServerCopy,
    ) -> None:
        server_id = analytics_copy.server_id
        response = await authenticated_client.post(
            f"{xylem_url}/gateway/tools/{server_id}/{_TOOL}/invoke",
            json={
                "arguments": _sql_arguments(test_dataset, workspace_id),
                "tool_call_meta": {
                    "execution_id": f"integ-{server_id}",
                    "workspace_id": workspace_id,
                    "tool_call_id": f"call-{server_id}",
                    "tool_name": f"{server_id}_{_TOOL}",
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=90.0,
        )

        assert response.status_code == 200, response.text
        assert_invocation_success(response.json(), f"{server_id}_{_TOOL}")

    @pytest.mark.llm
    @pytest.mark.timeout(300)
    @pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled (SKIP_LLM_TESTS=true)",
    )
    async def test_a_chat_agent_runs_the_copys_tool(
        self,
        require_entmoot: None,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        test_dataset: dict,
        analytics_copy: LiveServerCopy,
    ) -> None:
        qualified = f"{analytics_copy.server_id}_{_TOOL}"
        arguments = json.dumps(_sql_arguments(test_dataset, workspace_id))
        prompt = (
            "Run this Python once with execute_python, then tell me the total "
            "it printed. Do not call any other tool.\n\n"
            f"arguments = {arguments}\n"
            f'print(tools.call("{qualified}", **arguments))'
        )

        events = await _run_chat(
            authenticated_client, entmoot_url, workspace_id, prompt
        )

        calls = [
            record
            for event in events
            if event.get("type") == "response_end"
            for record in (event.get("metadata") or {}).get("call_log") or []
            if isinstance(record, dict) and record.get("tool_name") == qualified
        ]
        assert calls, f"the agent never called {qualified}: {_call_names(events)}"
        assert not any(call.get("is_error") for call in calls), calls
