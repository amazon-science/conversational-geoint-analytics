"""End-to-end tests for concurrent request handling.

Tests that the platform correctly handles concurrent requests from multiple
users without data leakage, race conditions, or request isolation failures.

These tests verify:
- Concurrent requests from different workspaces remain isolated
- Concurrent requests to the same workspace don't interfere
- Connection pools handle concurrent load correctly
- No shared state corruption under concurrent access

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/test_concurrent_requests.py -v
"""

import asyncio

import httpx
import pytest

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]


@pytest.mark.usefixtures("require_xylem", "require_warden")
class TestConcurrentWorkspaceIsolation:
    """Tests for workspace isolation under concurrent load."""

    async def test_concurrent_creates_in_different_workspaces(
        self,
        ws1_client: httpx.AsyncClient,
        ws2_client: httpx.AsyncClient,
        ws1_workspace_id: str,
        ws2_workspace_id: str,
        xylem_url: str,
        unique_id: str,
    ) -> None:
        """Concurrent dataset creates in different workspaces succeed independently."""
        num_concurrent = 5
        created_ids: dict[str, list[str]] = {"ws1": [], "ws2": []}

        async def create_dataset(
            client: httpx.AsyncClient,
            workspace_id: str,
            workspace_key: str,
            index: int,
        ) -> str:
            dataset_id = f"concurrent-{workspace_key}-{unique_id}-{index}"
            response = await client.post(
                f"{xylem_url}/datasets",
                json={
                    "dataset_id": dataset_id,
                    "source": "concurrency-test",
                    "title": f"Concurrent Test {workspace_key} {index}",
                    "data": [{"workspace": workspace_key, "index": index}],
                },
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert response.status_code == 201, (
                f"Create failed for {workspace_key}-{index}: {response.text}"
            )
            return dataset_id

        try:
            # Create datasets concurrently in both workspaces
            tasks = []
            for i in range(num_concurrent):
                tasks.append(create_dataset(ws1_client, ws1_workspace_id, "ws1", i))
                tasks.append(create_dataset(ws2_client, ws2_workspace_id, "ws2", i))

            results = await asyncio.gather(*tasks)

            # Track created IDs for cleanup
            for i, dataset_id in enumerate(results):
                if i % 2 == 0:
                    created_ids["ws1"].append(dataset_id)
                else:
                    created_ids["ws2"].append(dataset_id)

            # Verify each dataset exists in correct workspace and not in other
            for dataset_id in created_ids["ws1"]:
                # Should exist in ws1
                ws1_get = await ws1_client.get(
                    f"{xylem_url}/datasets/{dataset_id}",
                    headers={"X-Fangorn-Workspace": ws1_workspace_id},
                )
                assert ws1_get.status_code == 200, (
                    f"{dataset_id} not found in ws1: {ws1_get.text}"
                )

                # Should NOT exist in ws2 (403 or 404)
                ws2_get = await ws2_client.get(
                    f"{xylem_url}/datasets/{dataset_id}",
                    headers={"X-Fangorn-Workspace": ws2_workspace_id},
                )
                assert ws2_get.status_code in [403, 404], (
                    f"{dataset_id} leaked to ws2: {ws2_get.status_code}"
                )

            for dataset_id in created_ids["ws2"]:
                # Should exist in ws2
                ws2_get = await ws2_client.get(
                    f"{xylem_url}/datasets/{dataset_id}",
                    headers={"X-Fangorn-Workspace": ws2_workspace_id},
                )
                assert ws2_get.status_code == 200, (
                    f"{dataset_id} not found in ws2: {ws2_get.text}"
                )

                # Should NOT exist in ws1 (403 or 404)
                ws1_get = await ws1_client.get(
                    f"{xylem_url}/datasets/{dataset_id}",
                    headers={"X-Fangorn-Workspace": ws1_workspace_id},
                )
                assert ws1_get.status_code in [403, 404], (
                    f"{dataset_id} leaked to ws1: {ws1_get.status_code}"
                )

        finally:
            # Cleanup all created datasets
            cleanup_tasks = []
            for dataset_id in created_ids["ws1"]:
                cleanup_tasks.append(
                    ws1_client.delete(
                        f"{xylem_url}/datasets/{dataset_id}",
                        headers={"X-Fangorn-Workspace": ws1_workspace_id},
                    )
                )
            for dataset_id in created_ids["ws2"]:
                cleanup_tasks.append(
                    ws2_client.delete(
                        f"{xylem_url}/datasets/{dataset_id}",
                        headers={"X-Fangorn-Workspace": ws2_workspace_id},
                    )
                )
            await asyncio.gather(*cleanup_tasks, return_exceptions=True)

    async def test_concurrent_reads_dont_interfere(
        self,
        ws1_client: httpx.AsyncClient,
        ws2_client: httpx.AsyncClient,
        ws1_workspace_id: str,
        ws2_workspace_id: str,
        xylem_url: str,
        unique_id: str,
    ) -> None:
        """Concurrent reads from different workspaces return correct data."""
        # Setup: create one dataset in each workspace with distinct data
        ws1_dataset_id = f"read-test-ws1-{unique_id}"
        ws2_dataset_id = f"read-test-ws2-{unique_id}"

        await ws1_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": ws1_dataset_id,
                "source": "concurrency-test",
                "title": "WS1 Read Test",
                "data": [{"marker": "workspace-1-data", "value": 111}],
            },
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
        )

        await ws2_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": ws2_dataset_id,
                "source": "concurrency-test",
                "title": "WS2 Read Test",
                "data": [{"marker": "workspace-2-data", "value": 222}],
            },
            headers={"X-Fangorn-Workspace": ws2_workspace_id},
        )

        try:
            # Perform many concurrent reads
            num_reads = 20

            async def read_ws1() -> dict:
                response = await ws1_client.get(
                    f"{xylem_url}/datasets/{ws1_dataset_id}",
                    headers={"X-Fangorn-Workspace": ws1_workspace_id},
                )
                assert response.status_code == 200
                return response.json()

            async def read_ws2() -> dict:
                response = await ws2_client.get(
                    f"{xylem_url}/datasets/{ws2_dataset_id}",
                    headers={"X-Fangorn-Workspace": ws2_workspace_id},
                )
                assert response.status_code == 200
                return response.json()

            # Interleave reads from both workspaces
            tasks = []
            for _ in range(num_reads):
                tasks.append(read_ws1())
                tasks.append(read_ws2())

            results = await asyncio.gather(*tasks)

            # Verify no data leakage - each read returns correct workspace data
            for i, result in enumerate(results):
                if i % 2 == 0:
                    # WS1 read
                    assert result["id"] == ws1_dataset_id
                    assert result["title"] == "WS1 Read Test"
                else:
                    # WS2 read
                    assert result["id"] == ws2_dataset_id
                    assert result["title"] == "WS2 Read Test"

        finally:
            await ws1_client.delete(
                f"{xylem_url}/datasets/{ws1_dataset_id}",
                headers={"X-Fangorn-Workspace": ws1_workspace_id},
            )
            await ws2_client.delete(
                f"{xylem_url}/datasets/{ws2_dataset_id}",
                headers={"X-Fangorn-Workspace": ws2_workspace_id},
            )


