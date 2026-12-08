"""Integration tests for RunSQLQuery's inline result rows (#632).

The deterministic counterpart to the LLM-driven eval scenario: proves the
inline-rows path survives the FULL path — query execution → the memory fuse's
decision → DATA-block serialization → MCP content framing → Xylem routing the
block onto the invocation's ``data`` field. This is the capability
``analytics.sql`` depends on: the rows must come back WITH the query so the SDK
frames a DataFrame in ONE call, with no second read-back.

The rows are read off Xylem's REST invoke response, the path the SDK takes.
Xylem's gateway MCP strips DATA blocks from the model-facing content, so a
passthrough MCP session never sees them.

The gateway-side half of the contract is covered by unit tests: parsing the
block, carrying it on the response, and keeping the rows out of the LLM content
and the catalogue record, all in
``src/xylem/tests/domain/test_invocation_persistence_fold.py``. What needs a live
service is the worker actually emitting the block over real MCP.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/roots/analytics/ -v
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from conftest import catalogue_table_name

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

# More rows than the old 10-row preview cap that forced OFFSET-pagination, and
# more than the 5-row assistant-facing preview, so "all rows came back inline"
# is distinguishable from either.
_ROW_COUNT = 34


def _rows(n: int) -> list[dict]:
    """n rows of trivial tabular data with a groupable key."""
    return [{"id": i, "value": float(i), "bucket": f"b{i % 4}"} for i in range(n)]


@asynccontextmanager
async def _seeded(
    client: httpx.AsyncClient, xylem_url: str, workspace_id: str, dataset_id: str, rows
) -> AsyncIterator[str]:
    """Create a dataset via Xylem REST, yield its SQL table name, always delete it.

    The table name is the one Xylem's dataset resolution hands RunSQLQuery for
    this id (the catalogue's ``table_name``), not the id itself.

    Cleanup is keyed on ``dataset_id`` and registered BEFORE the first assertion,
    so a dataset created by the POST is removed even when the metadata-GET or its
    asserts fail. ``workspace_id`` is the shared, persistent analyst workspace
    with no teardown of its own, so a leak here accumulates across every CI run
    (mirrors the cleanup in the sibling ``test_sql_query.py``).
    """
    create = await client.post(
        f"{xylem_url}/datasets",
        json={"dataset_id": dataset_id, "source": "integration-test", "data": rows},
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    try:
        assert create.status_code in (201, 409), f"seed failed: {create.text}"
        meta = await client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta.status_code == 200
        record = meta.json()
        assert record.get("location"), "seeded dataset has no location"
        yield catalogue_table_name(record)
    finally:
        # This removes only the INPUT dataset. The query's own persisted RESULT
        # is registered with the ``tracked_datasets`` fixture by each test —
        # nothing reaps ids a test didn't register.
        await client.delete(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )


async def _run_sql(
    client: httpx.AsyncClient,
    xylem_url: str,
    workspace_id: str,
    dataset_id: str,
    sql_query: str,
    tracked_datasets,
) -> list[dict]:
    """Run RunSQLQuery through Xylem's REST invoke and return its inline rows.

    The query's own persisted result is registered for teardown BEFORE any
    assertion, so it is reaped even if an assertion fails — every query also
    writes its result as a new dataset, and there is no background reaper for
    ids a test didn't register.

    Returns:
        The invocation's ``data`` rows — the worker's DATA block, as Xylem
        carried it.
    """
    response = await client.post(
        f"{xylem_url}/gateway/tools/roots-platform-analytics/RunSQLQuery/invoke",
        json={"arguments": {"datasets": [dataset_id], "sql_query": sql_query}},
        headers={"X-Fangorn-Workspace": workspace_id},
        timeout=60.0,
    )
    assert response.status_code == 200, (
        f"RunSQLQuery invoke failed: {response.status_code} {response.text}"
    )
    body = response.json()
    if body.get("datastore_ref"):
        tracked_datasets.track(workspace_id, body["datastore_ref"])
    assert not body["is_error"], f"RunSQLQuery failed: {body.get('error_message')}"
    rows = body.get("data")
    assert rows is not None, (
        "expected the DATA block's rows on the invocation's data field, got none; "
        f"content: {body.get('content')}"
    )
    return rows


class TestSqlInlineRows:
    """RunSQLQuery hands its result rows back inline, through Xylem's invoke."""

    async def test_select_returns_all_rows_inline(
        self,
        require_xylem: None,
        require_roots_platform_analytics: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        tracked_datasets,
    ) -> None:
        """A 34-row result comes back with all 34 rows on the DATA block.

        The exact regression #632 fixes: a bounded result (e.g. a 34-point daily
        series) must arrive in ONE call. Previously the response carried only a
        5-row preview plus an id, forcing a second PreviewDataset call that was
        itself capped at 10 rows and drove OFFSET-pagination.
        """
        dataset_id = f"inline_rows_{unique_id}"
        async with _seeded(
            authenticated_client,
            xylem_url,
            workspace_id,
            dataset_id,
            _rows(_ROW_COUNT),
        ) as table:
            rows = await _run_sql(
                authenticated_client,
                xylem_url,
                workspace_id,
                dataset_id,
                f'SELECT id, value FROM "{table}" ORDER BY id',
                tracked_datasets,
            )
            assert len(rows) == _ROW_COUNT, (
                f"expected all {_ROW_COUNT} rows inline, got {len(rows)} — "
                "the result was truncated to a preview"
            )
            # Real values, in order — not a sample and not placeholders.
            assert [r["id"] for r in rows] == list(range(_ROW_COUNT))
            assert rows[0]["value"] == 0.0

    async def test_aggregate_returns_one_row_per_group(
        self,
        require_xylem: None,
        require_roots_platform_analytics: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        tracked_datasets,
    ) -> None:
        """The SQL sizes the result: a GROUP BY returns every group, inline.

        Complements the SELECT case — this is the shape the agent should actually
        reach for (push the reduction server-side, get a small exact result back),
        and it proves the inline path carries computed aggregates, not just raw
        columns.
        """
        dataset_id = f"inline_agg_{unique_id}"
        async with _seeded(
            authenticated_client,
            xylem_url,
            workspace_id,
            dataset_id,
            _rows(_ROW_COUNT),
        ) as table:
            rows = await _run_sql(
                authenticated_client,
                xylem_url,
                workspace_id,
                dataset_id,
                f'SELECT bucket, count(*) AS n FROM "{table}" '
                "GROUP BY bucket ORDER BY bucket",
                tracked_datasets,
            )
            # _rows() cycles 4 buckets over 34 rows -> b0/b1 get 9, b2/b3 get 8.
            assert [r["bucket"] for r in rows] == ["b0", "b1", "b2", "b3"]
            assert sum(r["n"] for r in rows) == _ROW_COUNT
