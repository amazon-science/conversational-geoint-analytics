"""Tests for fangorn.heartwood.mcp.errors."""

from __future__ import annotations

import json

import pytest
from mcp.shared.exceptions import McpError

from fangorn.heartwood.exceptions.codes import ErrorCode
from fangorn.heartwood.mcp.errors import raise_tool_error


class TestRaiseToolError:
    def test_raises_mcp_error(self):
        with pytest.raises(McpError) as exc_info:
            raise_tool_error("boom", ErrorCode.CONNECTION_ERROR)

        err = exc_info.value.error
        payload = json.loads(err.message)
        assert payload["error_code"] == "CONNECTION_ERROR"
        assert payload["message"] == "boom"
        assert err.data == {"error_code": "CONNECTION_ERROR"}
        assert err.code == -1

    def test_preserves_error_code_across_all_vocabularies(self):
        for code in [
            ErrorCode.AUTH_REQUIRED,
            ErrorCode.QUERY_ERROR,
            ErrorCode.WORKSPACE_ACCESS_DENIED,
            ErrorCode.TIMEOUT,
        ]:
            with pytest.raises(McpError) as exc_info:
                raise_tool_error("msg", code)
            payload = json.loads(exc_info.value.error.message)
            assert payload["error_code"] == code.value