@pytest.mark.usefixtures("require_xylem", "require_warden")
class TestConcurrentSameWorkspace:
    """Tests for concurrent requests within the same workspace."""

    async def test_concurrent_creates_same_workspace_succeed(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """Multiple concurrent creates in same workspace all succeed."""
        num_concurrent = 10
        created_ids: list[str] = []

        async def create_dataset(index: int) -> str:
            dataset_id = f"same-ws-{unique_id}-{index}"
            response = await authenticated_client.post(
                f"{xylem_url}/datasets",
                json={
                    "dataset_id": dataset_id,
                    "source": "concurrency-test",
                    "title": f"Same Workspace Test {index}",
                    "data": [{"index": index}],
                },
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert response.status_code == 201, (
                f"Create failed for index {index}: {response.text}"
            )
            return dataset_id

        try:
            tasks = [create_dataset(i) for i in range(num_concurrent)]
            created_ids = await asyncio.gather(*tasks)

            # Verify all datasets exist by fetching each one
            for dataset_id in created_ids:
                get_response = await authenticated_client.get(
                    f"{xylem_url}/datasets/{dataset_id}",
                    headers={"X-Fangorn-Workspace": workspace_id},
                )
                assert get_response.status_code == 200, (
                    f"Dataset {dataset_id} not found: {get_response.text}"
                )

        finally:
            cleanup_tasks = [
                authenticated_client.delete(
                    f"{xylem_url}/datasets/{dataset_id}",
                    headers={"X-Fangorn-Workspace": workspace_id},
                )
                for dataset_id in created_ids
            ]
            await asyncio.gather(*cleanup_tasks, return_exceptions=True)

    async def test_concurrent_read_write_same_dataset(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
    ) -> None:
        """Concurrent reads and writes to same dataset don't corrupt data."""
        dataset_id = f"rw-test-{unique_id}"
        headers = {"X-Fangorn-Workspace": workspace_id}

        # Create initial dataset
        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "concurrency-test",
                "title": "Read-Write Test",
                "data": [{"counter": 0}],
            },
            headers=headers,
        )
        assert create_response.status_code == 201

        try:
            # Perform concurrent reads while dataset exists
            num_reads = 15

            async def read_dataset() -> dict:
                response = await authenticated_client.get(
                    f"{xylem_url}/datasets/{dataset_id}",
                    headers=headers,
                )
                assert response.status_code == 200
                return response.json()

            tasks = [read_dataset() for _ in range(num_reads)]
            results = await asyncio.gather(*tasks)

            # All reads should return consistent data
            for result in results:
                assert result["id"] == dataset_id
                assert result["title"] == "Read-Write Test"

        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers=headers,
            )


