"""Integration tests for Xylem MCP protocol operations.

Tests MCP session initialization, tool listing, and tool invocation
against real Xylem service.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/xylem/test_mcp.py -v
"""

import httpx
import pytest
from conftest import (
    catalogue_table_name,
    create_mcp_session,
    get_mcp_text,
    persisted_dataset_id,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


@pytest.mark.usefixtures("require_xylem")
class TestMcpSession:
    """Tests for MCP session initialization."""

    async def test_mcp_session_initializes(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
    ) -> None:
        """MCP session can be initialized with Xylem."""
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_standard
        ) as session:
            assert session is not None


@pytest.mark.usefixtures("require_xylem")
class TestMcpToolListing:
    """Tests for MCP tool discovery."""

    async def test_core_tools_available(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
    ) -> None:
        """Core Xylem tools are available."""
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_standard
        ) as session:
            tools_result = await session.list_tools()

            tool_names = {t.name for t in tools_result.tools}
            assert len(tool_names) > 0, "Expected at least one tool"

            # Core tools that should always be present on xylem-workspace
            # Note: RunSQLQuery is now on roots-platform-analytics server
            expected_tools = {
                "ListWorkspaceDatasets",
                "GetDatasetSchema",
                "SearchTools",
            }

            missing = expected_tools - tool_names
            assert not missing, f"Missing expected tools: {missing}"


@pytest.mark.usefixtures("require_xylem")
class TestMcpToolInvocation:
    """Tests for MCP tool invocation."""

    async def test_list_workspace_datasets(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        xylem_mcp_url: str,
        workspace_id: str,
        unique_id: str,
        auth_token: str,
        mcp_timeout_standard: float,
    ) -> None:
        """ListWorkspaceDatasets returns a listing that includes a known dataset.

        Round-trips a real dataset: we create one via REST, then assert its ID
        appears in the MCP listing. A substring like ``"datasets" in text`` would
        also pass on an error blob (e.g. "No datasets found" or a stack trace
        mentioning datasets); asserting the specific created ID proves the tool
        actually enumerated the workspace.
        """
        dataset_id = f"test-mcp-list-{unique_id}"
        create_response = await authenticated_client.post(
            f"{xylem_url}/datasets",
            json={
                "dataset_id": dataset_id,
                "source": "integration-test",
                "data": [{"id": 1, "name": "alpha"}],
            },
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert create_response.status_code == 201, (
            f"Setup create failed ({create_response.status_code}): "
            f"{create_response.text}"
        )

        try:
            auth_headers = {
                "Authorization": f"Bearer {auth_token}",
                "X-Fangorn-Workspace": workspace_id,
            }
            async with create_mcp_session(
                xylem_mcp_url, auth_headers, mcp_timeout_standard
            ) as session:
                result = await session.call_tool(
                    name="ListWorkspaceDatasets",
                    arguments={},
                )

                assert not result.isError, f"Tool call failed: {result}"
                assert result.content, "Expected content in result"

                result_text = get_mcp_text(result)
                # The dataset we just created MUST be in the listing.
                assert dataset_id in result_text, (
                    f"Created dataset {dataset_id} not found in "
                    f"ListWorkspaceDatasets output: {result_text[:500]}"
                )
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

    async def test_search_tools(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
    ) -> None:
        """Invoke SearchTools tool and validate results.

        SearchTools requires auth - validates actual tool results returned.
        """
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_standard
        ) as session:
            result = await session.call_tool(
                name="SearchTools",
                arguments={"query": "dataset", "limit": 10},
            )

            assert not result.isError, f"Tool call failed: {result}"

            result_text = get_mcp_text(result)
            # SearchTools formats hits as 'Found N tool(s) matching ...' followed
            # by '- **server_id.tool_name**' entries (see api/mcp/server.py). The
            # gateway has tools registered, so a 'dataset' query MUST match at
            # least one. Parse the count and require a real tool entry — the old
            # "'tool' in text" check passed on any error blob containing the word.
            import re  # noqa: PLC0415

            match = re.search(r"Found (\d+) tool\(s\)", result_text)
            assert match, (
                f"SearchTools did not return a 'Found N tool(s)' listing: "
                f"{result_text[:300]}"
            )
            assert int(match.group(1)) >= 1, (
                f"SearchTools matched zero tools for 'dataset' despite a populated "
                f"gateway: {result_text[:300]}"
            )
            assert "**" in result_text, (
                f"SearchTools listing has no '**tool**' entry markup: "
                f"{result_text[:300]}"
            )

    async def test_get_dataset_schema(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        xylem_mcp_url: str,
        workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
        auth_token: str,
        mcp_timeout_standard: float,
    ) -> None:
        """Invoke GetDatasetSchema tool and validate schema information.

        Creates a dataset, then retrieves its schema via MCP.
        """
        dataset_id = f"test-schema-{unique_id}"

        # Create dataset first via REST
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

        mcp_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        try:
            async with create_mcp_session(
                xylem_mcp_url, mcp_headers, mcp_timeout_standard
            ) as session:
                result = await session.call_tool(
                    name="GetDatasetSchema",
                    arguments={"dataset_id": dataset_id},
                )

                assert not result.isError, f"Tool call failed: {result}"
                assert result.content, "Expected content in result"

                result_text = get_mcp_text(result)
                assert "Error" not in result_text, f"Tool returned error: {result_text}"
                assert "Schema" in result_text, (
                    f"Expected schema info, got: {result_text[:200]}"
                )
                assert any(
                    col in result_text.lower()
                    for col in ["id", "name", "city", "score"]
                ), f"Expected column names in schema, got: {result_text[:300]}"
        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

    async def test_get_dataset_schema_not_found(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
    ) -> None:
        """GetDatasetSchema returns error for non-existent dataset."""
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_standard
        ) as session:
            result = await session.call_tool(
                name="GetDatasetSchema",
                arguments={"dataset_id": "nonexistent-dataset-12345"},
            )

            assert result.content, "Expected error content"
            result_text = get_mcp_text(result)
            assert "not found" in result_text.lower() or "Error" in result_text, (
                f"Expected 'not found' error, got: {result_text[:200]}"
            )

    async def test_list_registered_servers(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
    ) -> None:
        """Invoke ListRegisteredServers tool and validate results.

        ListRegisteredServers requires auth - validates server listing.
        """
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_standard
        ) as session:
            result = await session.call_tool(
                name="ListRegisteredServers",
                arguments={},
            )

            assert not result.isError, f"Tool call failed: {result}"
            assert result.content, "Expected content in result"

            result_text = get_mcp_text(result)
            assert (
                "Registered MCP Servers" in result_text
                or "No MCP servers" in result_text
            ), f"Expected server listing format, got: {result_text[:200]}"


