"""End-to-end tests for agent tool discovery capabilities.

Tests the complete agent workflow where tools are discovered dynamically
via search_tools and then executed. This exercises the full platform:
Entmoot → Xylem Gateway → MCP servers (roots-platform-analytics, etc.)

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/test_agent_tool_discovery.py -v
"""

import json
import os

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.capability,
    pytest.mark.llm,
    pytest.mark.timeout(300),
    pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled (SKIP_LLM_TESTS=true)",
    ),
]


def _invoked_tool_names(events: list[dict]) -> list[str]:
    """Every tool the turn invoked — native AND code-native.

    The chat agent runs its real MCP calls inside ``execute_python`` via the
    SDK, so top-level ``tool_call`` events only name ``execute_python``. The
    executor surfaces the nested calls on the terminal ``response_end`` event's
    ``metadata.call_log``; fold those fully-qualified names in so the test sees
    the tools that truly ran regardless of the execution path.
    """
    names: list[str] = []
    for event in events:
        if event.get("type") == "tool_call" and event.get("tool_name"):
            names.append(event["tool_name"])
        elif event.get("type") == "response_end":
            for record in (event.get("metadata") or {}).get("call_log") or []:
                if isinstance(record, dict) and record.get("tool_name"):
                    names.append(record["tool_name"])
    return names


def _call_log_blob(events: list[dict]) -> str:
    """Lower-cased JSON of the nested call log — the code-native equivalent of
    the tool-return payloads, for asserting what data/tools a turn surfaced."""
    for event in events:
        if event.get("type") == "response_end":
            call_log = (event.get("metadata") or {}).get("call_log") or []
            return json.dumps(call_log).lower()
    return ""


