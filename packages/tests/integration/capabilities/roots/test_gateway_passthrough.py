"""End-to-end tests for gateway passthrough capabilities.

Tests the complete passthrough flow: discover external tools → invoke via
gateway passthrough → data persists to workspace → query persisted results.

This validates the core capability of invoking external MCP server tools
through the Xylem gateway and having results automatically persisted.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/roots/test_gateway_passthrough.py -v
"""

import time

import httpx
import pytest
from conftest import (
    GEOSPATIAL_SERVER_ID,
    POLL_INTERVAL_SECONDS,
    DatasetTracker,
    assert_tool_success,
    buffer_dataset_args,
    catalogue_table_name,
    check_transient_error,
    create_buffer_input,
    create_mcp_session,
    get_all_mcp_text,
    get_mcp_text,
    persisted_dataset_id,
    poll_for_dataset_completion,
    resolve_buffer_tool,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]

MAX_POLL_ATTEMPTS = 30  # 60 seconds max wait


@pytest.mark.usefixtures("require_xylem")
class TestToolDiscovery:
    """Tests for external tool discovery via gateway."""

    async def test_search_tools_returns_results(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
    ) -> None:
        """SearchTools returns results from registered servers."""
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_standard
        ) as session:
            result = await session.call_tool(
                name="SearchTools",
                arguments={"query": "query", "limit": 10},
            )

            assert not result.isError, f"SearchTools failed: {result.content}"
            result_text = get_mcp_text(result)
            assert result_text, "SearchTools should return text content"

            # Should indicate search was performed
            assert any(
                indicator in result_text.lower()
                for indicator in ["found", "tool", "no tools", "results"]
            ), f"Unexpected search result format: {result_text[:200]}"


# The subject here is Xylem's passthrough, not a connector, so the producer is
# in-cluster roots-geospatial-geoprocessing Buffer — a public upstream (ArcGIS) outage must
# not turn these red. ESRI's own passthrough is covered in components/roots/esri/.
@pytest.mark.usefixtures("require_xylem", "require_roots_geospatial_geoprocessing")
class TestPassthroughToolDiscovery:
    """Tests for passthrough tool discovery via gateway."""

    async def test_search_finds_registered_server_tool(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
    ) -> None:
        """SearchTools finds a registered server's tool by name."""
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_standard
        ) as session:
            result = await session.call_tool(
                name="SearchTools",
                arguments={
                    "query": "Buffer",
                    "server_id": GEOSPATIAL_SERVER_ID,
                    "limit": 10,
                },
            )

            assert not result.isError, f"SearchTools failed: {result.content}"
            result_text = get_mcp_text(result)
            assert "roots-geospatial-geoprocessing_Buffer" in result_text, (
                f"SearchTools did not find roots-geospatial-geoprocessing_Buffer: {result_text[:300]}"
            )


@pytest.mark.usefixtures("require_xylem", "require_roots_geospatial_geoprocessing")
class TestPassthroughInvocation:
    """Tests for invoking external tools via gateway passthrough."""

    @pytest.mark.flaky(reruns=2, reruns_delay=5)
    async def test_invoke_tool_via_passthrough(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        unique_id: str,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_external: float,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """Invoke a server tool through gateway passthrough.

        Passthrough tools use underscore separator (e.g., server-id_ToolName).
        This tests the full flow: search → discover → invoke.
        """
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        input_id = tracked_datasets.track(
            workspace_id,
            await create_buffer_input(
                authenticated_client,
                xylem_url,
                workspace_id,
                f"passthrough-invoke-{unique_id}",
            ),
        )

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_external
        ) as session:
            passthrough_tool_name = await resolve_buffer_tool(session)

            invoke_result = await session.call_tool(
                name=passthrough_tool_name,
                arguments=buffer_dataset_args(input_id, "Passthrough invocation test"),
            )
            tracked_datasets.track_output(workspace_id, invoke_result)

            assert_tool_success(invoke_result, passthrough_tool_name)

            invoke_text = get_mcp_text(invoke_result)
            assert any(
                word in invoke_text.lower()
                for word in [
                    "executed",
                    "result",
                    "features",
                    "retrieved",
                    "dataset",
                    "persisted",
                ]
            ), f"Unexpected result: {invoke_text[:200]}"


