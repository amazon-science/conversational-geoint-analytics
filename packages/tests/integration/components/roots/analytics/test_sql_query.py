"""Integration tests for Roots Analytics MCP server SQL query operations.

Tests MCP session initialization, tool listing, and RunSQLQuery tool invocation
against the real Roots Analytics service, reached through Xylem's passthrough
gateway MCP the way agents reach it.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/roots/analytics/ -v
"""

import httpx
import pytest
from conftest import (
    MCP_TIMEOUT_STANDARD,
    DatasetTracker,
    catalogue_table_name,
    create_mcp_session,
    get_mcp_text,
    persisted_dataset_id,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


class TestAnalyticsMcpSession:
    """Tests for Roots Analytics MCP session initialization."""

    async def test_session_initializes(
        self,
        require_roots_platform_analytics: None,
        roots_analytics_mcp_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """MCP session can be initialized with Roots Analytics."""
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            roots_analytics_mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            assert session is not None


class TestAnalyticsToolDiscovery:
    """Tests for Roots Analytics MCP tool discovery."""

    async def test_lists_sql_query_tool(
        self,
        require_roots_platform_analytics: None,
        roots_analytics_mcp_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """Roots Analytics exposes RunSQLQuery tool."""
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            roots_analytics_mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            tools_result = await session.list_tools()

            tool_names = {t.name for t in tools_result.tools}
            assert "RunSQLQuery" in tool_names, (
                f"RunSQLQuery not found. Available tools: {tool_names}"
            )

    async def test_run_sql_query_has_description(
        self,
        require_roots_platform_analytics: None,
        roots_analytics_mcp_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """RunSQLQuery tool has proper description."""
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            roots_analytics_mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            tools_result = await session.list_tools()

            sql_tool = next(
                (t for t in tools_result.tools if t.name == "RunSQLQuery"), None
            )
            assert sql_tool is not None
            assert sql_tool.description, "RunSQLQuery should have a description"
            assert "SQL" in sql_tool.description or "DuckDB" in sql_tool.description


class TestRunSQLQueryTool:
    """Tests for RunSQLQuery tool invocation."""

    async def test_run_sql_query_basic(
        self,
        require_xylem: None,
        require_roots_platform_analytics: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        roots_analytics_mcp_url: str,
        workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
        auth_token: str,
    ) -> None:
        """Execute basic SQL query against a dataset."""
        dataset_id = f"test_analytics_{unique_id}"

        # Create dataset via Xylem REST API
        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "data": sample_tabular_data,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert create_response.status_code in [201, 409], (
            f"Dataset creation failed: {create_response.text}"
        )

        # The catalogue record names the table the resolved reference carries
        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200
        dataset_meta = meta_response.json()
        assert dataset_meta.get("location"), "Dataset location not found"
        table = catalogue_table_name(dataset_meta)

        # MCP headers for workspace context
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }

        result_id: str | None = None
        try:
            async with create_mcp_session(
                roots_analytics_mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
            ) as session:
                result = await session.call_tool(
                    name="RunSQLQuery",
                    arguments={
                        "datasets": [dataset_id],
                        "sql_query": f'SELECT * FROM "{table}"',
                    },
                )
                # Xylem registers the query result; reap it with the input.
                result_id = persisted_dataset_id(result)

                assert not result.isError, f"SQL query failed: {result}"
                result_text = get_mcp_text(result)
                assert result_text, "Expected query results"
                # SELECT * must return every row — assert all three names are
                # present, not just one (the OR check passed if any single name
                # appeared, e.g. in an error blob).
                assert "Alice" in result_text, (
                    f"Alice missing from SELECT *: {result_text}"
                )
                assert "Bob" in result_text, f"Bob missing from SELECT *: {result_text}"
                assert "Charlie" in result_text, (
                    f"Charlie missing from SELECT *: {result_text}"
                )
        finally:
            for object_id in (result_id, dataset_id):
                if object_id:
                    await authenticated_client.delete(
                        f"{xylem_url}/datasets/{object_id}",
                        headers={"X-Fangorn-Workspace": workspace_id},
                    )

    async def test_run_sql_query_with_filter(
        self,
        require_xylem: None,
        require_roots_platform_analytics: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        roots_analytics_mcp_url: str,
        workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
        auth_token: str,
    ) -> None:
        """Execute SQL query with WHERE filter."""
        dataset_id = f"test_filter_{unique_id}"

        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "data": sample_tabular_data,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert create_response.status_code in [201, 409]

        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200, meta_response.text
        table = catalogue_table_name(meta_response.json())

        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }

        result_id: str | None = None
        try:
            async with create_mcp_session(
                roots_analytics_mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
            ) as session:
                result = await session.call_tool(
                    name="RunSQLQuery",
                    arguments={
                        "datasets": [dataset_id],
                        "sql_query": f'SELECT * FROM "{table}" WHERE score > 80',
                    },
                )
                # Xylem registers the query result; reap it with the input.
                result_id = persisted_dataset_id(result)

                assert not result.isError, f"SQL query failed: {result}"
                result_text = get_mcp_text(result)
                # WHERE score > 80 must INCLUDE Alice (85) and Bob (92) and
                # EXCLUDE Charlie (78). The old ``Alice or Bob`` check never
                # verified the filter excluded anything — a broken WHERE that
                # returned all rows would have passed.
                assert "Alice" in result_text, f"Alice (85) missing: {result_text}"
                assert "Bob" in result_text, f"Bob (92) missing: {result_text}"
                assert "Charlie" not in result_text, (
                    f"Charlie (78) should be filtered out by score > 80 but "
                    f"appears in results — the WHERE clause did not filter: "
                    f"{result_text}"
                )
        finally:
            for object_id in (result_id, dataset_id):
                if object_id:
                    await authenticated_client.delete(
                        f"{xylem_url}/datasets/{object_id}",
                        headers={"X-Fangorn-Workspace": workspace_id},
                    )

    async def test_run_sql_query_aggregation(
        self,
        require_xylem: None,
        require_roots_platform_analytics: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        roots_analytics_mcp_url: str,
        workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
        auth_token: str,
    ) -> None:
        """Execute SQL query with aggregation."""
        dataset_id = f"test_agg_{unique_id}"

        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "data": sample_tabular_data,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert create_response.status_code in [201, 409]

        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200, meta_response.text
        table = catalogue_table_name(meta_response.json())

        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }

        result_id: str | None = None
        try:
            async with create_mcp_session(
                roots_analytics_mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
            ) as session:
                result = await session.call_tool(
                    name="RunSQLQuery",
                    arguments={
                        "datasets": [dataset_id],
                        "sql_query": (
                            "SELECT COUNT(*) as cnt, AVG(score) as avg_score "
                            f'FROM "{table}"'
                        ),
                    },
                )
                # Xylem registers the query result; reap it with the input.
                result_id = persisted_dataset_id(result)

                assert not result.isError, f"SQL query failed: {result}"
                result_text = get_mcp_text(result)
                # COUNT(*) over the 3-row fixture is exactly 3, and AVG(score)
                # of (85, 92, 78) is 85. Assert the computed values, not just
                # that the digit "3" or the word "cnt" appears somewhere.
                assert "3" in result_text, (
                    f"Expected COUNT=3 in result: {result_text[:300]}"
                )
                assert "85" in result_text, (
                    f"Expected AVG(score)=85 in result: {result_text[:300]}"
                )
        finally:
            for object_id in (result_id, dataset_id):
                if object_id:
                    await authenticated_client.delete(
                        f"{xylem_url}/datasets/{object_id}",
                        headers={"X-Fangorn-Workspace": workspace_id},
                    )


class TestRunSQLQueryErrorHandling:
    """RunSQLQuery error paths must surface STRUCTURED errors, not crash.

    These cover a real class of bug: a caller (including the lineage test)
    passing the wrong argument name or invalid SQL. The tool must return a
    clean, observable error rather than dropping the connection or returning
    a generic 500 — and a bad query must NOT be reported as success.
    """

    @pytest.mark.failure_mode
    async def test_missing_sql_query_arg_is_rejected(
        self,
        require_roots_platform_analytics: None,
        roots_analytics_mcp_url: str,
        workspace_id: str,
        auth_token: str,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """Omitting the required `sql_query` arg yields a structured error.

        The lineage test once passed `query=` instead of `sql_query=` and no
        test caught the resulting validation error. This locks that down.
        """
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            roots_analytics_mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool(
                name="RunSQLQuery",
                arguments={"datasets": [], "query": "SELECT 1"},  # wrong key
            )
            tracked_datasets.track_output(workspace_id, result)
            assert result.isError, (
                "Missing required sql_query arg must be a structured error, "
                f"got success: {get_mcp_text(result)[:300]}"
            )
            text = get_mcp_text(result).lower()
            assert "sql_query" in text or "required" in text or "field" in text, (
                f"Error should name the missing field: {get_mcp_text(result)[:300]}"
            )

    @pytest.mark.failure_mode
    async def test_syntax_error_returns_structured_error(
        self,
        require_xylem: None,
        require_roots_platform_analytics: None,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        roots_analytics_mcp_url: str,
        workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
        auth_token: str,
    ) -> None:
        """Malformed SQL surfaces an error, not a false success."""
        dataset_id = f"test_syntaxerr_{unique_id}"
        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "data": sample_tabular_data,
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert create_response.status_code in [201, 409]
        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200, meta_response.text
        table = catalogue_table_name(meta_response.json())

        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        result_id: str | None = None
        try:
            async with create_mcp_session(
                roots_analytics_mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
            ) as session:
                result = await session.call_tool(
                    name="RunSQLQuery",
                    arguments={
                        "datasets": [dataset_id],
                        # Deliberately broken SQL.
                        "sql_query": f'SELEKT * FORM "{table}"',
                    },
                )
                # Xylem registers the query result; reap it with the input.
                result_id = persisted_dataset_id(result)
                assert result.isError, (
                    "A SQL syntax error must surface as an error, not success: "
                    f"{get_mcp_text(result)[:300]}"
                )
        finally:
            for object_id in (result_id, dataset_id):
                if object_id:
                    await authenticated_client.delete(
                        f"{xylem_url}/datasets/{object_id}",
                        headers={"X-Fangorn-Workspace": workspace_id},
                    )
