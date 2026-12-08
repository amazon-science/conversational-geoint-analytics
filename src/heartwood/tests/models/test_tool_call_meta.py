"""Tests for heartwood ToolCallMeta model."""

import pytest

from fangorn.heartwood.models import MCP_CLIENT_KEY, ToolCallMeta


@pytest.fixture
def tool_call_meta():
    """Provide a ToolCallMeta fixture."""
    return ToolCallMeta(
        execution_id="exec-abc123",
        workspace_id="ws-456",
        tool_call_id="toolu_01ABC",
        tool_name="roots-esri.QueryFeatures",
    )


class TestToolCallMeta:
    def test_basic_creation(self, tool_call_meta):
        assert tool_call_meta.execution_id == "exec-abc123"
        assert tool_call_meta.workspace_id == "ws-456"
        assert tool_call_meta.tool_call_id == "toolu_01ABC"
        assert tool_call_meta.tool_name == "roots-esri.QueryFeatures"

    def test_optional_fields_default(self, tool_call_meta):
        assert tool_call_meta.agent_id is None
        assert tool_call_meta.plan_id is None
        assert tool_call_meta.step_id is None

    def test_with_plan_context(self):
        meta = ToolCallMeta(
            execution_id="exec-1",
            workspace_id="ws-1",
            tool_call_id="tc-1",
            tool_name="tool-1",
            agent_id="agent-geo",
            plan_id="plan-xyz",
            step_id="step-1",
        )
        assert meta.agent_id == "agent-geo"
        assert meta.plan_id == "plan-xyz"
        assert meta.step_id == "step-1"

    def test_to_mcp_meta(self, tool_call_meta):
        mcp_meta = tool_call_meta.to_mcp_meta()
        assert "client" in mcp_meta
        assert MCP_CLIENT_KEY in mcp_meta["client"]
        tool_call_data = mcp_meta["client"][MCP_CLIENT_KEY]
        assert tool_call_data["execution_id"] == "exec-abc123"
        assert tool_call_data["tool_call_id"] == "toolu_01ABC"

    def test_from_client_meta_valid(self, tool_call_meta):
        mcp_meta = tool_call_meta.to_mcp_meta()
        client_meta = mcp_meta["client"]
        restored = ToolCallMeta.from_client_meta(client_meta)
        assert restored is not None
        assert restored.execution_id == "exec-abc123"
        assert restored.tool_call_id == "toolu_01ABC"

    def test_from_client_meta_missing_key(self):
        result = ToolCallMeta.from_client_meta({"other_key": "value"})
        assert result is None

    def test_from_client_meta_invalid_data(self):
        result = ToolCallMeta.from_client_meta({MCP_CLIENT_KEY: "not a dict"})
        assert result is None

    def test_from_client_meta_invalid_fields(self):
        result = ToolCallMeta.from_client_meta({MCP_CLIENT_KEY: {"bad": "data"}})
        assert result is None

    def test_mcp_client_key_constant(self):
        assert MCP_CLIENT_KEY == "tool_call"

    def test_roundtrip(self, tool_call_meta):
        mcp_meta = tool_call_meta.to_mcp_meta()
        restored = ToolCallMeta.from_client_meta(mcp_meta["client"])
        assert restored is not None
        assert restored.execution_id == tool_call_meta.execution_id
        assert restored.workspace_id == tool_call_meta.workspace_id
        assert restored.tool_call_id == tool_call_meta.tool_call_id
        assert restored.tool_name == tool_call_meta.tool_name
