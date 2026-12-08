"""A failed tool's structured error code reaches the invocation result.

The failed results come from a real FastMCP server rather than hand-written
JSON: FastMCP wraps every exception a tool raises in its own text, and a test
that skipped it hid that no roots tool's error code ever reached a caller.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult, TextContent

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.mcp import raise_tool_error
from fangorn.xylem.domain.services.invocation import InvocationService

_server = FastMCP("probe")


@_server.tool(name="RaisesACode")
async def _raises_a_code() -> str:
    raise_tool_error(
        "Training job 'j1' does not exist.", ErrorCode.TRAINING_JOB_NOT_FOUND
    )


@_server.tool(name="RaisesPlainly")
async def _raises_plainly() -> str:
    raise RuntimeError("the disk is full")


async def _failed(tool_name: str) -> CallToolResult:
    async with create_connected_server_and_client_session(
        _server._mcp_server
    ) as client:
        return await client.call_tool(tool_name, {})


async def _finalize(result: CallToolResult):
    service = InvocationService(
        registry_service=MagicMock(),
        connector=MagicMock(),
        catalogue=None,
        resolver=MagicMock(),
        persister=SimpleNamespace(persist=AsyncMock(return_value=None)),
    )
    service.lineage = None
    return await service._finalize_invocation(
        result=result,
        tool=SimpleNamespace(output_schema=None),
        server_id="roots-mlops-training",
        tool_name="GetTrainingJobStatus",
        context=SimpleNamespace(workspace_id="ws-1"),
        arguments={},
        parent_dataset_ids=[],
        tool_call_meta=None,
    )


class TestToolErrorCodes:
    async def test_a_code_a_fastmcp_tool_raised_is_on_the_result(self):
        response = await _finalize(await _failed("RaisesACode"))

        assert response.is_error is True
        assert response.error_code == "TRAINING_JOB_NOT_FOUND"
        assert response.error_message == "Training job 'j1' does not exist."

    async def test_a_tool_error_without_a_code_keeps_its_text(self):
        response = await _finalize(await _failed("RaisesPlainly"))

        assert response.error_code is None
        assert "the disk is full" in response.error_message

    @pytest.mark.parametrize(
        ("text", "code"),
        [
            ('{"error_code": "TIMEOUT", "message": "timed out"}', "TIMEOUT"),
            ("Error executing tool RunSQLQuery: not json", None),
        ],
        ids=["bare-json", "prefixed-text"],
    )
    async def test_other_shapes(self, text: str, code: str | None):
        result = CallToolResult(
            content=[TextContent(type="text", text=text)], isError=True
        )

        response = await _finalize(result)

        assert response.error_code == code
