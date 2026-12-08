"""Integration tests for structured error code propagation.

Tests that error codes flow correctly across services:
- Roots servers return structured error_code in JSON responses
- Gateway extracts error_code from tool responses
- Error codes match expected values for known failure scenarios

These tests verify the implementation of docs/roadmap/structured-error-codes.md.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/test_error_code_propagation.py -v
"""

import json

import httpx
import pytest
from conftest import (
    DatasetTracker,
    catalogue_table_name,
    create_mcp_session,
    extract_error_code,
    get_mcp_text,
    xylem_gateway_mcp_url,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.capability, pytest.mark.failure_mode]


def extract_error_message(result) -> str | None:
    """Extract error message from MCP tool result.

    Args:
        result: MCP CallToolResult from session.call_tool()

    Returns:
        Error message string if present, None otherwise
    """
    if not result.content:
        return None

    for content_item in result.content:
        text = getattr(content_item, "text", "") or ""
        if not text:
            continue

        # Try direct JSON parse first
        try:
            data = json.loads(text)
            if isinstance(data, dict) and "message" in data:
                return data["message"]
        except json.JSONDecodeError:
            pass

        # Try to extract JSON from wrapped error message
        if "message" in text:
            start = text.find("{")
            end = text.rfind("}") + 1
            if start != -1 and end > start:
                try:
                    data = json.loads(text[start:end])
                    if isinstance(data, dict) and "message" in data:
                        return data["message"]
                except json.JSONDecodeError:
                    pass

    return None


@pytest.mark.usefixtures("require_xylem", "require_roots_platform_analytics")
class TestAnalyticsErrorCodes:
    """Tests for error code propagation from roots-platform-analytics.

    These tests verify that roots-platform-analytics properly sets isError=True
    and includes structured error_code in the response when errors occur.
    """

    async def test_schema_mismatch_returns_error_code(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        roots_analytics_mcp_url: str,
        workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
        auth_token: str,
        mcp_timeout_standard: float,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """Query with invalid column returns SCHEMA_MISMATCH error code.

        Verifies that DuckDB catalog/binder errors are mapped to
        SCHEMA_MISMATCH, isError=True is set, and error_code is in response.
        """
        dataset_id = f"test-schema-error-{unique_id}"

        # Create dataset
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

        # The gateway resolves the id to the catalogue's reference, so the SQL
        # must name the table that reference carries.
        meta_response = await authenticated_client.get(
            f"{xylem_url}/datasets/{dataset_id}",
            headers={"X-Fangorn-Workspace": workspace_id},
        )
        assert meta_response.status_code == 200
        assert meta_response.json().get("location"), "Dataset location required"
        table_name = catalogue_table_name(meta_response.json())

        mcp_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        try:
            async with create_mcp_session(
                roots_analytics_mcp_url, mcp_headers, mcp_timeout_standard
            ) as session:
                # Query with non-existent column
                result = await session.call_tool(
                    name="RunSQLQuery",
                    arguments={
                        "datasets": [dataset_id],
                        "sql_query": f'SELECT nonexistent_column FROM "{table_name}"',
                    },
                )
                tracked_datasets.track_output(workspace_id, result)

                # Should be an error with isError=True
                assert result.isError, (
                    f"Expected isError=True for invalid column query, got: {result}"
                )

                # Extract and verify error code from JSON content
                error_code = extract_error_code(result)
                assert error_code is not None, (
                    f"Expected error_code in response, got: {get_mcp_text(result)[:300]}"
                )
                assert error_code == "SCHEMA_MISMATCH", (
                    f"Expected SCHEMA_MISMATCH, got: {error_code}"
                )

                # Verify error message is present
                error_message = extract_error_message(result)
                assert error_message is not None, "Expected error message"
                assert (
                    "nonexistent_column" in error_message.lower()
                    or "column" in error_message.lower()
                ), f"Expected column reference in error: {error_message}"

        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

    async def test_empty_datasets_returns_query_error(
        self,
        roots_analytics_mcp_url: str,
        workspace_id: str,
        auth_token: str,
        mcp_timeout_standard: float,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """Query with no datasets returns QUERY_ERROR code with isError=True."""
        mcp_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            roots_analytics_mcp_url, mcp_headers, mcp_timeout_standard
        ) as session:
            # Query with empty datasets list
            result = await session.call_tool(
                name="RunSQLQuery",
                arguments={
                    "datasets": [],
                    "sql_query": 'SELECT * FROM "nonexistent_table"',
                },
            )
            tracked_datasets.track_output(workspace_id, result)

            # Should be an error with isError=True
            assert result.isError, (
                f"Expected isError=True for empty datasets, got: {result}"
            )

            # Error code should be in JSON content
            error_code = extract_error_code(result)
            assert error_code is not None, (
                f"Expected error_code in response, got: {get_mcp_text(result)[:300]}"
            )
            assert error_code == "QUERY_ERROR", (
                f"Expected QUERY_ERROR for empty datasets, got: {error_code}"
            )


@pytest.mark.usefixtures("require_xylem")
class TestGatewayErrorCodeExtraction:
    """Tests for gateway extracting error codes from tool responses."""

    async def test_get_dataset_schema_not_found_has_error_info(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
    ) -> None:
        """GetDatasetSchema for nonexistent dataset returns error info.

        Tests that xylem-workspace tools return meaningful error content
        when datasets don't exist.
        """
        mcp_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            xylem_mcp_url, mcp_headers, mcp_timeout_standard
        ) as session:
            result = await session.call_tool(
                name="GetDatasetSchema",
                arguments={"dataset_id": "nonexistent-dataset-xyz"},
            )

            # The tool returns a specific, actionable not-found message naming
            # the missing dataset (see api/mcp/server.py). Assert that precise
            # contract — the old ``"not found" OR "error"`` passed on virtually
            # any text containing the word "error", including unrelated failures.
            result_text = get_mcp_text(result)
            assert result_text, "Expected error content"
            assert "not found" in result_text.lower(), (
                f"Expected a 'not found' message, got: {result_text[:200]}"
            )
            assert "nonexistent-dataset-xyz" in result_text, (
                f"Not-found message does not name the missing dataset: "
                f"{result_text[:200]}"
            )


