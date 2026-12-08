"""Tests for KServe tool passthrough via the Xylem gateway.

Validates that roots-mlops-kserve tools are discoverable and invocable through
the Xylem MCP gateway using the passthrough naming convention
(roots-mlops-kserve_ToolName).

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/capabilities/roots/test_kserve_passthrough.py -v
"""

import pytest
from conftest import create_mcp_session, get_all_mcp_text, get_mcp_text

pytestmark = [pytest.mark.asyncio, pytest.mark.capability]


@pytest.mark.usefixtures("require_xylem", "require_roots_mlops_kserve")
class TestKServeGatewayDiscovery:
    """Tests for KServe tool discovery via the Xylem gateway."""

    async def test_kserve_tools_discoverable_via_search(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
    ) -> None:
        """SearchTools finds roots-mlops-kserve inference tools via the gateway."""
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_standard
        ) as session:
            result = await session.call_tool(
                name="SearchTools",
                arguments={"query": "inference endpoint kserve", "limit": 10},
            )

            assert not result.isError, f"SearchTools failed: {result.content}"
            text = get_mcp_text(result)
            assert text, "SearchTools should return text content"

            # KServe tools should appear with the passthrough prefix
            assert "roots-mlops-kserve" in text.lower() or "kserve" in text.lower(), (
                f"KServe tools not found in gateway search results: {text[:300]}"
            )


@pytest.mark.usefixtures("require_xylem", "require_roots_mlops_kserve")
class TestKServeGatewayPassthrough:
    """Tests for invoking KServe tools via the Xylem gateway."""

    async def test_list_endpoints_via_gateway(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
    ) -> None:
        """Invoke roots-mlops-kserve ListEndpoints through Xylem gateway passthrough."""
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_standard
        ) as session:
            result = await session.call_tool(
                name="roots-mlops-kserve_ListEndpoints",
                arguments={},
            )

            assert not result.isError, (
                f"Gateway passthrough ListEndpoints failed: {get_all_mcp_text(result)}"
            )
            text = get_mcp_text(result)
            # Assert a real listing came back through the passthrough, not just
            # "text is not None" (which an error blob would also satisfy).
            assert text, "ListEndpoints via gateway returned empty content"
            lowered = text.lower()
            assert "endpoint" in lowered or text.strip().startswith(("{", "[")), (
                f"ListEndpoints passthrough response is not a listing: {text[:200]}"
            )

    async def test_get_endpoint_via_gateway(
        self,
        xylem_mcp_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_standard: float,
    ) -> None:
        """Invoke roots-mlops-kserve GetEndpoint through Xylem gateway passthrough."""
        auth_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            xylem_mcp_url, auth_headers, mcp_timeout_standard
        ) as session:
            result = await session.call_tool(
                name="roots-mlops-kserve_GetEndpoint",
                arguments={"endpoint_name": "nonexistent-model-test"},
            )

            # GetEndpoint for a nonexistent endpoint raises a domain "Endpoint
            # not found" error (see roots/kserve/tools/get_endpoint.py). Assert
            # that specific not-found contract surfaced through the gateway — the
            # old ``"not found" or "error" or "404"`` passed on any text with the
            # word "error" (e.g. an unrelated routing failure).
            text = get_all_mcp_text(result)
            assert text, "GetEndpoint should return content"
            combined = " ".join(t.lower() for t in text)
            assert "not found" in combined, (
                f"Expected a domain 'not found' error for a nonexistent endpoint "
                f"(routing failures don't count), got: {text[0][:300]}"
            )