@pytest.mark.flaky(reruns=2, reruns_delay=5)
@pytest.mark.usefixtures(
    "require_xylem",
    "require_roots_geospatial_geoprocessing",
    "require_roots_platform_analytics",
)
class TestPassthroughPersistence:
    """Tests for data persistence after passthrough tool invocation."""

    async def test_passthrough_results_persist_to_workspace(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        unique_id: str,
        xylem_mcp_url: str,
        roots_analytics_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_external: float,
        mcp_timeout_standard: float,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """Passthrough tool results are persisted and queryable.

        This tests the complete async workflow:
        1. Invoke external tool via passthrough
        2. Poll ListWorkspaceDatasets until dataset transitions to COMPLETE
        3. Validate dataset metadata (location, schema)
        4. Query persisted data via roots-platform-analytics RunSQLQuery (through Xylem)

        Measures round-trip time from invocation to data availability.
        """
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        dataset_id = None
        dataset_location = None
        invocation_start = None

        input_id = tracked_datasets.track(
            workspace_id,
            await create_buffer_input(
                authenticated_client,
                xylem_url,
                workspace_id,
                f"passthrough-persist-{unique_id}",
            ),
        )

        # Phase 1: Invoke passthrough tool via xylem gateway
        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_external
        ) as session:
            # Step 1: Resolve the passthrough tool (server-scoped search).
            passthrough_tool_name = await resolve_buffer_tool(session)

            # Step 2: Invoke tool and track timing
            invocation_start = time.monotonic()

            invoke_result = await session.call_tool(
                name=passthrough_tool_name,
                arguments=buffer_dataset_args(input_id, "Passthrough persistence test"),
            )
            tracked_datasets.track_output(workspace_id, invoke_result)

            assert_tool_success(invoke_result, passthrough_tool_name)
            transient = check_transient_error(invoke_result)
            if transient:
                pytest.skip(f"{passthrough_tool_name}: {transient}")

            # Xylem registers the tool's output and returns the PREVIEW block
            # plus a "Result persisted to datastore: {dataset_id}" line.
            expected_dataset_id = persisted_dataset_id(invoke_result)
            if not expected_dataset_id:
                all_content = get_all_mcp_text(invoke_result)
                pytest.fail(
                    f"Passthrough response missing persisted dataset ID. "
                    f"Content: {[c[:200] for c in all_content]}"
                )

        # Step 3: Poll for dataset completion via REST API
        (
            dataset_id,
            dataset_location,
            poll_time,
        ) = await poll_for_dataset_completion(
            authenticated_client,
            xylem_url,
            expected_dataset_id,
            workspace_id,
            MAX_POLL_ATTEMPTS,
        )

        total_time = time.monotonic() - invocation_start

        if not dataset_location:
            timeout = MAX_POLL_ATTEMPTS * POLL_INTERVAL_SECONDS
            pytest.fail(
                f"Dataset did not complete within {timeout}s. "
                f"Expected ID: {expected_dataset_id}."
            )

        # Log timing for observability
        print(f"\n  Round-trip time: {total_time:.2f}s")
        print(f"  Poll time: {poll_time:.2f}s")
        print(f"  Dataset ID: {dataset_id}")
        print(f"  Location: {dataset_location}")

        # Step 4: Validate dataset metadata
        ws_id_underscored = workspace_id.replace("-", "_")
        assert (
            workspace_id in dataset_location or ws_id_underscored in dataset_location
        ), f"Dataset location should be under the workspace: {dataset_location}"

        # Step 5: Get and validate schema via MCP
        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_standard
        ) as session:
            schema_result = await session.call_tool(
                name="GetDatasetSchema",
                arguments={"dataset_id": dataset_id},
            )

            assert not schema_result.isError, (
                f"GetDatasetSchema failed: {schema_result.content}"
            )
            schema_text = get_mcp_text(schema_result)

            assert "column_name" in schema_text or "Column" in schema_text, (
                f"Schema should contain column info: {schema_text[:200]}"
            )

            # The internal storage location must never be exposed to the agent;
            # datasets are addressed by id/table_name and resolved gateway-side.
            assert "Location:" not in schema_text and "s3://" not in schema_text, (
                f"Schema must not leak the storage location: {schema_text[:200]}"
            )

            assert "Table Name" in schema_text or "table_name" in schema_text.lower(), (
                f"Schema should include table name: {schema_text[:200]}"
            )

        # Phase 2: Query via roots-platform-analytics (separate MCP session). The
        # gateway resolves the dataset id to the catalogue's reference, so the
        # SQL must name the table the catalogue gives it.
        if dataset_id and dataset_location:
            meta_response = await authenticated_client.get(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )
            assert meta_response.status_code == 200, meta_response.text
            meta = meta_response.json()
            table_name = catalogue_table_name(meta)

            async with create_mcp_session(
                roots_analytics_mcp_url, auth_headers, mcp_timeout_standard
            ) as session:
                sql_result = await session.call_tool(
                    name="RunSQLQuery",
                    arguments={
                        "datasets": [dataset_id],
                        "sql_query": f'SELECT COUNT(*) as total FROM "{table_name}"',
                    },
                )
                tracked_datasets.track_output(workspace_id, sql_result)

                assert not sql_result.isError, f"SQL query failed: {sql_result.content}"
                sql_text = get_mcp_text(sql_result)

                # Validate query returned results
                assert any(
                    indicator in sql_text
                    for indicator in ["Results", "total", "rows", "Query returned"]
                ), f"Expected query results with count, got: {sql_text[:200]}"

                print(f"  SQL query successful: {sql_text[:100]}...")