@pytest.mark.usefixtures("require_xylem", "require_roots_platform_analytics")
class TestErrorCodeCategories:
    """Tests verifying error codes match expected categories."""

    async def test_query_error_for_syntax_error(
        self,
        authenticated_client: httpx.AsyncClient,
        xylem_url: str,
        roots_analytics_mcp_url: str,
        workspace_id: str,
        unique_id: str,
        sample_tabular_data: list[dict],
        auth_token: str,
        mcp_timeout_standard: float,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """SQL syntax error returns SCHEMA_MISMATCH or QUERY_ERROR with isError=True.

        DuckDB reports syntax errors as binder/catalog errors, which map
        to SCHEMA_MISMATCH or QUERY_ERROR depending on the specific error.
        """
        dataset_id = f"test-syntax-error-{unique_id}"

        # Create dataset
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
        assert meta_response.status_code == 200
        table_name = catalogue_table_name(meta_response.json())

        mcp_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        try:
            async with create_mcp_session(
                roots_analytics_mcp_url, mcp_headers, mcp_timeout_standard
            ) as session:
                # Malformed SQL with typos
                result = await session.call_tool(
                    name="RunSQLQuery",
                    arguments={
                        "datasets": [dataset_id],
                        "sql_query": f'SELEKT * FORM "{table_name}"',  # Intentional typos
                    },
                )
                tracked_datasets.track_output(workspace_id, result)

                # Should be an error with isError=True
                assert result.isError, (
                    f"Expected isError=True for malformed SQL, got: {result}"
                )

                error_code = extract_error_code(result)
                assert error_code is not None, (
                    f"Expected error_code, got: {get_mcp_text(result)[:300]}"
                )
                # Syntax errors should be QUERY_ERROR or SCHEMA_MISMATCH
                assert error_code in ["QUERY_ERROR", "SCHEMA_MISMATCH"], (
                    f"Expected QUERY_ERROR or SCHEMA_MISMATCH, got: {error_code}"
                )

        finally:
            await authenticated_client.delete(
                f"{xylem_url}/datasets/{dataset_id}",
                headers={"X-Fangorn-Workspace": workspace_id},
            )

    async def test_tool_call_without_workspace_header_is_refused(
        self,
        xylem_url: str,
        auth_token: str,
    ) -> None:
        """An identity token that names no workspace is refused before any tool.

        Warden never picks a workspace for the caller, so the MCP auth layer
        answers 403 with ``WORKSPACE_REQUIRED`` — distinct from a membership
        denial, so a client can tell "send the header" from "not yours".
        """
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                xylem_gateway_mcp_url(xylem_url),
                headers={
                    "Authorization": f"Bearer {auth_token}",
                    "Accept": "application/json, text/event-stream",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "integration", "version": "0"},
                    },
                },
            )

        assert response.status_code == 403, response.text
        assert response.json()["error_code"] == "WORKSPACE_REQUIRED"


@pytest.mark.usefixtures("require_ogc_usgs")
class TestOgcErrorCodes:
    """Tests for error code propagation from OGC servers."""

    async def test_ogc_invalid_layer_returns_clear_not_found(
        self,
        ogc_usgs_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_external: float,
    ) -> None:
        """OGC GetLayerInfo for an unknown layer returns a clear not-found message.

        The OGC server's contract for an unknown layer is a GRACEFUL, actionable
        message (not a structured error_code — that is its real behaviour, see
        roots/ogc). The original test guarded its only assertion behind
        ``if isError: if error_code:`` and so asserted nothing on the actual
        not-found path. Here we assert the concrete contract: the response names
        the bad layer and points the caller at tool discovery.
        """
        ogc_mcp_url = ogc_usgs_url.rstrip("/") + "/mcp"
        mcp_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            ogc_mcp_url, mcp_headers, mcp_timeout_external
        ) as session:
            tool_names = {t.name for t in (await session.list_tools()).tools}
            assert "GetLayerInfo" in tool_names, (
                f"Expected GetLayerInfo on the OGC server; got {sorted(tool_names)}"
            )

            result = await session.call_tool(
                name="GetLayerInfo",
                arguments={"typename": "nonexistent:bogus_layer_xyz"},
            )

            # The server handles an unknown layer gracefully and names it.
            text = " ".join(
                getattr(c, "text", "") or "" for c in (result.content or [])
            )
            assert "nonexistent:bogus_layer_xyz" in text, (
                f"Not-found response does not reference the bad layer: {text}"
            )
            assert "not found" in text.lower(), (
                f"Expected a clear 'not found' message for an unknown layer: {text}"
            )
