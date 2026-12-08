"""Integration tests for Valkey connection pool resilience.

Validates that the API remains healthy under concurrent SSE stream load.
Each SSE subscription holds a dedicated pubsub connection for its lifetime.
These tests verify that:
- Regular API operations succeed while multiple SSE streams are active
- The pool can sustain N concurrent pubsub subscriptions without exhaustion
- Workspace event streams (indefinite) don't starve execution submissions

These tests use agent executions with trivial prompts (single LLM turn,
no tool calls) to avoid triggering capability builds, training jobs, or KServe
deployments. The test subject is Valkey pool behavior, not agent execution.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/entmoot/test_valkey_pool_resilience.py -v
"""

import asyncio

import httpx
import pytest

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.component,
    pytest.mark.llm,
]

_AGENT_PARAMS = {
    "type": "agent",
    "agent_id": "chat",
    "messages": [{"role": "user", "content": "Reply with exactly: ok"}],
}


@pytest.fixture(autouse=True)
async def _allow_pool_recovery():
    """Give the server-side connection pool time to release after stream tests."""
    yield
    await asyncio.sleep(1)


class TestPoolUnderConcurrentStreams:
    """Verify API operations succeed while pubsub connections are held open."""

    async def test_submissions_succeed_during_workspace_streams(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Open multiple workspace event streams, then verify submissions still work.

        Workspace streams hold pubsub connections indefinitely. If the pool
        is too small, subsequent operations fail with 'Too many connections'.
        """
        n_streams = 3
        contexts = []

        try:
            for _ in range(n_streams):
                ctx = authenticated_client.stream(
                    "GET",
                    f"{entmoot_url}/workspace/{workspace_id}/events",
                    headers={"X-Fangorn-Workspace": workspace_id},
                    timeout=15.0,
                )
                response = await ctx.__aenter__()
                assert response.status_code == 200, (
                    f"Workspace stream failed with {response.status_code}"
                )
                contexts.append(ctx)

            submit_response = await authenticated_client.post(
                f"{entmoot_url}/executions",
                json={"params": _AGENT_PARAMS},
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=10.0,
            )

            assert submit_response.status_code == 202, (
                f"Submission failed during concurrent streams: "
                f"{submit_response.status_code} {submit_response.text}"
            )
            assert "execution_id" in submit_response.json()

        finally:
            for ctx in contexts:
                try:
                    await ctx.__aexit__(None, None, None)
                except Exception:
                    pass

    async def test_many_concurrent_execution_streams(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Submit multiple executions and stream events concurrently.

        Each execution stream holds a pubsub connection until response_end.
        Verifies pool can handle the fan-out without starving later requests.
        """
        n_executions = 4
        execution_ids: list[str] = []

        for _ in range(n_executions):
            response = await authenticated_client.post(
                f"{entmoot_url}/executions",
                json={"params": _AGENT_PARAMS},
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=10.0,
            )
            assert response.status_code == 202, (
                f"Submission {len(execution_ids)} failed: "
                f"{response.status_code} {response.text}"
            )
            execution_ids.append(response.json()["execution_id"])

        async def _stream_one(exec_id: str) -> int:
            async with authenticated_client.stream(
                "GET",
                f"{entmoot_url}/executions/{exec_id}/events",
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=15.0,
            ) as resp:
                return resp.status_code

        results = await asyncio.gather(
            *[_stream_one(eid) for eid in execution_ids],
            return_exceptions=True,
        )

        successes = [r for r in results if r == 200]
        failures = [r for r in results if isinstance(r, Exception) or r != 200]

        assert len(successes) == n_executions, (
            f"Expected {n_executions} successful streams, got {len(successes)}. "
            f"Failures: {failures}"
        )

    async def test_interleaved_streams_and_operations(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Interleave stream opens with regular API calls.

        Simulates real usage where workspace streams are open in the browser
        while the user triggers new executions and polls status.
        """
        ws_ctx = authenticated_client.stream(
            "GET",
            f"{entmoot_url}/workspace/{workspace_id}/events",
            headers={"X-Fangorn-Workspace": workspace_id},
            timeout=15.0,
        )
        ws_response = await ws_ctx.__aenter__()
        assert ws_response.status_code == 200

        try:
            submit = await authenticated_client.post(
                f"{entmoot_url}/executions",
                json={"params": _AGENT_PARAMS},
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=10.0,
            )
            assert submit.status_code == 202
            exec_id = submit.json()["execution_id"]

            status = await authenticated_client.get(
                f"{entmoot_url}/executions/{exec_id}/status",
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=10.0,
            )
            assert status.status_code == 200
            assert status.json()["status"] in (
                "queued",
                "running",
                "completed",
                "failed",
            )

            exec_ctx = authenticated_client.stream(
                "GET",
                f"{entmoot_url}/executions/{exec_id}/events",
                headers={"X-Fangorn-Workspace": workspace_id},
                timeout=15.0,
            )
            exec_response = await exec_ctx.__aenter__()
            assert exec_response.status_code == 200

            try:
                submit2 = await authenticated_client.post(
                    f"{entmoot_url}/executions",
                    json={"params": _AGENT_PARAMS},
                    headers={"X-Fangorn-Workspace": workspace_id},
                    timeout=10.0,
                )
                assert submit2.status_code == 202, (
                    f"Second submission failed while 2 streams open: "
                    f"{submit2.status_code} {submit2.text}"
                )
            finally:
                await exec_ctx.__aexit__(None, None, None)
        finally:
            await ws_ctx.__aexit__(None, None, None)

    async def test_health_endpoint_unaffected_by_stream_load(
        self,
        authenticated_client: httpx.AsyncClient,
        entmoot_url: str,
        workspace_id: str,
    ) -> None:
        """Health check stays responsive even when streams consume pool slots.

        The health endpoint should not require a Valkey connection and must
        remain available regardless of pool state.
        """
        n_streams = 3
        contexts = []

        try:
            for _ in range(n_streams):
                ctx = authenticated_client.stream(
                    "GET",
                    f"{entmoot_url}/workspace/{workspace_id}/events",
                    headers={"X-Fangorn-Workspace": workspace_id},
                    timeout=15.0,
                )
                response = await ctx.__aenter__()
                if response.status_code != 200:
                    break
                contexts.append(ctx)

            assert len(contexts) >= 1, "Could not open any workspace streams"

            health = await authenticated_client.get(
                f"{entmoot_url.replace('/api/v1', '')}/health",
                timeout=5.0,
            )
            assert health.status_code == 200

        finally:
            for ctx in contexts:
                try:
                    await ctx.__aexit__(None, None, None)
                except Exception:
                    pass
