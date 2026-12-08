"""Integration tests for Roots Text Analysis MCP server tools.

Tests session initialization and tool discovery against the live server
through Xylem's passthrough gateway MCP. Full StartDocumentAnalysis -> GetDocumentAnalysis round
trips need a real document in workspace S3 and a Textract-enabled AWS
account, so this suite pins the server contract (session, discovery, input
validation) rather than live Textract output.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/roots/text_analysis/ -v
"""

import pytest
from conftest import (
    MCP_TIMEOUT_STANDARD,
    DatasetTracker,
    create_mcp_session,
    get_all_mcp_text,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


class TestTextAnalysisMcpSession:
    """Tests for Text Analysis MCP session initialization."""

    async def test_session_initializes(
        self,
        require_roots_text_documents: None,
        roots_text_analysis_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """Text Analysis MCP session initializes successfully."""
        mcp_url = f"{roots_text_analysis_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            assert session is not None


class TestTextAnalysisToolDiscovery:
    """Tests for Text Analysis tool discovery."""

    async def test_lists_expected_tools(
        self,
        require_roots_text_documents: None,
        roots_text_analysis_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """Text Analysis server lists the document-analysis tools."""
        mcp_url = f"{roots_text_analysis_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            tools_result = await session.list_tools()

            assert tools_result.tools, "Text Analysis server should expose tools"

            tool_names = {t.name for t in tools_result.tools}
            expected_tools = {
                "StartDocumentAnalysis",
                "GetDocumentAnalysis",
                "AnalyzeDocument",
            }
            assert expected_tools.issubset(tool_names), (
                f"Missing tools: {expected_tools - tool_names}"
            )

            # Verify tools have descriptions
            for tool in tools_result.tools:
                assert tool.description, f"Tool {tool.name} should have a description"
                assert tool.inputSchema, f"Tool {tool.name} should have an input schema"


class TestStartDocumentAnalysisValidation:
    """Input validation runs server-side before any Textract call."""

    async def test_rejects_unsupported_document_type(
        self,
        require_roots_text_documents: None,
        roots_text_analysis_url: str,
        workspace_id: str,
        auth_token: str,
        test_dataset: dict,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """A non-document workspace object is rejected without starting a job.

        The document is a real parquet dataset in the caller's workspace, named
        by id: Xylem resolves its location from the catalogue, as it does for an
        agent, so the call reaches the tool's mime-type check rather than being
        refused for naming storage nobody can authorize.
        """
        mcp_url = f"{roots_text_analysis_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool(
                "StartDocumentAnalysis",
                {"document": test_dataset["id"], "feature_types": ["TABLES"]},
            )
            tracked_datasets.track_output(workspace_id, result)

            assert result.isError, "Parquet input must be rejected"
            text = " ".join(get_all_mcp_text(result))
            assert "Unsupported document type" in text
