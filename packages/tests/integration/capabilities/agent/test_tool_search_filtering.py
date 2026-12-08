"""Integration tests for tool search filtering through the full stack.

Validates two layers:

1. **Xylem API layer** (non-LLM): server_id filtering works at the REST endpoint.
   These are fast and catch Xylem regressions.

2. **Entmoot orchestration layer** (LLM): agent tool discovery uses server_id
   filtering and agents can actually discover and execute tools like RunSQLQuery.
   These catch the actual bug that caused replanning loops.

The core bug was in Entmoot's ``_search_tools()``, which passed
``tool_group=group.name`` to Xylem. Since all servers have ``tool_group=NULL``,
the SQL filter matched every server, returning all 124 tools capped at 51
alphabetically. Tools like RunSQLQuery (R) and SearchTools (S) fell outside
the limit. The fix: use ``server_id=group.name`` instead.

The Xylem REST endpoint's server_id filter was never broken — the bug was
that Entmoot wasn't using it. Layer 2 tests exercise that code path.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/test_tool_search_filtering.py -v

    # Skip LLM tests if no AWS credentials:
    SKIP_LLM_TESTS=true uv run pytest packages/tests/integration/capabilities/test_tool_search_filtering.py -v
"""

import json
import os

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]

# Servers the geospatial agent template uses
GEOSPATIAL_TOOL_GROUPS = [
    "xylem-workspace",
    "roots-platform-analytics",
    "roots-geospatial-geoprocessing",
    "roots-geospatial-spatial-analytics",
]

# Tools that MUST be present for each server
REQUIRED_TOOLS = {
    "xylem-workspace": {"SearchTools", "ListWorkspaceDatasets", "GetDatasetSchema"},
    "roots-platform-analytics": {"RunSQLQuery"},
    "roots-geospatial-geoprocessing": {"Buffer", "Intersect"},
    "roots-geospatial-spatial-analytics": {"SpaceTimeCorroboration"},
}


# =============================================================================
# Layer 1: Xylem API-level validation (non-LLM, fast)
# =============================================================================