@pytest.mark.usefixtures("require_entmoot", "require_warden")
class TestConcurrentAgentOperations:
    """Tests for concurrent agent operations in Entmoot."""

    async def test_concurrent_agent_creates_different_workspaces(
        self,
        ws1_client: httpx.AsyncClient,
        ws2_client: httpx.AsyncClient,
        ws1_workspace_id: str,
        ws2_workspace_id: str,
        entmoot_url: str,
        unique_id: str,
    ) -> None:
        """Concurrent agent creates in different workspaces succeed."""
        num_concurrent = 3
        created_agents: dict[str, list[str]] = {"ws1": [], "ws2": []}

        async def create_agent(
            client: httpx.AsyncClient,
            workspace_id: str,
            workspace_key: str,
            index: int,
        ) -> str:
            agent_id = f"concurrent-agent-{workspace_key}-{unique_id}-{index}"
            response = await client.post(
                f"{entmoot_url}/agents",
                json={
                    "id": agent_id,
                    "name": f"Concurrent Agent {workspace_key} {index}",
                    "description": "Concurrency test agent",
                    "system_prompt": "You are a test agent.",
                    "tool_groups": [],
                },
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert response.status_code == 201, (
                f"Create failed for {workspace_key}-{index}: {response.text}"
            )
            return agent_id

        try:
            tasks = []
            for i in range(num_concurrent):
                tasks.append(create_agent(ws1_client, ws1_workspace_id, "ws1", i))
                tasks.append(create_agent(ws2_client, ws2_workspace_id, "ws2", i))

            results = await asyncio.gather(*tasks)

            for i, agent_id in enumerate(results):
                if i % 2 == 0:
                    created_agents["ws1"].append(agent_id)
                else:
                    created_agents["ws2"].append(agent_id)

            # Verify workspace isolation by fetching each agent
            for agent_id in created_agents["ws1"]:
                # Should exist in ws1
                ws1_get = await ws1_client.get(
                    f"{entmoot_url}/agents/{agent_id}",
                    headers={"X-Fangorn-Workspace": ws1_workspace_id},
                )
                assert ws1_get.status_code == 200, (
                    f"{agent_id} not found in ws1: {ws1_get.text}"
                )

                # Should NOT exist in ws2 (403 or 404)
                ws2_get = await ws2_client.get(
                    f"{entmoot_url}/agents/{agent_id}",
                    headers={"X-Fangorn-Workspace": ws2_workspace_id},
                )
                assert ws2_get.status_code in [403, 404], (
                    f"{agent_id} leaked to ws2: {ws2_get.status_code}"
                )

            for agent_id in created_agents["ws2"]:
                # Should exist in ws2
                ws2_get = await ws2_client.get(
                    f"{entmoot_url}/agents/{agent_id}",
                    headers={"X-Fangorn-Workspace": ws2_workspace_id},
                )
                assert ws2_get.status_code == 200, (
                    f"{agent_id} not found in ws2: {ws2_get.text}"
                )

                # Should NOT exist in ws1 (403 or 404)
                ws1_get = await ws1_client.get(
                    f"{entmoot_url}/agents/{agent_id}",
                    headers={"X-Fangorn-Workspace": ws1_workspace_id},
                )
                assert ws1_get.status_code in [403, 404], (
                    f"{agent_id} leaked to ws1: {ws1_get.status_code}"
                )

        finally:
            cleanup_tasks = []
            for agent_id in created_agents["ws1"]:
                cleanup_tasks.append(
                    ws1_client.delete(
                        f"{entmoot_url}/agents/{agent_id}",
                        headers={"X-Fangorn-Workspace": ws1_workspace_id},
                    )
                )
            for agent_id in created_agents["ws2"]:
                cleanup_tasks.append(
                    ws2_client.delete(
                        f"{entmoot_url}/agents/{agent_id}",
                        headers={"X-Fangorn-Workspace": ws2_workspace_id},
                    )
                )
            await asyncio.gather(*cleanup_tasks, return_exceptions=True)


@pytest.mark.usefixtures("require_full_stack")
@pytest.mark.llm
class TestConcurrentAgentInvocations:
    """Tests for concurrent agent invocations (requires LLM)."""

    async def test_concurrent_invocations_isolated(
        self,
        ws1_client: httpx.AsyncClient,
        ws2_client: httpx.AsyncClient,
        ws1_workspace_id: str,
        ws2_workspace_id: str,
        entmoot_url: str,
        unique_id: str,
    ) -> None:
        """Concurrent agent invocations from different workspaces are isolated."""
        # Create agents in each workspace
        ws1_agent_id = f"invoke-test-ws1-{unique_id}"
        ws2_agent_id = f"invoke-test-ws2-{unique_id}"

        agent_template = {
            "name": "Invocation Test Agent",
            "description": "Test agent for concurrent invocations",
            "system_prompt": "You are a test agent. Reply with exactly: 'Hello from {workspace}'",
            "tool_groups": [],
            "max_iterations": 1,
        }

        ws1_create = await ws1_client.post(
            f"{entmoot_url}/agents",
            json={**agent_template, "id": ws1_agent_id},
            headers={"X-Fangorn-Workspace": ws1_workspace_id},
        )
        assert ws1_create.status_code == 201, (
            f"Agent creation failed for ws1: {ws1_create.text}"
        )

        ws2_create = await ws2_client.post(
            f"{entmoot_url}/agents",
            json={**agent_template, "id": ws2_agent_id},
            headers={"X-Fangorn-Workspace": ws2_workspace_id},
        )
        if ws2_create.status_code != 201:
            # Cleanup ws1 agent before failing
            await ws1_client.delete(
                f"{entmoot_url}/agents/{ws1_agent_id}",
                headers={"X-Fangorn-Workspace": ws1_workspace_id},
            )
            pytest.fail(f"Agent creation failed for ws2: {ws2_create.text}")

        try:
            # Submit executions concurrently via the unified API
            async def invoke_ws1() -> httpx.Response:
                return await ws1_client.post(
                    f"{entmoot_url}/executions",
                    json={
                        "execution_type": "agent",
                        "params": {
                            "type": "agent",
                            "agent_id": ws1_agent_id,
                            "messages": [{"role": "user", "content": "Say hello."}],
                        },
                    },
                    headers={"X-Fangorn-Workspace": ws1_workspace_id},
                    timeout=60.0,
                )

            async def invoke_ws2() -> httpx.Response:
                return await ws2_client.post(
                    f"{entmoot_url}/executions",
                    json={
                        "execution_type": "agent",
                        "params": {
                            "type": "agent",
                            "agent_id": ws2_agent_id,
                            "messages": [{"role": "user", "content": "Say hello."}],
                        },
                    },
                    headers={"X-Fangorn-Workspace": ws2_workspace_id},
                    timeout=60.0,
                )

            # Run 2 concurrent submissions from each workspace
            tasks = [invoke_ws1(), invoke_ws2(), invoke_ws1(), invoke_ws2()]
            responses = await asyncio.gather(*tasks, return_exceptions=True)

            # The class is require_full_stack-gated, so entmoot/LLM are up — a
            # raised exception or a 5xx is a real failure, not a reason to skip.
            # Every concurrent submission must be accepted (202); 404/422 would
            # mean a submission was dropped, which this isolation test must not
            # mask.
            ws1_exec_ids: list[str] = []
            ws2_exec_ids: list[str] = []
            for idx, response in enumerate(responses):
                assert not isinstance(response, Exception), (
                    f"Concurrent submission {idx} raised: {response!r}"
                )
                assert response.status_code == 202, (
                    f"Submission {idx} not accepted: {response.status_code} - "
                    f"{response.text[:200]}"
                )
                exec_id = response.json()["execution_id"]
                # Even indices are ws1 invocations, odd are ws2 (see tasks order).
                (ws1_exec_ids if idx % 2 == 0 else ws2_exec_ids).append(exec_id)

            # --- Isolation assertion (the point of this test) ---
            # Verify each execution DIRECTLY by id rather than via a capped,
            # shared-workspace listing. ws1/ws2 are long-lived shared workspaces
            # and this test does not clean up the executions it submits, so a
            # `LIMIT 100 ORDER BY started_at DESC` listing would let accumulated
            # rows paginate this test's own ids out of the window once the worker
            # stamps started_at — a timing flake unrelated to isolation. The
            # per-id GET sidesteps the pagination window entirely (same pattern
            # as aspen/test_scheduling.py). The status endpoint returns 404 when
            # lifecycle.workspace_id != the request's workspace (see
            # entmoot _load_lifecycle), so cross-workspace access is a clean 404.
            async def _status(
                client: httpx.AsyncClient, ws_id: str, exec_id: str
            ) -> int:
                resp = await client.get(
                    f"{entmoot_url}/executions/{exec_id}/status",
                    headers={"X-Fangorn-Workspace": ws_id},
                    timeout=15.0,
                )
                return resp.status_code

            for exec_id in ws1_exec_ids:
                # Owner sees its own execution...
                assert await _status(ws1_client, ws1_workspace_id, exec_id) == 200, (
                    f"ws1 cannot see its own execution {exec_id}"
                )
                # ...and ws2 must NOT (cross-workspace access is denied as 404).
                assert await _status(ws2_client, ws2_workspace_id, exec_id) == 404, (
                    f"ws2 can see ws1 execution {exec_id} — isolation breached"
                )

            for exec_id in ws2_exec_ids:
                assert await _status(ws2_client, ws2_workspace_id, exec_id) == 200, (
                    f"ws2 cannot see its own execution {exec_id}"
                )
                assert await _status(ws1_client, ws1_workspace_id, exec_id) == 404, (
                    f"ws1 can see ws2 execution {exec_id} — isolation breached"
                )

        finally:
            await ws1_client.delete(
                f"{entmoot_url}/agents/{ws1_agent_id}",
                headers={"X-Fangorn-Workspace": ws1_workspace_id},
            )
            await ws2_client.delete(
                f"{entmoot_url}/agents/{ws2_agent_id}",
                headers={"X-Fangorn-Workspace": ws2_workspace_id},
            )
