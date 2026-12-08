"""Integration tests for Roots KServe inspection MCP server.

Tests KServe inspection tools (ListEndpoints, GetEndpoint) against the
live k3s cluster.  Inference itself lives on the capability surface
(``roots-mlops-capabilities_{name}``) via the transport layer — those tests
live under ``capabilities/mlops/test_capability_build_lifecycle.py``.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/roots/kserve/ -v
"""

import pytest
from conftest import (
    MCP_TIMEOUT_STANDARD,
    assert_tool_success,
    create_mcp_session,
    get_all_mcp_text,
    get_mcp_text,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.component]


class TestKServeMcpSession:
    """Tests for KServe MCP session initialization."""

    async def test_session_initializes(
        self,
        require_roots_mlops_kserve: None,
        roots_kserve_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """KServe MCP session initializes successfully."""
        mcp_url = f"{roots_kserve_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            assert session is not None


class TestKServeToolDiscovery:
    """Tests for KServe tool discovery."""

    async def test_lists_expected_tools(
        self,
        require_roots_mlops_kserve: None,
        roots_kserve_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """KServe server lists expected inference tools."""
        mcp_url = f"{roots_kserve_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            tools_result = await session.list_tools()

            assert tools_result.tools, "KServe server should expose tools"

            tool_names = {t.name for t in tools_result.tools}
            expected_tools = {
                "ListEndpoints",
                "GetEndpoint",
            }
            assert expected_tools.issubset(tool_names), (
                f"Missing tools: {expected_tools - tool_names}"
            )

            for tool in tools_result.tools:
                assert tool.description, f"Tool {tool.name} should have a description"
                assert tool.inputSchema, f"Tool {tool.name} should have an input schema"

    async def test_no_unexpected_tools(
        self,
        require_roots_mlops_kserve: None,
        roots_kserve_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """KServe server exposes only its designated tools."""
        mcp_url = f"{roots_kserve_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            tools_result = await session.list_tools()

            tool_names = {t.name for t in tools_result.tools}
            allowed_tools = {
                "ListEndpoints",
                "GetEndpoint",
            }
            unexpected = tool_names - allowed_tools
            assert not unexpected, f"Unexpected tools on kserve server: {unexpected}"


class TestListEndpointsTool:
    """Tests for the ListEndpoints tool."""

    async def test_list_endpoints_returns_response(
        self,
        require_roots_mlops_kserve: None,
        roots_kserve_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """ListEndpoints returns a valid response (may be empty without models deployed)."""
        mcp_url = f"{roots_kserve_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool(
                name="ListEndpoints",
                arguments={},
            )

            assert_tool_success(result, "ListEndpoints")

            text = get_mcp_text(result)
            assert text, "ListEndpoints should return text content"
            # Both states mention "endpoint": an empty cluster returns a "no
            # endpoints" message, a populated one a listing/table. The old ``"no "``
            # alternative matched almost any prose (e.g. "now", "none of"), so it
            # accepted error blobs — require the domain word instead.
            assert "endpoint" in text.lower(), (
                f"ListEndpoints response does not mention endpoints: {text[:300]}"
            )


class TestGetEndpointTool:
    """Tests for the GetEndpoint tool."""

    async def test_get_nonexistent_endpoint_returns_error(
        self,
        require_roots_mlops_kserve: None,
        roots_kserve_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """GetEndpoint returns an error for a nonexistent endpoint."""
        mcp_url = f"{roots_kserve_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool(
                name="GetEndpoint",
                arguments={"endpoint_name": "nonexistent-model-xyz"},
            )

            assert result.isError, "GetEndpoint should fail for nonexistent endpoint"
            err_text = get_all_mcp_text(result)
            assert err_text, "Error should include message"

    async def test_get_endpoint_requires_name(
        self,
        require_roots_mlops_kserve: None,
        roots_kserve_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """GetEndpoint rejects call with missing endpoint_name."""
        mcp_url = f"{roots_kserve_url}/mcp"
        mcp_headers = {
            "X-Fangorn-Workspace": workspace_id,
            "Authorization": f"Bearer {auth_token}",
        }
        async with create_mcp_session(
            mcp_url, mcp_headers, MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool(
                name="GetEndpoint",
                arguments={},
            )

            assert result.isError, "GetEndpoint should fail without endpoint_name"
