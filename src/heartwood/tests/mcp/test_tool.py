"""Tests for fangorn.heartwood.mcp.tool (create_tool_scope).

These cover the context manager's three guarantees:

1. Auth extraction — AUTH_REQUIRED on missing worker context.
2. Error translation — FangornError uses its error_code; McpError passes
   through unchanged; bare exceptions default to INVOCATION_ERROR.
3. Typed context delivery — the builder receives the raw MCP Context +
   WorkerContext and yields the per-server typed context.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.exceptions.base import FangornError
from fangorn.heartwood.exceptions.codes import ErrorCode
from fangorn.heartwood.mcp.errors import raise_tool_error
from fangorn.heartwood.mcp.tool import create_tool_scope
from fangorn.heartwood.mcp.worker_context import WorkerContext, WorkerContextError


def _make_worker_ctx(workspace_id: str = "ws-1") -> WorkerContext:
    return WorkerContext(
        workspace_id=workspace_id,
        tool_call_id="tc-1",
        execution_id="ex-1",
        tool_name="t",
    )


@dataclass
class _FakeToolContext:
    workspace_id: str
    tool_call_id: str
    ctx: Any

    def log_context(self) -> dict:
        return {"workspace_id": self.workspace_id}


def _fake_builder(ctx, worker):
    return _FakeToolContext(
        workspace_id=worker.workspace_id,
        tool_call_id=worker.tool_call_id,
        ctx=ctx,
    )


class TestAuthExtraction:
    @pytest.mark.asyncio
    async def test_missing_worker_context_raises_auth_required(self):
        scope = create_tool_scope(_fake_builder)

        with patch(
            "fangorn.heartwood.mcp.tool.get_worker_context",
            side_effect=WorkerContextError("no ctx"),
        ):
            with pytest.raises(McpError) as exc_info:
                async with scope(MagicMock()):
                    pass

        payload = json.loads(exc_info.value.error.message)
        assert payload["error_code"] == ErrorCode.AUTH_REQUIRED.value

    @pytest.mark.asyncio
    async def test_successful_extraction_yields_typed_context(self):
        scope = create_tool_scope(_fake_builder)

        with patch(
            "fangorn.heartwood.mcp.tool.get_worker_context",
            return_value=_make_worker_ctx("ws-test"),
        ):
            async with scope(MagicMock()) as tc:
                assert tc.workspace_id == "ws-test"
                assert tc.tool_call_id == "tc-1"


class TestErrorTranslation:
    @pytest.mark.asyncio
    async def test_mcp_error_passes_through(self):
        scope = create_tool_scope(_fake_builder)

        with patch(
            "fangorn.heartwood.mcp.tool.get_worker_context",
            return_value=_make_worker_ctx(),
        ):
            with pytest.raises(McpError) as exc_info:
                async with scope(MagicMock()):
                    raise_tool_error("nope", ErrorCode.WORKSPACE_ACCESS_DENIED)

        payload = json.loads(exc_info.value.error.message)
        assert payload["error_code"] == "WORKSPACE_ACCESS_DENIED"
        assert payload["message"] == "nope"

    @pytest.mark.asyncio
    async def test_fangorn_error_uses_its_error_code(self):
        class MyErr(FangornError):
            error_code = ErrorCode.QUERY_ERROR

        scope = create_tool_scope(_fake_builder)

        with patch(
            "fangorn.heartwood.mcp.tool.get_worker_context",
            return_value=_make_worker_ctx(),
        ):
            with pytest.raises(McpError) as exc_info:
                async with scope(MagicMock()):
                    raise MyErr("bad query")

        payload = json.loads(exc_info.value.error.message)
        assert payload["error_code"] == "QUERY_ERROR"

    @pytest.mark.asyncio
    async def test_bare_exception_maps_to_invocation_error(self):
        scope = create_tool_scope(_fake_builder)

        with patch(
            "fangorn.heartwood.mcp.tool.get_worker_context",
            return_value=_make_worker_ctx(),
        ):
            with pytest.raises(McpError) as exc_info:
                async with scope(MagicMock()):
                    raise RuntimeError("oh no")

        payload = json.loads(exc_info.value.error.message)
        assert payload["error_code"] == "INVOCATION_ERROR"
        assert "oh no" in payload["message"]


class TestContextBuilder:
    @pytest.mark.asyncio
    async def test_builder_receives_ctx_and_worker(self):
        seen = {}

        def builder(ctx, worker):
            seen["ctx"] = ctx
            seen["worker"] = worker
            return _FakeToolContext(
                workspace_id=worker.workspace_id,
                tool_call_id=worker.tool_call_id,
                ctx=ctx,
            )

        scope = create_tool_scope(builder)
        mock_ctx = MagicMock()

        with patch(
            "fangorn.heartwood.mcp.tool.get_worker_context",
            return_value=_make_worker_ctx("ws-custom"),
        ):
            async with scope(mock_ctx) as tc:
                assert tc.workspace_id == "ws-custom"

        assert seen["ctx"] is mock_ctx
        assert seen["worker"].workspace_id == "ws-custom"
