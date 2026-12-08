"""End-to-end tests for data lifecycle capabilities.

Tests the complete data lifecycle: Create → Query → Transform → Delete
across REST API and MCP interfaces.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/test_data_lifecycle.py -v
"""

import httpx
import pytest
from conftest import (
    catalogue_table_name,
    create_mcp_session,
    get_mcp_text,
    persisted_dataset_id,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]


class TestDataLifecycle:
    """End-to-end data lifecycle tests."""

    async def test_create_query_delete_via_rest(
        self,
        require_core_stack: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
    ) -> None:
        """Complete lifecycle via REST API: create, query, delete."""
        dataset_id = f"lifecycle-rest-{unique_id}"

        # Step 1: Create dataset
        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "capability-test",
                "title": "Lifecycle Test Dataset",
                "data": sample_tabular_data,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert create_response.status_code in [201, 409], (
            f"Create failed: {create_response.text}"
        )

        try:
            # Step 2: Verify exists via metadata endpoint
            get_response = await authenticated_client.get(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

            assert get_response.status_code == 200
            meta = get_response.json()
            assert meta["id"] == dataset_id

            # Step 3: Retrieve data via REST data endpoint
            data_response = await authenticated_client.get(
                f"{xylem_url}/datasets/{dataset_id}/data",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

            assert data_response.status_code == 200, (
                f"Data retrieval failed: {data_response.text}"
            )
            data_result = data_response.json()
            assert data_result["dataset_id"] == dataset_id
            assert "data" in data_result

        finally:
            # Step 4: Delete
            delete_response = await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

            assert delete_response.status_code in [200, 204, 404]

            # Step 5: Verify deleted
            verify_response = await authenticated_client.get(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

            assert verify_response.status_code == 404

    async def test_create_rest_query_mcp(
        self,
        require_core_stack: None,
        require_roots_platform_analytics: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        xylem_mcp_url: str,
        roots_analytics_mcp_url: str,
        workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
        auth_token: str,
        mcp_timeout_standard: float,
    ) -> None:
        """Create via REST, list via xylem MCP, query roots-platform-analytics via Xylem.

        Tests the cross-service data lifecycle:
        1. Create dataset via REST API
        2. List datasets via xylem MCP (validates persistence)
        3. Query data via roots-platform-analytics through Xylem's gateway MCP (validates
           data access)
        """
        dataset_id = f"lifecycle-mixed-{unique_id}"

        # Step 1: Create via REST
        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "capability-test",
                "data": sample_tabular_data,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert create_response.status_code in [201, 409], (
            f"Create failed: {create_response.text}"
        )

        # The gateway resolves the id to the catalogue's reference, so the SQL
        # must name the table that reference carries.
        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200, (
            f"Failed to get dataset metadata: {meta_response.text}"
        )
        dataset_meta = meta_response.json()
        table_name = catalogue_table_name(dataset_meta)
        assert dataset_meta.get("location"), "Dataset location not found in metadata"

        result_id: str | None = None
        try:
            # Step 2: List datasets via xylem MCP (validates persistence)
            auth_headers = {
                "Authorization": f"Bearer {auth_token}",
                "X-Fangorn-Workspace": workspace_id,
            }
            async with create_mcp_session(
                xylem_mcp_url, auth_headers, mcp_timeout_standard
            ) as session:
                list_result = await session.call_tool(
                    name="ListWorkspaceDatasets",
                    arguments={},
                )

                assert not list_result.isError, f"List failed: {list_result.content}"
                list_text = get_mcp_text(list_result)
                assert dataset_id in list_text, (
                    f"Created dataset {dataset_id} not found in listing: "
                    f"{list_text[:300]}"
                )

            # Step 3: Query data via roots-platform-analytics, through Xylem's gateway MCP
            async with create_mcp_session(
                roots_analytics_mcp_url, auth_headers, mcp_timeout_standard
            ) as session:
                query_result = await session.call_tool(
                    name="RunSQLQuery",
                    arguments={
                        "datasets": [dataset_id],
                        "sql_query": f'SELECT * FROM "{table_name}" LIMIT 5',
                    },
                )

                # Xylem registers the query result; reap it with the input.
                result_id = persisted_dataset_id(query_result)
                assert not query_result.isError, (
                    f"SQL query failed: {query_result.content}"
                )
                result_text = get_mcp_text(query_result)
                assert result_text, "Expected query results"

                # SELECT * LIMIT 5 over 3 rows returns ALL of them — so every
                # name must be present, not just one. The old `any(...)` passed
                # if a single row leaked through.
                missing = [
                    name
                    for name in ("Alice", "Bob", "Charlie")
                    if name not in result_text
                ]
                assert not missing, (
                    f"Query result missing rows {missing}: {result_text[:300]}"
                )

        finally:
            for object_id in (result_id, dataset_id):
                if object_id:
                    await authenticated_client.delete(
                        f"{xylem_url}/datasets/{object_id}",
                        headers={"X-Fangorn-Workspace": workspace_id},
                    )


class TestDataTransformation:
    """Tests for data transformation capabilities."""

    async def test_sql_aggregation(
        self,
        require_core_stack: None,
        require_roots_platform_analytics: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        roots_analytics_mcp_url: str,
        workspace_id: str,
        unique_id: str,
        auth_token: str,
        mcp_timeout_standard: float,
    ) -> None:
        """SQL aggregation queries work correctly."""
        dataset_id = f"transform-agg-{unique_id}"

        # Create dataset with numeric data
        data = [
            {"category": "A", "value": 10},
            {"category": "A", "value": 20},
            {"category": "B", "value": 30},
            {"category": "B", "value": 40},
        ]

        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "capability-test",
                "data": data,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )

        assert create_response.status_code in [201, 409]

        # The gateway resolves the id to the catalogue's reference, so the SQL
        # must name the table that reference carries.
        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200
        dataset_meta = meta_response.json()
        table_name = catalogue_table_name(dataset_meta)
        assert dataset_meta.get("location"), "Dataset location not found"

        result_id: str | None = None
        try:
            mcp_headers = {
                "Authorization": f"Bearer {auth_token}",
                "X-Fangorn-Workspace": workspace_id,
            }
            async with create_mcp_session(
                roots_analytics_mcp_url, mcp_headers, mcp_timeout_standard
            ) as session:
                # Run aggregation query via roots-platform-analytics
                result = await session.call_tool(
                    name="RunSQLQuery",
                    arguments={
                        "datasets": [dataset_id],
                        "sql_query": f"""
                            SELECT category, SUM(value) as total
                            FROM "{table_name}"
                            GROUP BY category
                            ORDER BY category
                        """,
                    },
                )

                # Xylem registers the query result; reap it with the input.
                result_id = persisted_dataset_id(result)
                assert not result.isError, f"Query failed: {result.content}"
                result_text = get_mcp_text(result)
                # Verify the aggregation is mathematically correct, not just
                # that a category letter appears. A=10+20=30, B=30+40=70.
                # The old `"A" in text or "B" in text` passed even if SUM was
                # wrong or the query returned nothing.
                assert "30" in result_text, (
                    f"Expected SUM(A)=30 in aggregation result: {result_text[:300]}"
                )
                assert "70" in result_text, (
                    f"Expected SUM(B)=70 in aggregation result: {result_text[:300]}"
                )

        finally:
            for object_id in (result_id, dataset_id):
                if object_id:
                    await authenticated_client.delete(
                        f"{xylem_url}/datasets/{object_id}",
                        headers={"X-Fangorn-Workspace": workspace_id},
                    )