@pytest.fixture
async def minimal_agent(
    authenticated_client: httpx.AsyncClient,
    entmoot_url: str,
    workspace_id: str,
    unique_id: str,
) -> dict:
    """Create agent with minimal tool groups to force dynamic discovery.

    This agent only has xylem-workspace tools. To use SQL queries or
    geospatial tools, it must discover them via search_tools first.
    """
    agent_data = {
        "id": f"discovery-test-{unique_id}",
        "name": f"Tool Discovery Test Agent {unique_id}",
        "description": "Agent for testing dynamic tool discovery",
        "system_prompt": (
            "You are a data analyst. You have access to workspace tools for "
            "listing datasets. If you need to run SQL queries or perform "
            "geospatial analysis, use search_tools to discover additional "
            "capabilities. Always use tools to gather data."
        ),
        "tool_groups": [
            {"name": "xylem-workspace", "description": "Workspace management tools"},
        ],
        "max_iterations": 15,
    }

    response = await authenticated_client.post(
        f"{entmoot_url}/agents",
        json=agent_data,
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert response.status_code == 201, (
        f"minimal_agent fixture setup failed: {response.status_code} {response.text}"
    )

    yield response.json()

    # Cleanup
    await authenticated_client.delete(
        f"{entmoot_url}/agents/{agent_data['id']}",
        headers={"X-Fangorn-Workspace": workspace_id},
    )


class TestAgentDynamicToolDiscovery:
    """Tests for agent discovering and using tools dynamically.

    These tests verify that agents can:
    1. Discover tools not in their initial tool groups via search_tools
    2. Successfully execute those dynamically discovered tools
    3. Use results from discovered tools in their responses
    """

    async def test_agent_discovers_and_executes_sql_tool(
        self,
        require_full_stack: None,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        xylem_url: str,
        workspace_id: str,
        minimal_agent: dict,
        unique_id: str,
    ) -> None:
        """Agent can query data using available workspace tools.

        This test validates that:
        1. Agent receives tool calls and executes them
        2. Agent completes successfully (end_turn or max_iterations)
        3. Tool events are emitted with proper structure

        Note: The specific tools the LLM chooses to use is non-deterministic.
        This test verifies the infrastructure works correctly regardless of
        which tools the LLM decides to call.
        """
        # Create a dataset for the agent to query
        dataset_id = f"discovery-sql-{unique_id}"
        dataset_data = {
            "dataset_id": dataset_id,
            "source": "capability-test",
            "title": "SQL Discovery Test",
            "data": [
                {"city": "Seattle", "population": 750000},
                {"city": "Portland", "population": 650000},
                {"city": "San Francisco", "population": 880000},
            ],
        }

        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json=dataset_data,
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert create_response.status_code in [201, 409], (
            f"Dataset creation failed: {create_response.text}"
        )

        try:
            events: list[dict] = []

            # Submit execution via unified API
            submit = await authenticated_client.post(
                f"{entmoot_url}/executions",
                json={
                    "execution_type": "agent",
                    "params": {
                        "type": "agent",
                        "agent_id": minimal_agent["id"],
                        "messages": [
                            {
                                "role": "user",
                                "content": (
                                    f"I have a dataset called '{dataset_id}' with city "
                                    "population data. List the datasets in my workspace "
                                    "and get the schema for this dataset."
                                ),
                            }
                        ],
                    },
                },
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert submit.status_code == 202, (
                f"Execution submission failed: {submit.status_code} {submit.text}"
            )
            execution_id = submit.json()["execution_id"]

            # Stream events
            async with authenticated_client.stream(
                "GET",
                f"{entmoot_url}/executions/{execution_id}/events",
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=180.0,
            ) as response:
                assert response.status_code == 200

                async for line in response.aiter_lines():
                    if line.startswith("data:"):
                        try:
                            event_data = json.loads(line[5:].strip())
                            events.append(event_data)
                        except json.JSONDecodeError:
                            continue

            # Analyze events to verify tool execution. The chat agent is
            # code-native: it drives one native ``execute_python`` tool and makes
            # the real MCP calls inside it, so we read the invoked tools from the
            # surfaced call log (native + nested), not just top-level events.
            tool_starts = [e for e in events if e.get("type") == "tool_call"]

            # Should have at least one tool call (execute_python at minimum).
            assert len(tool_starts) >= 1, (
                f"Expected at least one tool_call event, got: "
                f"{[e.get('type') for e in events]}"
            )

            # Verify tool_call has required fields
            for event in tool_starts:
                assert "tool_id" in event, "tool_call missing tool_id"
                assert "tool_name" in event, "tool_call missing tool_name"

            # The prompt explicitly asks to LIST datasets and GET THE SCHEMA for
            # this dataset. The agent has the xylem-workspace group, so it must
            # invoke those workspace tools — assert the RIGHT tools ran (nested in
            # the sandbox), not just "some tool ran".
            called = _invoked_tool_names(events)
            assert any("ListWorkspaceDatasets" in t for t in called), (
                f"Agent never listed datasets; called: {sorted(set(called))}"
            )
            assert any("GetDatasetSchema" in t for t in called), (
                f"Agent never fetched the dataset schema; called: {sorted(set(called))}"
            )

            # Assert the schema tool actually returned THIS dataset's data — the
            # id and its 'population' column must appear in a nested tool result.
            # This proves real data flowed back, not merely that a call was made.
            returns_blob = _call_log_blob(events)
            assert dataset_id.lower() in returns_blob, (
                f"Tool results never reference dataset {dataset_id} — the agent "
                f"did not actually read it."
            )
            assert "population" in returns_blob, (
                "Schema result does not mention the 'population' column — the "
                "dataset schema was not genuinely retrieved."
            )

            # Get final response
            complete_events = [e for e in events if e.get("type") == "response_end"]
            assert len(complete_events) == 1, "Expected response_end event"

            end = complete_events[0]
            stop_reason = end.get("metadata", {}).get("stop_reason") or end.get(
                "status"
            )

            # The agent must genuinely FINISH the turn — not exhaust its iteration
            # budget. ``max_iterations`` means it looped without completing, a
            # degraded outcome the old assertion silently accepted as success.
            assert stop_reason in ("end_turn", "completed"), (
                f"Agent did not complete its turn (stop_reason={stop_reason!r}). "
                f"'max_iterations' indicates the agent got stuck looping."
            )

        finally:
            # Cleanup dataset
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

    async def test_discovered_tool_results_available_to_agent(
        self,
        require_full_stack: None,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        minimal_agent: dict,
    ) -> None:
        """Results from dynamically discovered tools are available to the agent.

        Verifies that when an agent discovers and executes a tool, the results
        are properly stored and can be used in the agent's response.
        """
        events: list[dict] = []

        # Submit execution via unified API
        submit = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "execution_type": "agent",
                "params": {
                    "type": "agent",
                    "agent_id": minimal_agent["id"],
                    "messages": [
                        {
                            "role": "user",
                            "content": (
                                "Search for tools that can help with geospatial analysis "
                                "or ESRI services. List what tools you find."
                            ),
                        }
                    ],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert submit.status_code == 202, (
            f"Execution submission failed: {submit.status_code} {submit.text}"
        )
        execution_id = submit.json()["execution_id"]

        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=120.0,
        ) as response:
            assert response.status_code == 200

            async for line in response.aiter_lines():
                if line.startswith("data:"):
                    try:
                        event_data = json.loads(line[5:].strip())
                        events.append(event_data)
                    except json.JSONDecodeError:
                        continue

        # Should complete successfully
        complete_events = [e for e in events if e.get("type") == "response_end"]
        assert len(complete_events) == 1

        end = complete_events[0]
        stop_reason = end.get("metadata", {}).get("stop_reason") or end.get("status")

        # Genuine completion, not iteration-budget exhaustion.
        assert stop_reason in ("end_turn", "completed"), (
            f"Agent did not complete its turn (stop_reason={stop_reason!r}); "
            f"'max_iterations' indicates it looped without finishing."
        )

        # The prompt asks the agent to DISCOVER geospatial/ESRI tools. The
        # code-native agent does this by introspecting ``data.sources`` inside
        # ``execute_python`` (runtime discovery) — e.g. ``dir(data.sources)`` —
        # so the signal is in the execute_python code the agent ran and in the
        # surfaced call log, not a native ``enumerate_tools`` tool_call event.
        exec_code = " ".join(
            str((e.get("tool_args") or {}).get("code", "")).lower()
            for e in events
            if e.get("type") == "tool_call"
        )
        call_log_blob = _call_log_blob(events)
        assert "data.sources" in exec_code or any(
            marker in call_log_blob for marker in ("esri", "roots-", "geospatial")
        ), (
            "Agent never ran a tool-discovery step (data.sources introspection / "
            f"an external tool call). execute_python code seen: {exec_code[:400]}"
        )
        # The discovery must surface geospatial/ESRI-related tools the platform
        # actually exposes — check the agent's own answer + the call log, since
        # runtime discovery results land in the sandbox, not a tool_return event.
        end = complete_events[0]
        final_text = str(
            (end.get("metadata") or {}).get("output_text")
            or (end.get("metadata") or {}).get("content")
            or ""
        ).lower()
        haystack = final_text + " " + call_log_blob + " " + exec_code
        assert any(term in haystack for term in ("esri", "geospatial", "spatial")), (
            "Tool-search results mention no geospatial/ESRI tool despite those "
            f"servers being registered: {haystack[:300]}"
        )


class TestToolDiscoveryFailureModes:
    """Failure mode tests for tool discovery."""

    @pytest.mark.failure_mode
    async def test_agent_handles_no_matching_tools_gracefully(
        self,
        require_full_stack: None,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
        minimal_agent: dict,
    ) -> None:
        """Agent handles search_tools returning no matches gracefully.

        When searching for tools that don't exist, the agent should
        not crash and should provide a helpful response.
        """
        events: list[dict] = []

        submit = await authenticated_client.post(
            f"{entmoot_url}/executions",
            json={
                "execution_type": "agent",
                "params": {
                    "type": "agent",
                    "agent_id": minimal_agent["id"],
                    "messages": [
                        {
                            "role": "user",
                            "content": (
                                "Search for tools that can analyze quantum computing "
                                "algorithms and blockchain smart contracts."
                            ),
                        }
                    ],
                },
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert submit.status_code == 202, (
            f"Execution submission failed: {submit.status_code} {submit.text}"
        )
        execution_id = submit.json()["execution_id"]

        async with authenticated_client.stream(
            "GET",
            f"{entmoot_url}/executions/{execution_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=120.0,
        ) as response:
            assert response.status_code == 200

            async for line in response.aiter_lines():
                if line.startswith("data:"):
                    try:
                        event_data = json.loads(line[5:].strip())
                        events.append(event_data)
                    except json.JSONDecodeError:
                        continue

        # Should complete GRACEFULLY (not crash, not loop until the iteration
        # cap). A genuine graceful handling of "no tools match" ends the turn.
        complete_events = [e for e in events if e.get("type") == "response_end"]
        assert len(complete_events) == 1, (
            "Agent should complete even when no tools match search"
        )
        end = complete_events[0]
        stop_reason = end.get("metadata", {}).get("stop_reason") or end.get("status")
        assert stop_reason in ("end_turn", "completed"), (
            f"Agent did not gracefully finish when no tools matched "
            f"(stop_reason={stop_reason!r}); a crash or max_iterations loop is "
            f"not graceful handling."
        )
        # And it must not have emitted an error event.
        error_events = [e for e in events if e.get("type") == "error"]
        assert not error_events, (
            f"Agent emitted error events instead of handling gracefully: {error_events}"
        )
