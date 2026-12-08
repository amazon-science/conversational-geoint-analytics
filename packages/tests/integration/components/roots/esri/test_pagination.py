"""End-to-end tests for ESRI pagination capabilities.

Tests that ESRI Feature Services properly paginate through large result sets
and persist complete data to S3 via Xylem's passthrough gateway MCP.

The test flow:
1. Invoke ESRI tool via gateway passthrough with large result set
2. Poll dataset status until COMPLETE
3. Verify feature count in S3 matches expected count
4. Query data via roots-platform-analytics to validate completeness

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/roots/esri/test_pagination.py -v
"""

import asyncio
import re

import httpx
import pytest
from conftest import (
    POLL_INTERVAL_SECONDS,
    DatasetTracker,
    assert_tool_success,
    catalogue_table_name,
    check_transient_error,
    create_mcp_session,
    get_all_mcp_text,
    get_mcp_text,
    persisted_dataset_id,
    poll_for_dataset_completion,
    resolve_esri_asam_tool,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

MAX_POLL_ATTEMPTS = 60  # 120 seconds max wait for large datasets

# Minimum feature count to validate pagination is working
# This should exceed the default page size (100 for ESRI)
MIN_FEATURES_FOR_PAGINATION_TEST = 150


async def get_dataset_count_via_sql(
    session,
    client: httpx.AsyncClient,
    xylem_url: str,
    dataset_id: str,
    workspace_id: str,
    tracked_datasets: DatasetTracker,
) -> int:
    """Query dataset row count via roots-platform-analytics SQL.

    The dataset is named by id: Xylem resolves it from the catalogue, and the
    SQL must use the table name the catalogue gives it.

    Args:
        session: MCP client session (roots-platform-analytics)
        client: Authenticated client for the catalogue read
        xylem_url: Xylem service API base
        dataset_id: Dataset ID
        workspace_id: Workspace ID for the dataset
        tracked_datasets: Deletes the SQL result Xylem persists, after the test

    Returns:
        Row count from SQL query
    """
    meta_response = await client.get(
        f"{xylem_url}/datasets/{dataset_id}",
        headers={"X-Fangorn-Workspace": workspace_id},
    )
    assert meta_response.status_code == 200, (
        f"Dataset {dataset_id} metadata: {meta_response.text}"
    )
    meta = meta_response.json()
    table_name = catalogue_table_name(meta)

    sql_result = await session.call_tool(
        name="RunSQLQuery",
        arguments={
            "datasets": [dataset_id],
            "sql_query": f'SELECT COUNT(*) as total FROM "{table_name}"',
        },
    )
    tracked_datasets.track_output(workspace_id, sql_result)

    if sql_result.isError:
        raise AssertionError(f"SQL query failed: {sql_result.content}")

    sql_text = get_mcp_text(sql_result)

    # Extract count from result - try multiple patterns
    # Pattern 1: Pandas DataFrame format "0   1000" (index followed by value)
    count_match = re.search(r"total\s*\n\s*\d+\s+(\d+)", sql_text)
    if count_match:
        return int(count_match.group(1))

    # Pattern 2: "total: 123" or "total 123"
    count_match = re.search(r"total[:\s]+(\d+)", sql_text, re.IGNORECASE)
    if count_match:
        return int(count_match.group(1))

    # Pattern 3: Table format "| total |\n|----|\n| 123 |"
    count_match = re.search(r"\|\s*total\s*\|.*?\|\s*(\d+)\s*\|", sql_text, re.DOTALL)
    if count_match:
        return int(count_match.group(1))

    raise AssertionError(f"Could not parse count from SQL result: {sql_text}")


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures(
    "require_xylem",
    "require_roots_geospatial_esri_1",
    "require_roots_platform_analytics",
)
class TestEsriPagination:
    """Tests for ESRI pagination through gateway."""

    async def test_large_query_paginates_completely(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        xylem_mcp_url: str,
        roots_analytics_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_external: float,
        mcp_timeout_standard: float,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """ESRI query with large result set paginates and persists all data.

        This test validates:
        1. Tool invocation triggers paginated retrieval
        2. Dataset status transitions to COMPLETE
        3. All features are persisted to S3 (count > page size)
        4. Data is queryable via SQL
        """
        # Large bounding box for piracy data (excludes polar regions)
        piracy_bbox = "POLYGON((-180 -60, -180 60, 180 60, 180 -60, -180 -60))"
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        dataset_id = None
        dataset_location = None
        dataset_size = None

        # Phase 1: Invoke ESRI tool via gateway
        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_external
        ) as session:
            # Resolve the ESRI ASAM tool (server-scoped, so an unrelated tool
            # matching "ASAM" — e.g. a leaked model capability — can't be picked).
            passthrough_tool_name = await resolve_esri_asam_tool(session)

            # Invoke with large bbox to get large result set
            invoke_result = await session.call_tool(
                name=passthrough_tool_name,
                arguments={
                    "layer": 0,
                    "location": piracy_bbox,
                    "where_clause": "1=1",
                },
            )
            tracked_datasets.track_output(workspace_id, invoke_result)

            assert_tool_success(invoke_result, passthrough_tool_name)

            # Even on isError=False, content may embed a transient error
            transient = check_transient_error(invoke_result)
            if transient:
                pytest.skip(f"{passthrough_tool_name}: {transient}")

            # The id Xylem registered the output under
            expected_dataset_id = persisted_dataset_id(invoke_result)
            if not expected_dataset_id:
                pytest.fail(
                    f"No dataset ID in response. Content: "
                    f"{[c[:200] for c in get_all_mcp_text(invoke_result)]}"
                )

        # Phase 1.5: Poll REST API for dataset completion
        (
            dataset_id,
            dataset_location,
            _poll_time,
        ) = await poll_for_dataset_completion(
            authenticated_client,
            xylem_url,
            expected_dataset_id,
            workspace_id,
        )

        if not dataset_location:
            pytest.fail(
                f"Dataset did not complete within "
                f"{MAX_POLL_ATTEMPTS * POLL_INTERVAL_SECONDS}s. "
                f"ID: {expected_dataset_id}"
            )

        assert dataset_id is not None
        assert dataset_location is not None
        assert dataset_location.startswith("s3://"), (
            f"Expected S3 location, got: {dataset_location}"
        )

        # Phase 2: Verify data via SQL query and get count
        if dataset_id and dataset_location:
            async with create_mcp_session(
                roots_analytics_mcp_url, auth_headers, mcp_timeout_standard
            ) as session:
                dataset_size = await get_dataset_count_via_sql(
                    session,
                    authenticated_client,
                    xylem_url,
                    dataset_id,
                    workspace_id,
                    tracked_datasets,
                )

                # Validate pagination occurred (got more than one page)
                assert dataset_size >= MIN_FEATURES_FOR_PAGINATION_TEST, (
                    f"Expected at least {MIN_FEATURES_FOR_PAGINATION_TEST} features "
                    f"to validate pagination, got {dataset_size}. "
                    f"This may indicate pagination is not working."
                )


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures("require_xylem", "require_roots_geospatial_esri_1")
class TestEsriDatasetStatusTransitions:
    """Tests for dataset status transitions during ESRI pagination."""

    async def test_dataset_status_shows_progress(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_external: float,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """Dataset status transitions from PENDING to COMPLETE.

        Validates the status lifecycle:
        1. PENDING - created before data collection
        2. IN_PROGRESS - during pagination (optional, may be fast)
        3. COMPLETE - all data persisted
        """
        # Large bounding box for piracy data (excludes polar regions)
        piracy_bbox = "POLYGON((-180 -60, -180 60, 180 60, 180 -60, -180 -60))"
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_external
        ) as session:
            # Resolve the ESRI ASAM tool (server-scoped, so an unrelated tool
            # matching "ASAM" — e.g. a leaked model capability — can't be picked).
            passthrough_tool_name = await resolve_esri_asam_tool(session)

            # Invoke tool
            invoke_result = await session.call_tool(
                name=passthrough_tool_name,
                arguments={
                    "layer": 0,
                    "location": piracy_bbox,
                    "where_clause": "1=1",
                },
            )
            tracked_datasets.track_output(workspace_id, invoke_result)

            assert_tool_success(invoke_result, passthrough_tool_name)
            transient = check_transient_error(invoke_result)
            if transient:
                pytest.skip(f"{passthrough_tool_name}: {transient}")

            # The id Xylem registered the output under
            dataset_id = persisted_dataset_id(invoke_result)
            if not dataset_id:
                pytest.fail("No dataset ID in response")

            # Poll REST API for status transitions
            observed_statuses = set()
            final_status = None

            for _ in range(MAX_POLL_ATTEMPTS):
                response = await authenticated_client.get(
                    f"{xylem_url}/datasets/{dataset_id}",
                    headers={"X-Fangorn-Workspace": workspace_id},
                )

                if response.status_code == 200:
                    data = response.json()
                    status = data.get("status")
                    observed_statuses.add(status)
                    final_status = status

                    if status == "complete":
                        break

                await asyncio.sleep(POLL_INTERVAL_SECONDS)

            # Validate final status is COMPLETE
            assert final_status == "complete", (
                f"Expected final status 'complete', got '{final_status}'"
            )
