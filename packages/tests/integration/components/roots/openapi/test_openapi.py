"""Integration tests for the generic Roots OpenAPI MCP server.

The local overlay points this connector at the public Swagger Petstore v3
spec (``clusters/local/values.yaml``), so it materializes one MCP tool per
GET operation plus the static ``ListOperations`` introspection tool. These
tests drive tool discovery and a live invocation through Xylem's passthrough
gateway MCP.

Run with:
    make dev && make port-forward
    uv run pytest packages/tests/integration/components/roots/openapi/ -v

Requires:
    - roots-connectors-openapi enabled in the cluster (local overlay does this)
    - Outbound egress to petstore3.swagger.io
    - Set SKIP_OPENAPI_TESTS=true to skip when the upstream demo is
      unreachable (public Petstore is best-effort and occasionally down).
"""

import json
import os

import pytest
from conftest import (
    MCP_TIMEOUT_STANDARD,
    DatasetTracker,
    assert_tool_success,
    create_mcp_session,
    get_all_mcp_text,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.component]

skip_openapi = pytest.mark.skipif(
    os.getenv("SKIP_OPENAPI_TESTS", "").lower() in ("true", "1", "yes"),
    reason="SKIP_OPENAPI_TESTS is set — OpenAPI upstream demo unavailable",
)


def _mcp_headers(workspace_id: str, auth_token: str) -> dict[str, str]:
    return {
        "X-Fangorn-Workspace": workspace_id,
        "Authorization": f"Bearer {auth_token}",
    }


def _first_json_object(result) -> dict | None:
    """Return the first JSON object parsed from an MCP tool result's text."""
    for text in get_all_mcp_text(result):
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


@skip_openapi
class TestOpenapiMcpSession:
    """Session bring-up for the OpenAPI connector."""

    async def test_session_initializes(
        self,
        require_roots_connectors_openapi: None,
        roots_openapi_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        """OpenAPI MCP session initializes successfully."""
        mcp_url = f"{roots_openapi_url}/mcp"
        async with create_mcp_session(
            mcp_url, _mcp_headers(workspace_id, auth_token), MCP_TIMEOUT_STANDARD
        ) as session:
            assert session is not None


@skip_openapi
class TestOpenapiToolDiscovery:
    """The connector builds one tool per operation, plus ListOperations."""

    async def test_registers_dynamic_and_introspection_tools(
        self,
        require_roots_connectors_openapi: None,
        roots_openapi_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        mcp_url = f"{roots_openapi_url}/mcp"
        async with create_mcp_session(
            mcp_url, _mcp_headers(workspace_id, auth_token), MCP_TIMEOUT_STANDARD
        ) as session:
            tools_result = await session.list_tools()
            tool_names = {t.name for t in tools_result.tools}

            # The static introspection tool is always present.
            assert "ListOperations" in tool_names
            # Plus at least one dynamically-built operation tool from the spec.
            assert len(tool_names - {"ListOperations"}) > 0

    async def test_list_operations_reports_spec(
        self,
        require_roots_connectors_openapi: None,
        roots_openapi_url: str,
        workspace_id: str,
        auth_token: str,
    ) -> None:
        mcp_url = f"{roots_openapi_url}/mcp"
        async with create_mcp_session(
            mcp_url, _mcp_headers(workspace_id, auth_token), MCP_TIMEOUT_STANDARD
        ) as session:
            result = await session.call_tool("ListOperations", {})
            payload = _first_json_object(result)
            assert payload is not None
            assert payload["count"] > 0
            assert payload["base_url"].startswith("https://")
            assert isinstance(payload["operations"], list)


@skip_openapi
class TestOpenapiInvocation:
    """Invoking a dynamically-built operation tool forwards to the API."""

    async def test_find_pets_by_status(
        self,
        require_roots_connectors_openapi: None,
        roots_openapi_url: str,
        workspace_id: str,
        auth_token: str,
        tracked_datasets: DatasetTracker,
    ) -> None:
        mcp_url = f"{roots_openapi_url}/mcp"
        async with create_mcp_session(
            mcp_url, _mcp_headers(workspace_id, auth_token), MCP_TIMEOUT_STANDARD
        ) as session:
            # Discover the findByStatus operation's tool name from
            # ListOperations rather than hardcoding — tool names are derived
            # from the spec's operationId and can shift with spec versions.
            ops_result = await session.call_tool("ListOperations", {})
            ops = _first_json_object(ops_result)["operations"]
            tool_name = next(
                (o["tool"] for o in ops if "findByStatus" in o["path"]),
                None,
            )
            # The pinned Petstore v3 spec ALWAYS exposes /pet/findByStatus, so a
            # missing operation here is not an environmental gap (that path is
            # covered by SKIP_OPENAPI_TESTS + the require_roots_connectors_openapi
            # reachability fixture) — it's a regression in operation extraction
            # or tool-name canonicalization, which is exactly what this test
            # guards. Fail hard so it can't go silently green.
            assert tool_name is not None, (
                "findByStatus operation missing from ListOperations — "
                "spec operation → MCP tool extraction/canonicalization regression? "
                f"Got operations: {sorted(o['tool'] for o in ops)}"
            )

            result = await session.call_tool(tool_name, {"status": "available"})
            tracked_datasets.track_output(workspace_id, result)

            # Skip ONLY on transient upstream errors (timeout / rate-limit /
            # 5xx / connection) via the shared classifier — NOT on every
            # isError. A blanket ``if result.isError: skip`` would also
            # swallow AUTH_REQUIRED (Warden/gateway auth regression) and MCP
            # arg-model validation failures (a broken jsonschema→pydantic
            # mapping or kwargs split), turning the connector's own bugs green
            # in its sole e2e invocation test. assert_tool_success hard-fails
            # those and skips only genuine external flakiness.
            assert_tool_success(result, tool_name)

            # A non-error result MUST carry the connector's wrap envelope. The
            # handler unconditionally returns json.dumps({status, content_type,
            # body}) on the success path, so a missing envelope can ONLY be a
            # connector response-wrapping regression — hard-fail, don't skip
            # (skipping would turn the very regression this e2e test guards green).
            payload = _first_json_object(result)
            assert payload is not None and "status" in payload and "body" in payload, (
                "connector returned a non-error result without the "
                "{status, content_type, body} envelope — response-wrapping regression? "
                f"Got: {get_all_mcp_text(result)}"
            )

            # When the upstream actually answered 2xx, findByStatus returns a
            # JSON array of pets.
            if 200 <= payload["status"] < 300:
                assert isinstance(payload["body"], list)