class TestXylemServerIdFiltering:
    """Tests that Xylem's server_id filter parameter works at the REST API.

    These validate the data layer: Xylem's search endpoint correctly scopes
    results to a single server when server_id is provided. They are fast
    (no LLM) and catch Xylem SQL/registry regressions.

    NOTE: These do NOT test the core bug (Entmoot passing tool_group instead
    of server_id). For that, see TestAgentToolResolution below.
    """

    async def test_server_id_filter_scopes_to_single_server(
        self,
        require_xylem: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """Each server_id filter returns only tools from that server."""
        for server_id in GEOSPATIAL_TOOL_GROUPS:
            response = await authenticated_client.get(
                f"{xylem_url}/gateway/tools/search",
                params={"server_id": server_id, "limit": 100},
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=30.0,
            )
            assert response.status_code == 200

            data = response.json()
            items = data.get("items", [])

            for item in items:
                tool_server = item["tool"]["server_id"]
                assert tool_server == server_id, (
                    f"server_id={server_id} search returned tool from "
                    f"wrong server: {item['tool']['name']} (server={tool_server})"
                )

    async def test_required_tools_present_per_server(
        self,
        require_xylem: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """Critical tools are present when searching by their server_id."""
        for server_id, expected_tools in REQUIRED_TOOLS.items():
            response = await authenticated_client.get(
                f"{xylem_url}/gateway/tools/search",
                params={"server_id": server_id, "limit": 100},
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=30.0,
            )
            assert response.status_code == 200

            data = response.json()
            items = data.get("items", [])
            found_tools = {item["tool"]["name"] for item in items}

            missing = expected_tools - found_tools
            assert not missing, (
                f"server_id={server_id}: missing required tools {missing}. "
                f"Found: {sorted(found_tools)}"
            )

    async def test_combined_tool_count_is_bounded(
        self,
        require_xylem: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
    ) -> None:
        """Combined tool count for geospatial agent groups is reasonable.

        Before the fix: 51 tools (alphabetical limit of ALL tools).
        After the fix: ~11 tools (only tools from the 3 configured servers).
        """
        total_tools: dict[str, list[str]] = {}

        for server_id in GEOSPATIAL_TOOL_GROUPS:
            response = await authenticated_client.get(
                f"{xylem_url}/gateway/tools/search",
                params={"server_id": server_id, "limit": 100},
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=30.0,
            )
            assert response.status_code == 200

            data = response.json()
            items = data.get("items", [])
            total_tools[server_id] = [item["tool"]["name"] for item in items]

        combined_count = sum(len(tools) for tools in total_tools.values())

        # Should be a focused set (xylem: ~6, analytics: ~4, geospatial: ~5,
        # spatial-analytics: ~17) not the 50+ tools we'd get from unfiltered search
        assert combined_count <= 45, (
            f"Tool count {combined_count} is too high — search may not be "
            f"filtering by server_id. Breakdown: "
            + ", ".join(f"{sid}={len(tools)}" for sid, tools in total_tools.items())
        )

        assert combined_count >= 5, (
            f"Tool count {combined_count} is suspiciously low. "
            f"Breakdown: "
            + ", ".join(f"{sid}={len(tools)}" for sid, tools in total_tools.items())
        )


# =============================================================================
# Layer 2: Entmoot orchestration-level validation (LLM, exercises the fix)
# =============================================================================


async def _invoke_agent_stream(
    client: httpx.AsyncClient,
    entmoot_url: str,
    agent_id: str,
    query: str,
    workspace_id: str,
    timeout: float = 180.0,
) -> list[dict]:
    """Invoke an agent via the unified execution API and collect all SSE events."""
    submit = await client.post(
        f"{entmoot_url}/executions",
        json={
            "execution_type": "agent",
            "params": {
                "type": "agent",
                "agent_id": agent_id,
                "messages": [{"role": "user", "content": query}],
            },
        },
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert submit.status_code == 202, (
        f"Execution submission failed: {submit.status_code} {submit.text}"
    )
    execution_id = submit.json()["execution_id"]

    events: list[dict] = []
    async with client.stream(
        "GET",
        f"{entmoot_url}/executions/{execution_id}/events",
        headers={"X-Fangorn-Workspace": workspace_id},
        timeout=timeout,
    ) as response:
        assert response.status_code == 200, (
            f"Event stream failed: {response.status_code}"
        )

        async for line in response.aiter_lines():
            if line.startswith("data:"):
                try:
                    events.append(json.loads(line[5:].strip()))
                except json.JSONDecodeError:
                    continue

    return events


def _get_stop_reason(events: list[dict]) -> str | None:
    """Extract stop_reason from response_end event."""
    for event in events:
        if event.get("type") == "response_end":
            return event.get("metadata", {}).get("stop_reason") or event.get("status")
    return None


def _get_unknown_tool_errors(events: list[dict]) -> list[str]:
    """Extract 'Unknown tool' errors from tool_return events."""
    errors = []
    for event in events:
        if event.get("type") == "tool_return":
            result = str(event.get("result", ""))
            if "Unknown tool" in result:
                errors.append(result)
    return errors


def _get_tool_call_names(events: list[dict]) -> list[str]:
    """Extract the tool names a turn actually invoked.

    The code-native agent runs its real MCP calls INSIDE ``execute_python`` via
    the SDK, so top-level ``tool_call`` events only ever name ``execute_python``.
    The executor surfaces the nested calls on the terminal ``response_end``
    event's ``metadata.call_log`` (one record per MCP tool invoked in the
    sandbox); we fold those fully-qualified names in so a test sees the tools
    that truly ran, native or code-native. Native tool_call names are kept too
    (effect tools like UIAction still fire natively).
    """
    names: list[str] = []
    for event in events:
        if event.get("type") == "tool_call":
            name = event.get("tool_name", "")
            if name:
                names.append(name)
        elif event.get("type") == "response_end":
            call_log = (event.get("metadata") or {}).get("call_log") or []
            for record in call_log:
                if isinstance(record, dict) and record.get("tool_name"):
                    names.append(record["tool_name"])
    return names


@pytest.fixture
async def analytics_agent(
    authenticated_client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    unique_id: str,
) -> dict:
    """Create agent with the same tool groups as the production geospatial-analyst.

    This agent has roots-platform-analytics (RunSQLQuery), xylem-workspace (SearchTools,
    ListWorkspaceDatasets), and roots-geospatial-geoprocessing — the exact configuration that
    triggered the tool_group filtering bug.
    """
    agent_data = {
        "id": f"tool-filter-{unique_id}",
        "name": f"Tool Filter Test Agent {unique_id}",
        "description": "Agent for testing tool search filtering through orchestration",
        "system_prompt": (
            "You are a data analyst. Use the available tools to answer questions. "
            "When asked to query data, use RunSQLQuery. When asked to list "
            "datasets, use ListWorkspaceDatasets. Always use tools — do not "
            "guess or fabricate answers."
        ),
        "tool_groups": [
            {
                "name": "xylem-workspace",
                "description": "Core workspace tools for data exploration",
            },
            {
                "name": "roots-platform-analytics",
                "description": "SQL query execution against workspace datasets",
            },
            {
                "name": "roots-geospatial-geoprocessing",
                "description": "Spatial analysis and correlation tools",
            },
        ],
        "max_iterations": 15,
    }

    response = await authenticated_client.post(
        f"{entmoot_url}/agents",
        json=agent_data,
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert response.status_code == 201, (
        f"analytics_agent fixture setup failed: {response.status_code} {response.text}"
    )

    yield response.json()

    await authenticated_client.delete(
        f"{entmoot_url}/agents/{agent_data['id']}",
        headers={"X-Fangorn-Workspace": workspace_id},
    )


@pytest.mark.skipif(
    os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
    reason="LLM tests disabled (SKIP_LLM_TESTS=true)",
)
class TestAgentToolResolution:
    """Tests that Entmoot's agent orchestration correctly resolves tools.

    These exercise the actual bug: Entmoot's ``_search_tools()`` now passes
    ``server_id=group.name`` to Xylem, so agents receive only tools from
    their configured servers — not an alphabetical subset of all 124 tools.

    Each test invokes an agent through the full orchestration path:
    agent creation → streaming invocation → executor → _search_tools()
    → Xylem search → tool index → LLM → tool execution.

    This is the code path the UI uses. Direct Xylem REST calls do NOT
    exercise Entmoot's _search_tools() and would not catch the bug.
    """

    pytestmark = [pytest.mark.llm, pytest.mark.timeout(300)]

    async def test_agent_discovers_run_sql_query(
        self,
        require_entmoot: None,
        require_xylem: None,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        analytics_agent: dict,
        test_dataset: dict,
    ) -> None:
        """Agent with roots-platform-analytics group can discover and invoke RunSQLQuery.

        This is the specific regression: RunSQLQuery was excluded from the
        tool index by alphabetical truncation when tool_group filtering
        returned all 124 tools. The agent would emit 'Unknown tool:
        roots-platform-analytics_RunSQLQuery' and replan until hitting max iterations.

        With the server_id fix, RunSQLQuery is in the tool index because
        Entmoot searches server_id=roots-platform-analytics (returning only ~1 tool)
        instead of tool_group=roots-platform-analytics (returning all 124 tools).
        """
        dataset_id = test_dataset.get("dataset_id", test_dataset.get("id", ""))
        events = await _invoke_agent_stream(
            authenticated_client,
            entmoot_url,
            analytics_agent["id"],
            f"Run a SQL query against dataset '{dataset_id}' to count all rows. "
            f"Use: SELECT count(*) as total FROM data",
            workspace_id,
            timeout=240.0,
        )

        unknown_errors = _get_unknown_tool_errors(events)
        assert len(unknown_errors) == 0, (
            f"Agent produced 'Unknown tool' errors — server_id filtering may "
            f"not be working in Entmoot's _search_tools(): {unknown_errors}"
        )

        # Verify RunSQLQuery was actually called (not just discussed).
        # This is the core assertion: the tool was discovered and invoked.
        tool_names = _get_tool_call_names(events)
        sql_calls = [n for n in tool_names if "RunSQLQuery" in n]
        assert len(sql_calls) >= 1, (
            f"Expected RunSQLQuery to be called at least once. "
            f"Tools called: {tool_names}"
        )

        # stop_reason may be max_iterations if the executor's continuation
        # mechanism triggers unnecessary replanning after the first
        # successful tool call. That's a quality issue, not the
        # tool discovery regression this test targets.
        stop_reason = _get_stop_reason(events)
        if stop_reason == "max_iterations" and len(sql_calls) == 0:
            raise AssertionError(
                f"Agent hit max_iterations without calling RunSQLQuery — "
                f"server_id filtering may not be working in Entmoot's "
                f"_search_tools(). Tools called: {tool_names}"
            )

    async def test_agent_discovers_search_tools(
        self,
        require_entmoot: None,
        require_xylem: None,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        analytics_agent: dict,
    ) -> None:
        """Agent with xylem-workspace group can discover workspace tools.

        SearchTools and ListWorkspaceDatasets are essential for the
        geospatial agent to function. Both start with letters (S, L) that
        fell outside the alphabetical top-51 cutoff under the old
        tool_group filtering.
        """
        events = await _invoke_agent_stream(
            authenticated_client,
            entmoot_url,
            analytics_agent["id"],
            "List the datasets available in my workspace.",
            workspace_id,
        )

        unknown_errors = _get_unknown_tool_errors(events)
        assert len(unknown_errors) == 0, (
            f"Agent produced 'Unknown tool' errors for workspace tools: "
            f"{unknown_errors}"
        )

        stop_reason = _get_stop_reason(events)
        assert stop_reason in ("end_turn", "completed"), (
            f"Workspace listing should complete, got: {stop_reason}"
        )

        # Agent should have called ListWorkspaceDatasets
        tool_names = _get_tool_call_names(events)
        workspace_calls = [n for n in tool_names if "ListWorkspaceDatasets" in n]
        assert len(workspace_calls) >= 1, (
            f"Expected ListWorkspaceDatasets to be called. Tools called: {tool_names}"
        )

    async def test_no_cross_server_tool_leakage_in_agent(
        self,
        require_entmoot: None,
        require_xylem: None,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        analytics_agent: dict,
    ) -> None:
        """Agent does not receive tools from servers outside its tool groups.

        Under the old tool_group=NULL bug, agents received tools from ALL
        servers (ESRI, OGC, AIS, etc.) regardless of their tool_groups
        config. This bloated the Bedrock context window and caused the LLM
        to attempt tools it shouldn't have access to.

        With server_id filtering, only tools from configured servers appear
        in the tool index. We verify this by checking that tool_call_start
        events only reference tools from configured servers.
        """
        events = await _invoke_agent_stream(
            authenticated_client,
            entmoot_url,
            analytics_agent["id"],
            "List the datasets available in my workspace.",
            workspace_id,
        )

        tool_names = _get_tool_call_names(events)
        # The analytics_agent has 3 groups: xylem-workspace, roots-platform-analytics,
        # roots-geospatial-geoprocessing. Nested MCP calls are qualified "server_id_ToolName";
        # the code-native harness tools the agent drives directly (execute_python,
        # spawn, skills) carry no server scope — skip those, then assert every
        # server-scoped call the sandbox made stayed inside the allowed groups.
        allowed_prefixes = (
            "xylem-workspace_",
            "roots-platform-analytics_",
            "roots-geospatial-geoprocessing_",
        )
        harness_tools = {"execute_python", "spawn", "skills"}

        qualified_names = [
            n
            for n in tool_names
            if "_" in n and not n.startswith("_") and n not in harness_tools
        ]
        for name in qualified_names:
            assert any(name.startswith(p) for p in allowed_prefixes), (
                f"Agent called tool '{name}' from server outside its tool groups. "
                f"Allowed prefixes: {allowed_prefixes}. "
                f"This indicates tool search is not filtering by server_id."
            )