@pytest.mark.usefixtures("require_xylem", "require_roots_platform_analytics")
class TestMcpSqlQuery:
    """Tests for SQL query via roots-platform-analytics, through Xylem's gateway MCP."""

    async def test_run_sql_query(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        roots_analytics_mcp_url: str,
        workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
        auth_token: str,
        mcp_timeout_standard: float,
    ) -> None:
        """Invoke RunSQLQuery tool on roots-platform-analytics against a dataset.

        Validates the full flow: create dataset via REST, query via MCP,
        verify actual data is returned.
        """
        dataset_id = f"test-sql-{unique_id}"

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

        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200, (
            f"Failed to get dataset metadata: {meta_response.text}"
        )
        dataset_meta = meta_response.json()
        assert dataset_meta.get("location"), "Dataset location not found in metadata"
        # The table name the gateway's resolved reference carries for this id.
        table_name = catalogue_table_name(dataset_meta)

        mcp_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        result_id: str | None = None
        try:
            async with create_mcp_session(
                roots_analytics_mcp_url, mcp_headers, mcp_timeout_standard
            ) as session:
                result = await session.call_tool(
                    name="RunSQLQuery",
                    arguments={
                        "datasets": [dataset_id],
                        "sql_query": f'SELECT * FROM "{table_name}" LIMIT 5',
                    },
                )
                # Xylem registers the query result; reap it with the input.
                result_id = persisted_dataset_id(result)

                assert not result.isError, f"SQL query failed: {result}"
                result_text = get_mcp_text(result)
                assert result_text, "Expected query results"

                # SELECT * LIMIT 5 over the 3-row fixture returns every row,
                # so all three names must appear — not just one. The old
                # `any(...)` passed if a single row leaked through.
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
