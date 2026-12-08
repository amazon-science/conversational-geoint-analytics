"""End-to-end tests for OGC WFS pagination capabilities.

Tests that OGC WFS services properly paginate through large result sets
and persist complete data to S3 via Xylem's gateway MCP.

The test validates the full pagination lifecycle:
1. Tool discovery via gateway (SearchTools)
2. Tool invocation triggers paginated retrieval on OGC server
3. Dataset registration in Xylem catalogue
4. Data persistence to S3 as Parquet
5. Data queryable via roots-platform-analytics SQL
6. Feature count matches expected (validates all pages fetched)

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/pagination/test_ogc.py -v
"""

import json
import re
import time

import httpx
import pytest
from conftest import (
    DatasetTracker,
    assert_tool_success,
    catalogue_table_name,
    check_transient_error,
    create_mcp_session,
    get_all_mcp_text,
    get_mcp_text,
    persisted_dataset_id,
    poll_for_dataset_completion,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]

MAX_POLL_ATTEMPTS = 90

# USGS transportation Interstate layer has ~208,000 features total
# (was govunits Minor_Civil_Division until the govunits WFS outage of
# 2026-06-26 — see docs/investigations/2026-06-26-usgs-wfs-outage.md).
# With page_size=100 and max_features=300, we expect exactly 300 features.
# This validates pagination occurred (3 pages) and respects limits.
# Reduced from 1000/10 pages to avoid MCP client timeout issues.
EXPECTED_FEATURE_COUNT = 300
EXPECTED_MIN_PAGES = 3  # 300 features / 100 page_size

# Layer used to exercise pagination. Must be a layer the roots-geospatial-ogc-usgs
# endpoint exposes with far more than EXPECTED_FEATURE_COUNT features in the
# continental-US bbox below, so the limit (not the data) bounds the result.
PAGINATION_LAYER = "Interstate"


