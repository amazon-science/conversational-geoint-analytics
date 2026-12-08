"""Guardrail: a workspace with many datasets stays bounded on the agent path.

Regression test for #580 (and the read-side fix #575/#576). A workspace that
accumulates lots of datasets — the real "someone worked a lot" case observed on
review5 (279 in one workspace) — must NOT make ListWorkspaceDatasets fetch and
serialize every row. The handler pages in SQL and gets the total from a COUNT,
so the agent sees a bounded page regardless of workspace size.

This test deliberately does NOT ask the agent to look at every dataset, and is
time-bounded so a regression into an O(n) full-scan fails loudly instead of just
getting slow.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/data/test_large_workspace_bounded.py -v
"""

import asyncio
import json
import time

import httpx
import pytest
from conftest import create_mcp_session, get_mcp_text

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]

# Enough to exceed the default page (20) and prove bounding, but small enough to
# seed quickly. The point is that response cost is independent of this number.
SEED_COUNT = 60
DEFAULT_PAGE = 20


class TestLargeWorkspaceBounded:
    async def test_list_stays_bounded_with_many_datasets(
        self,
        require_core_stack: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        xylem_mcp_url: str,
        workspace_id: str,
        unique_id: str,
        auth_token: str,
        mcp_timeout_standard: float,
        tracked_datasets,
    ) -> None:
        """Seed many datasets, then assert ListWorkspaceDatasets returns a
        bounded page fast with an accurate total — not the whole workspace."""
        prefix = f"bulk-{unique_id}"

        # Seed concurrently (bounded fan-out) so setup doesn't dominate runtime.
        sem = asyncio.Semaphore(8)

        async def _seed(i: int) -> None:
            ds_id = tracked_datasets.track(workspace_id, f"{prefix}-{i}")
            async with sem:
                resp = await authenticated_client.post(
                    f"{xylem_url}/datasets",
                    json={
                        "dataset_id": ds_id,
                        "source": "large-workspace-guardrail",
                        "title": f"Bulk dataset {i}",
                        "data": [{"a": i, "b": i * 2}],
                    },
                    headers={"X-Fangorn-Workspace": workspace_id},
                )
                assert resp.status_code in (201, 409), (
                    f"seed {ds_id} failed: {resp.status_code} {resp.text}"
                )

        await asyncio.gather(*(_seed(i) for i in range(SEED_COUNT)))

        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        # The listing must return a BOUNDED page quickly regardless of the
        # workspace holding SEED_COUNT+ datasets.
        start = time.monotonic()
        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_standard
        ) as session:
            result = await session.call_tool(name="ListWorkspaceDatasets", arguments={})
        elapsed = time.monotonic() - start

        assert not result.isError, f"List failed: {result.content}"
        data = json.loads(get_mcp_text(result))

        # Bounded page: never returns the whole workspace to the agent.
        assert data["showing"] <= DEFAULT_PAGE, (
            f"listing returned {data['showing']} datasets — must be bounded to "
            f"the page size ({DEFAULT_PAGE}), not the whole workspace"
        )
        # Total reflects all seeded datasets (COUNT, not len(fetched page)).
        assert data["total"] >= SEED_COUNT, (
            f"total {data['total']} should include all {SEED_COUNT} seeded datasets"
        )
        # A truncation hint tells the agent to paginate rather than assume it saw
        # everything.
        assert "pagination_hint" in data

        # Time bound: a regression to O(n) fetch-all-then-slice would blow this.
        assert elapsed < 15.0, (
            f"ListWorkspaceDatasets took {elapsed:.1f}s on a {SEED_COUNT}-dataset "
            f"workspace — expected a bounded, paginated query"
        )

    # tracked_datasets deletes all seeded datasets on teardown (#579), so this
    # guardrail doesn't itself become a source of workspace accumulation.
