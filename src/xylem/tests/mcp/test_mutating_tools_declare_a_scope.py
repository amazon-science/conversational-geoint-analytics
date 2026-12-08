"""Every tool Xylem's MCP mounts serve that changes something needs its scope.

The mounts are the MCP twin of the REST routes, so the same rule applies: what
running code produces needs ``execute``, what a person changes by hand needs
``write``. A passthrough tool is a call into a registered server, the twin of
``POST /gateway/tools/{server}/{tool}/invoke``, so its one handler needs
``execute``. Every built-in tool reads, except the reviewed set below, which
says what it changes instead.
"""

import json
from collections.abc import Iterator
from unittest.mock import AsyncMock, MagicMock

import pytest

from fangorn.heartwood import RequestContext
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp.warden_middleware import set_mcp_request_context
from fangorn.heartwood.models import ToolDefinition
from fangorn.heartwood.models.delegation import SCHEDULED_EXECUTION_SCOPES
from fangorn.xylem.api.mcp.server import (
    create_gateway_mcp_app,
    create_mcp_app,
    create_workspace_mcp_app,
)
from fangorn.xylem.domain.models import CitationLimits
from fangorn.xylem.infrastructure.mcp import PassthroughToolManager

BUILT_INS_THAT_CHANGE: dict[str, str] = {
    "UIAction": "asks the browser to change its view; Xylem stores nothing",
}


def _mounts() -> list:
    """The apps behind ``/api/v1/datasets/mcp``, ``/mcp`` and the gateway mount."""
    stores = {
        "datastore": MagicMock(),
        "query_service": MagicMock(),
        "metadata_store": MagicMock(),
        "gateway_service": MagicMock(),
        "warden_client": MagicMock(),
    }
    return [
        create_workspace_mcp_app(**stores, citation_limits=CitationLimits()),
        create_mcp_app(**stores, citation_limits=CitationLimits()),
        create_gateway_mcp_app(MagicMock(), MagicMock()),
    ]


@pytest.fixture
def gateway() -> MagicMock:
    gateway = MagicMock()
    gateway.invoke_tool = AsyncMock(
        return_value=MagicMock(content=[], is_error=False, persisted=False)
    )
    return gateway


@pytest.fixture
def warnings() -> Iterator[list[dict]]:
    records: list[dict] = []
    sink_id = logger.add(lambda m: records.append(m.record), level="WARNING")
    yield records
    logger.remove(sink_id)


@pytest.fixture
def warden() -> MagicMock:
    warden = MagicMock()
    warden.check_resource_permission = AsyncMock(
        return_value=MagicMock(authorized=True)
    )
    return warden


async def _call_as(scopes: list[str], gateway: MagicMock, warden: MagicMock):
    manager = PassthroughToolManager(MagicMock(), gateway, warden)
    handler = manager._create_tool_handler(
        ToolDefinition(name="DeleteCapability", server_id="roots-capabilities")
    )
    set_mcp_request_context(
        RequestContext(
            principal_id="owner-1",
            principal_type="execution",
            workspace_id="ws-1",
            execution_id="exec-1",
            auth_token="token",
            scopes=scopes,
        )
    )
    try:
        return await handler(MagicMock(), name="flood-model")
    finally:
        set_mcp_request_context(None)


class TestMutatingToolsDeclareAScope:
    @pytest.mark.asyncio
    async def test_every_built_in_tool_that_changes_something_is_reviewed(self):
        changing = {
            tool.name
            for app in _mounts()
            for tool in await app.list_tools()
            if not (tool.annotations and tool.annotations.readOnlyHint)
        }

        assert changing == BUILT_INS_THAT_CHANGE.keys()

    @pytest.mark.asyncio
    async def test_a_passthrough_call_without_execute_is_refused(
        self, gateway, warden, warnings
    ):
        result = await _call_as(["read"], gateway, warden)

        assert result.isError
        refusal = json.loads(result.content[0].text)
        assert refusal["error_code"] == "SCOPE_NOT_GRANTED"
        assert "Missing required scope: execute" in refusal["message"]
        warden.check_resource_permission.assert_not_awaited()
        gateway.invoke_tool.assert_not_awaited()
        assert {
            key: warnings[-1]["extra"][key]
            for key in (
                "qualified_name",
                "principal_id",
                "workspace_id",
                "execution_id",
            )
        } == {
            "qualified_name": "roots-capabilities_DeleteCapability",
            "principal_id": "owner-1",
            "workspace_id": "ws-1",
            "execution_id": "exec-1",
        }

    @pytest.mark.asyncio
    async def test_a_scheduled_run_calls_a_passthrough_tool(self, gateway, warden):
        result = await _call_as(sorted(SCHEDULED_EXECUTION_SCOPES), gateway, warden)

        assert not result.isError
        gateway.invoke_tool.assert_awaited_once()
