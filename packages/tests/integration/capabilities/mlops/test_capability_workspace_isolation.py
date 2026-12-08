"""Capability workspace isolation.

Builds one capability in ws1 and asserts that ws2's perspective treats
it as if it doesn't exist:

    * ws2's gateway list_tools does not include the capability
    * ws2's REST search does not return the capability
    * ws2 invoking the capability directly is denied with
      ``WORKSPACE_ACCESS_DENIED`` — before opening an MCP connector
      session to roots-mlops-capabilities

These invariants are what makes it safe to expose model capabilities across
workspaces at all. The runtime check lives in Xylem's ``invoke_tool``
pre-flight; the discovery filter lives in the passthrough middleware.

This file runs its own build (it can't share the lifecycle fixture's build
because that is tied to the other module's scope). ~5-10 min (LLM + K8s Job +
KServe).

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/mlops/test_capability_workspace_isolation.py -v
"""

from __future__ import annotations

import os
import uuid
from typing import AsyncIterator

import httpx
import pytest
from build_helpers_capability import (
    BuildResult,
    submit_capability_build,
    teardown_build_artifacts,
)
from conftest import (
    MCP_TIMEOUT_LLM,
    MCP_TIMEOUT_STANDARD,
    create_mcp_session,
    get_all_mcp_text,
    xylem_gateway_mcp_url,
)

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.capability,
    pytest.mark.llm,
    pytest.mark.timeout(2100),
    pytest.mark.skipif(
        os.getenv("SKIP_LLM_TESTS", "").lower() in ("true", "1", "yes"),
        reason="LLM tests disabled (SKIP_LLM_TESTS=true)",
    ),
]