async def get_dataset_count_via_sql(
    session,
    tracked_datasets: DatasetTracker,
    workspace_id: str,
    dataset_id: str,
    table_name: str,
    count_expr: str = "*",
) -> int:
    """Query a dataset COUNT via roots-platform-analytics SQL.

    The dataset is named by id: Xylem resolves it from the catalogue for the
    caller's workspace, so the SQL must use the catalogue's table name.

    Args:
        session: MCP client session connected to roots-platform-analytics
        tracked_datasets: Deletes the SQL result Xylem persists, after the test
        workspace_id: The workspace the session runs in
        dataset_id: Dataset ID
        table_name: The dataset's table name in the catalogue
        count_expr: Expression inside COUNT(...) — e.g. ``"*"`` for row count,
            ``"feature_id"`` for non-null identities, ``"DISTINCT feature_id"``
            for unique identities. A missing column surfaces as a SQL error.

    Returns:
        The COUNT result. Raises AssertionError if the query errored (e.g. the
        column does not exist), which is itself a meaningful signal.
    """
    sql_result = await session.call_tool(
        name="RunSQLQuery",
        arguments={
            "datasets": [dataset_id],
            "sql_query": f'SELECT COUNT({count_expr}) as total FROM "{table_name}"',
        },
    )
    tracked_datasets.track_output(workspace_id, sql_result)

    if sql_result.isError:
        raise AssertionError(f"SQL query failed: {sql_result.content}")

    sql_text = get_mcp_text(sql_result)

    # Try multiple patterns for count extraction
    count_match = re.search(r"total\s*\n\s*\d+\s+(\d+)", sql_text)
    if count_match:
        return int(count_match.group(1))

    count_match = re.search(r"total[:\s]+(\d+)", sql_text, re.IGNORECASE)
    if count_match:
        return int(count_match.group(1))

    count_match = re.search(r"\|\s*total\s*\|.*?\|\s*(\d+)\s*\|", sql_text, re.DOTALL)
    if count_match:
        return int(count_match.group(1))

    raise AssertionError(f"Could not parse count from SQL result: {sql_text}")


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures(
    "require_xylem", "require_ogc_usgs", "require_roots_platform_analytics"
)
class TestOgcUsgsPagination:
    """Tests for OGC WFS pagination through USGS National Map.

    Validates the complete pagination flow:
    - Gateway routes request to OGC server
    - OGC server fetches capabilities and detects paging support
    - OGC server paginates through WFS using link-based navigation
    - Results persisted to S3 and registered in Xylem catalogue
    - Data queryable via SQL for verification
    """

    async def test_paginated_query_fetches_all_pages(
        self,
        xylem_mcp_url: str,
        xylem_url: str,
        roots_analytics_mcp_url: str,
        authenticated_client: httpx.AsyncClient,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_external: float,
        mcp_timeout_standard: float,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """OGC WFS pagination fetches all pages and persists complete dataset.

        This test validates:
        1. Tool discovery via gateway SearchTools
        2. Tool invocation triggers paginated WFS GetFeature requests
        3. Multiple pages fetched (verified via final count)
        4. A result landing on the cap reports a non-complete Ingest status
        5. Dataset registered in Xylem with correct metadata
        6. Data persisted to S3 as queryable Parquet
        7. Feature count matches expected (300 = 3 pages × 100 features)

        The USGS transportation Interstate layer has ~208,000 total features.
        With max_features=300 and page_size=100, we expect exactly
        300 features across 3 pages, validating pagination worked correctly.
        The cap, not the data, is what bounds that result, so this is also the
        one end-to-end check that the notice storage appends survives the
        gateway and reaches the agent.

        Note: Reduced from 1000/10 pages to avoid MCP client timeout issues.
        """
        # Continental US bbox covering the pagination layer's features
        us_bbox = "POLYGON((-125 24, -125 50, -66 50, -66 24, -125 24))"
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        dataset_id = None
        dataset_location = None

        # Phase 1: Invoke tool via gateway MCP
        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_external
        ) as session:
            # Step 1: Discover tool via SearchTools
            search_result = await session.call_tool(
                name="SearchTools",
                arguments={"query": PAGINATION_LAYER, "limit": 10},
            )

            result_text = get_mcp_text(search_result)
            assert "No tools found" not in result_text and result_text.strip(), (
                f"Tool not found. Ensure roots-geospatial-ogc-usgs is registered "
                f"with introspect=true and has discovered the {PAGINATION_LAYER} "
                f"layer."
            )

            tool_match = re.search(
                rf"\*\*([^*]*roots-geospatial-ogc-usgs[^*]*_{PAGINATION_LAYER})\*\*",
                result_text,
                re.IGNORECASE,
            )
            assert tool_match, (
                f"Expected tool roots-geospatial-ogc-usgs_{PAGINATION_LAYER} not found. "
                f"Search results: {result_text[:500]}"
            )

            tool_name = tool_match.group(1).strip()
            print(f"\n  Tool discovered: {tool_name}")

            # Step 2: Invoke tool (triggers paginated retrieval)
            # Use max_features=300 to limit to 3 pages (300/100 page_size)
            # This validates pagination while avoiding MCP client timeout issues
            invocation_start = time.monotonic()

            invoke_result = await session.call_tool(
                name=tool_name,
                arguments={"location": us_bbox, "max_features": EXPECTED_FEATURE_COUNT},
            )
            tracked_datasets.track_output(workspace_id, invoke_result)

            assert_tool_success(invoke_result, tool_name)
            transient = check_transient_error(invoke_result)
            if transient:
                pytest.skip(f"{tool_name}: {transient}")

            # Step 3: Extract dataset ID from response
            all_content = get_all_mcp_text(invoke_result)

            # OGC reports completeness in its Ingest status line, not the
            # row_cap truncation notice (roots/common/ingest_status.py). ~208k
            # matches is over the dataset limit, so this is a sample: no cursor.
            status = next(
                (
                    json.loads(line.removeprefix("Ingest status: "))
                    for text in all_content
                    for line in text.splitlines()
                    if line.startswith("Ingest status: ")
                ),
                None,
            )
            assert status is not None, f"No Ingest status line. Content: {all_content}"
            assert status["status"] in ("partial", "limit_reached"), (
                f"A result landing on the {EXPECTED_FEATURE_COUNT}-row cap is a "
                f"slice and must not report itself complete. Status: {status}"
            )
            assert status["rows"] == EXPECTED_FEATURE_COUNT

            dataset_id = persisted_dataset_id(invoke_result)
            assert dataset_id, f"No dataset ID in tool response. Content: {all_content}"
            print(f"  Dataset ID: {dataset_id}")

        # Step 4: Poll for dataset completion via REST API
        dataset_id, dataset_location, poll_time = await poll_for_dataset_completion(
            authenticated_client, xylem_url, dataset_id, workspace_id, MAX_POLL_ATTEMPTS
        )

        invocation_time = time.monotonic() - invocation_start

        assert dataset_location, f"Dataset {dataset_id} did not complete within timeout"
        assert dataset_location.startswith("s3://"), (
            f"Expected S3 location, got: {dataset_location}"
        )
        print(f"  S3 location: {dataset_location}")
        print(f"  Total time: {invocation_time:.2f}s")

        # Phase 2: Verify dataset metadata via REST API
        response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert response.status_code == 200, (
            f"Failed to get dataset metadata: {response.status_code} {response.text}"
        )

        dataset_meta = response.json()
        assert dataset_meta["status"] == "complete", (
            f"Expected status 'complete', got '{dataset_meta['status']}'"
        )
        assert dataset_meta["location"] == dataset_location, (
            f"Location mismatch: {dataset_meta['location']} != {dataset_location}"
        )
        print(f"  Dataset status: {dataset_meta['status']}")
        table_name = catalogue_table_name(dataset_meta)

        # Phase 3: Verify data via SQL query
        async with create_mcp_session(
            roots_analytics_mcp_url, auth_headers, mcp_timeout_standard
        ) as session:
            feature_count = await get_dataset_count_via_sql(
                session,
                tracked_datasets,
                workspace_id,
                dataset_id,
                table_name,
            )

            print(f"  Feature count (SQL): {feature_count}")

            # Validate pagination occurred:
            # - With page_size=100 and max_features=1000, we expect exactly 1000
            # - This proves 10 pages were fetched (1000/100)
            # - If pagination failed, we'd get only 100 (single page)
            assert feature_count == EXPECTED_FEATURE_COUNT, (
                f"Expected {EXPECTED_FEATURE_COUNT} features "
                f"(proving {EXPECTED_MIN_PAGES} pages fetched), "
                f"got {feature_count}. "
                f"If count is 100, pagination likely failed."
            )

            # Feature identity, end-to-end against the live server. The USGS
            # Interstate layer is served over WFS 2.0.0, whose feature identifier
            # (gml:id) discovery reads from the DescribeFeatureType schema and the
            # pipeline materializes into a `feature_id` column. This is the only
            # test that proves the spec-DECLARED identity is actually POPULATED by
            # the real server (the tradeoff we took on by dropping the probe): a
            # missing column errors the query; nulls or dupes fail the asserts.
            populated_ids = await get_dataset_count_via_sql(
                session,
                tracked_datasets,
                workspace_id,
                dataset_id,
                table_name,
                count_expr="feature_id",
            )
            distinct_ids = await get_dataset_count_via_sql(
                session,
                tracked_datasets,
                workspace_id,
                dataset_id,
                table_name,
                count_expr="DISTINCT feature_id",
            )
            assert populated_ids == feature_count, (
                f"feature_id must be populated for every row (WFS gml:id "
                f"materialized): {populated_ids} non-null of {feature_count}"
            )
            assert distinct_ids == feature_count, (
                f"feature_id must be a unique row identity: {distinct_ids} "
                f"distinct of {feature_count}"
            )

        print(
            f"\n  ✓ Pagination validated: {feature_count} features across "
            f"{feature_count // 100} pages"
        )
        print(f"  ✓ Feature identity: {distinct_ids} unique feature_id values")
