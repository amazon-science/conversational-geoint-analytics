"""ESRI connector error-code propagation.

The ESRI connector's own error envelope (``_error_response``) — called on the
server's MCP endpoint directly, not through the gateway. Gateway-side error
codes are covered in capabilities/auth/test_error_code_propagation.py.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/roots/esri/test_error_codes.py -v
"""

import pytest
from conftest import DatasetTracker, create_mcp_session, extract_error_code

pytestmark = [pytest.mark.asyncio, pytest.mark.component, pytest.mark.failure_mode]


@pytest.mark.usefixtures("require_roots_geospatial_esri_1")
class TestEsriErrorCodes:
    """Tests for error code propagation from ESRI servers."""

    async def test_esri_connection_error_has_code(
        self,
        esri_server_1_url: str,
        auth_token: str,
        workspace_id: str,
        mcp_timeout_external: float,
        tracked_datasets: DatasetTracker,
    ) -> None:
        """ESRI server errors include structured error codes.

        Tests that ESRI server._error_response() returns proper codes.
        """
        esri_mcp_url = esri_server_1_url.rstrip("/") + "/mcp"

        mcp_headers = {
            "Authorization": f"Bearer {auth_token}",
            "X-Fangorn-Workspace": workspace_id,
        }

        async with create_mcp_session(
            esri_mcp_url, mcp_headers, mcp_timeout_external
        ) as session:
            # List tools to verify connection — ESRI exposes per-layer feature
            # tools (e.g. ASAMeventsV1) that take {layer, location(WKT)}.
            tools_result = await session.list_tools()
            tool_names = {t.name for t in tools_result.tools}
            assert tool_names, "Expected ESRI tools to be registered"

            # ASAMeventsV1 is a stable ESRI tool (also used by test_arcgis).
            # Invoke it with a syntactically invalid WKT geometry to force a
            # RUNTIME error and assert the server propagates a STRUCTURED
            # error_code (not just "isError"). This is the whole point of the
            # test; the old triple-guarded ``if isError: if error_code:`` asserted
            # nothing when either was falsy.
            assert "ASAMeventsV1" in tool_names, (
                f"Expected ASAMeventsV1 on roots-geospatial-esri-1; got {sorted(tool_names)}"
            )
            result = await session.call_tool(
                name="ASAMeventsV1",
                arguments={"layer": 0, "location": "NOT_VALID_WKT_AT_ALL"},
            )
            tracked_datasets.track_output(workspace_id, result)

            assert result.isError, (
                "Invalid WKT geometry should produce an error from ESRI, but the "
                f"call succeeded: {result.content}"
            )
            error_code = extract_error_code(result)
            assert error_code is not None, (
                f"ESRI error did not carry a structured error_code: {result.content}"
            )
            # The connector parses the WKT before any request to ArcGIS, so a
            # parse failure is INVOCATION_ERROR even while the upstream is down.
            assert error_code == "INVOCATION_ERROR", (
                f"Unexpected error_code: {error_code}"
            )