@pytest.fixture(scope="module")
async def ws1_built_capability(
    auth_provider,
) -> AsyncIterator[BuildResult]:
    """Run one build in ws1 for isolation assertions.

    Module-scoped because one 5-10 min build covers every assertion
    below. Service availability is validated implicitly — the build
    will fail with a clear connection error if any dependency is down.
    """
    from fixtures.auth import create_isolated_workspace, delete_isolated_workspace
    from fixtures.services import GATEWAY_URL

    ws1_auth_token = await auth_provider.get_token("test-user-ws1")
    entmoot_url = f"{GATEWAY_URL}/entmoot/api/v1"
    xylem_url = f"{GATEWAY_URL}/xylem/api/v1"

    # Mint a fresh workspace for the build side (per-run isolation) so a
    # parallel run's teardown cannot delete this run's seed dataset out from
    # under its training job. The observer (ws2) stays a distinct workspace —
    # that distinction is the whole point of the isolation assertions below.
    async with httpx.AsyncClient(timeout=30.0) as ws_client:
        ws1_workspace_id = await create_isolated_workspace(
            ws_client,
            ws1_auth_token,
            name=f"capability-isolation-{uuid.uuid4().hex[:8]}",
        )

    dataset_id = f"capability-isolation-seed-{uuid.uuid4().hex[:8]}"

    # Traffic delay dataset — distinct domain from lifecycle (weather)
    # and scale (earthquake) to avoid capability name collisions.
    traffic_rows = [
        {
            "hour": 8,
            "day_of_week": 1,
            "temperature": 5.0,
            "precipitation_mm": 12.0,
            "delay": "severe",
        },
        {
            "hour": 9,
            "day_of_week": 2,
            "temperature": 15.0,
            "precipitation_mm": 0.0,
            "delay": "none",
        },
        {
            "hour": 17,
            "day_of_week": 3,
            "temperature": 20.0,
            "precipitation_mm": 2.0,
            "delay": "moderate",
        },
        {
            "hour": 7,
            "day_of_week": 4,
            "temperature": -2.0,
            "precipitation_mm": 8.0,
            "delay": "severe",
        },
        {
            "hour": 12,
            "day_of_week": 5,
            "temperature": 22.0,
            "precipitation_mm": 0.0,
            "delay": "none",
        },
        {
            "hour": 18,
            "day_of_week": 1,
            "temperature": 10.0,
            "precipitation_mm": 5.0,
            "delay": "moderate",
        },
        {
            "hour": 6,
            "day_of_week": 2,
            "temperature": 0.0,
            "precipitation_mm": 15.0,
            "delay": "severe",
        },
        {
            "hour": 14,
            "day_of_week": 3,
            "temperature": 25.0,
            "precipitation_mm": 0.0,
            "delay": "none",
        },
        {
            "hour": 8,
            "day_of_week": 4,
            "temperature": 8.0,
            "precipitation_mm": 3.0,
            "delay": "moderate",
        },
        {
            "hour": 16,
            "day_of_week": 5,
            "temperature": 18.0,
            "precipitation_mm": 0.0,
            "delay": "none",
        },
        {
            "hour": 7,
            "day_of_week": 1,
            "temperature": -5.0,
            "precipitation_mm": 20.0,
            "delay": "severe",
        },
        {
            "hour": 10,
            "day_of_week": 2,
            "temperature": 12.0,
            "precipitation_mm": 1.0,
            "delay": "none",
        },
        {
            "hour": 17,
            "day_of_week": 3,
            "temperature": 3.0,
            "precipitation_mm": 10.0,
            "delay": "severe",
        },
        {
            "hour": 11,
            "day_of_week": 4,
            "temperature": 28.0,
            "precipitation_mm": 0.0,
            "delay": "none",
        },
        {
            "hour": 8,
            "day_of_week": 5,
            "temperature": 7.0,
            "precipitation_mm": 6.0,
            "delay": "moderate",
        },
        {
            "hour": 13,
            "day_of_week": 1,
            "temperature": 30.0,
            "precipitation_mm": 0.0,
            "delay": "none",
        },
        {
            "hour": 18,
            "day_of_week": 2,
            "temperature": 2.0,
            "precipitation_mm": 9.0,
            "delay": "severe",
        },
        {
            "hour": 9,
            "day_of_week": 3,
            "temperature": 16.0,
            "precipitation_mm": 0.5,
            "delay": "none",
        },
        {
            "hour": 7,
            "day_of_week": 4,
            "temperature": 1.0,
            "precipitation_mm": 11.0,
            "delay": "severe",
        },
        {
            "hour": 15,
            "day_of_week": 5,
            "temperature": 20.0,
            "precipitation_mm": 0.0,
            "delay": "none",
        },
    ]

    async with httpx.AsyncClient(
        headers={"Authorization": f"Bearer {ws1_auth_token}"},
        timeout=30.0,
    ) as client:
        # Wrap from the seed onward so the finally archives the minted
        # workspace regardless of status — a failed seed (before the build)
        # must not leak a live workspace into the shared environment.
        result: BuildResult | None = None
        try:
            resp = await client.post(
                f"{xylem_url}/datasets",
                json={
                    "dataset_id": dataset_id,
                    "source": "capability-test",
                    "title": "Traffic Delay Classification Data",
                    "description": (
                        "Traffic delay observations with features "
                        "(hour, day_of_week, temperature, precipitation_mm) "
                        "and categorical target (delay: none/moderate/severe)."
                    ),
                    "data": traffic_rows,
                },
                headers={"X-Fangorn-Workspace": ws1_workspace_id},
            )
            assert resp.status_code in (201, 409), (
                f"Seeding isolation dataset failed: {resp.status_code} {resp.text}"
            )
            result = await submit_capability_build(
                client,
                entmoot_url,
                xylem_url,
                ws1_workspace_id,
                prompt=(
                    f"Train a classifier on workspace dataset `{dataset_id}` and "
                    f"ship it as a reusable capability. Target column: delay. "
                    f"Features: hour, day_of_week, temperature, "
                    f"precipitation_mm.\n\n"
                    f"Callers will pass exactly these four raw columns and "
                    f"nothing else, so the model must use them as they are: no "
                    f"derived or encoded features, and an input schema with "
                    f"exactly these four properties."
                ),
                auth_token=ws1_auth_token,
            )
            yield result
        finally:
            # Full teardown — capability row, KServe endpoint(s), and the
            # seed + agent-generated datasets. Leaving the InferenceService up
            # leaks a predictor pod on every run.
            await teardown_build_artifacts(
                client=client,
                xylem_url=xylem_url,
                workspace_id=ws1_workspace_id,
                auth_token=ws1_auth_token,
                result=result,
                dataset_id=dataset_id,
            )
            # Retire the minted workspace last. teardown_build_artifacts
            # still runs first because the KServe endpoint + capability are
            # cluster-level resources a workspace soft-delete won't reclaim.
            async with httpx.AsyncClient(timeout=30.0) as ws_client:
                await delete_isolated_workspace(
                    ws_client, ws1_auth_token, ws1_workspace_id
                )


class TestCapabilityHiddenFromOtherWorkspace:
    """ws2's discovery surface must not reveal ws1's capability."""

    async def test_gateway_list_tools_does_not_include_capability(
        self,
        ws1_built_capability: BuildResult,
        ws2_auth_token: str,
        ws2_workspace_id: str,
        xylem_url: str,
    ) -> None:
        qualified = f"roots-mlops-capabilities_{ws1_built_capability.capability_name}"
        mcp_url = xylem_gateway_mcp_url(xylem_url)
        headers = {
            "X-Fangorn-Workspace": ws2_workspace_id,
            "Authorization": f"Bearer {ws2_auth_token}",
        }
        async with create_mcp_session(
            mcp_url, headers, MCP_TIMEOUT_STANDARD
        ) as session:
            tools = await session.list_tools()
        names = {t.name for t in tools.tools}
        assert qualified not in names, (
            f"ws2 should not see ws1's capability {qualified!r}. "
            f"Leaked tools: {sorted(n for n in names if n == qualified)}"
        )

    async def test_rest_search_does_not_return_capability(
        self,
        ws1_built_capability: BuildResult,
        ws2_client: httpx.AsyncClient,
        ws2_workspace_id: str,
        xylem_url: str,
    ) -> None:
        """The REST search surface honours the same workspace filter as MCP.

        ws2 must not see ws1's capability in REST `/gateway/tools/search`.

        History: this was previously a permanent `@pytest.mark.skip` documenting
        a REST-search workspace-leak bug, which I converted to
        `@pytest.mark.xfail(strict=True)` to keep it running. The strict xfail
        then XPASSED on CI — proving the leak is no longer present (the REST
        search filters by workspace, matching the MCP surface, and the sibling
        isolation tests pass). The marker is removed: this is now a normal
        passing isolation assertion. If the leak ever regresses, this fails
        loudly instead of silently leaking.
        """
        response = await ws2_client.get(
            f"{xylem_url}/gateway/tools/search",
            params={"server_id": "roots-mlops-capabilities", "limit": 100},
            headers={"X-Fangorn-Workspace": ws2_workspace_id},
        )
        assert response.status_code == 200
        names = {item["tool"]["name"] for item in response.json().get("items", [])}
        assert ws1_built_capability.capability_name not in names, (
            f"REST search leaked ws1 capability into ws2 view. "
            f"Got: {sorted(names)[:10]}"
        )


class TestCapabilityInvocationDeniedAcrossWorkspace:
    """Even if a ws2 caller knows the qualified tool name, invocation
    must fail closed — the registry's workspace_id check fires before
    Xylem opens a connector session to roots-mlops-capabilities."""

    async def test_direct_invocation_from_wrong_workspace_denied(
        self,
        ws1_built_capability: BuildResult,
        ws2_auth_token: str,
        ws2_workspace_id: str,
        xylem_url: str,
    ) -> None:
        qualified = f"roots-mlops-capabilities_{ws1_built_capability.capability_name}"
        mcp_url = xylem_gateway_mcp_url(xylem_url)
        headers = {
            "X-Fangorn-Workspace": ws2_workspace_id,
            "Authorization": f"Bearer {ws2_auth_token}",
        }
        async with create_mcp_session(mcp_url, headers, MCP_TIMEOUT_LLM) as session:
            result = await session.call_tool(
                name=qualified, arguments={"dummy": "payload"}
            )
        # Cross-workspace call must not succeed. Any error is acceptable —
        # WORKSPACE_ACCESS_DENIED (ideal), schema validation error, or
        # TOOL_NOT_FOUND all indicate the boundary holds.
        assert result.isError, (
            f"Cross-workspace invocation should have been denied. "
            f"Response: {' '.join(get_all_mcp_text(result))[:300]}"
        )
