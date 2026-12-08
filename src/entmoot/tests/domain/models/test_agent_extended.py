"""Extended tests for agent definition models.

Tests ToolGroup, AgentCreateRequest, AgentUpdateRequest, ExecutionRecord,
and ExecutionStatus.
"""

from datetime import UTC, datetime

import pytest

from fangorn.entmoot.domain.models.agent import (
    AgentCreateRequest,
    AgentDefinition,
    AgentUpdateRequest,
    ExecutionMode,
    ExecutionRecord,
    ExecutionStatus,
    ToolGroup,
)

# ============================================================================
# ToolGroup Tests
# ============================================================================


class TestToolGroup:
    def test_basic_creation(self):
        tg = ToolGroup(name="xylem-workspace", description="Core tools")
        assert tg.name == "xylem-workspace"
        assert tg.description == "Core tools"
        assert tg.tools == []

    def test_with_specific_tools(self):
        tg = ToolGroup(
            name="xylem-workspace",
            tools=["SearchTools", "ListWorkspaceDatasets"],
        )
        assert len(tg.tools) == 2
        assert "SearchTools" in tg.tools

    def test_frozen_model(self):
        tg = ToolGroup(name="test")
        with pytest.raises(Exception):
            tg.name = "changed"

    def test_equality(self):
        tg1 = ToolGroup(name="test", description="Desc")
        tg2 = ToolGroup(name="test", description="Desc")
        assert tg1 == tg2


# ============================================================================
# ExecutionStatus Tests
# ============================================================================


class TestExecutionStatus:
    def test_all_statuses(self):
        assert ExecutionStatus.QUEUED == "queued"
        assert ExecutionStatus.RUNNING == "running"
        assert ExecutionStatus.COMPLETED == "completed"
        assert ExecutionStatus.FAILED == "failed"
        assert ExecutionStatus.CANCELLED == "cancelled"

    def test_status_count(self):
        # QUEUED, RUNNING, AWAITING_TRAINING, COMPLETED, FAILED, CANCELLING,
        # CANCELLED. (AWAITING_TRAINING is the opt-in suspend-on-long-training
        # state — a build parked on an hours-long job, resumed by a wake trigger.)
        assert len(ExecutionStatus) == 7


# ============================================================================
# AgentCreateRequest Tests
# ============================================================================


class TestAgentCreateRequest:
    def test_basic_creation(self):
        req = AgentCreateRequest(
            id="new-agent",
            name="New Agent",
            description="A new agent",
            system_prompt="You are helpful.",
            model_id="test-model",
        )
        assert req.id == "new-agent"
        assert req.model_id == "test-model"
        assert req.max_iterations == 10

    def test_with_tool_groups(self):
        req = AgentCreateRequest(
            id="agent-1",
            name="Agent",
            description="Desc",
            system_prompt="Prompt",
            model_id="test-model",
            tool_groups=[ToolGroup(name="xylem-workspace")],
        )
        assert len(req.tool_groups) == 1

    def test_max_iterations_validation(self):
        with pytest.raises(Exception):
            AgentCreateRequest(
                id="agent-1",
                name="Agent",
                description="Desc",
                system_prompt="Prompt",
                model_id="test-model",
                max_iterations=0,
            )


# ============================================================================
# AgentUpdateRequest Tests
# ============================================================================


class TestAgentUpdateRequest:
    def test_all_none_defaults(self):
        req = AgentUpdateRequest()
        assert req.name is None
        assert req.description is None
        assert req.system_prompt is None
        assert req.tool_groups is None
        assert req.model_id is None
        assert req.max_iterations is None
        assert req.metadata is None

    def test_partial_update(self):
        req = AgentUpdateRequest(name="Updated Name", max_iterations=20)
        assert req.name == "Updated Name"
        assert req.max_iterations == 20
        assert req.description is None


# ============================================================================
# AgentDefinition Extended Tests
# ============================================================================


class TestAgentDefinitionExtended:
    def test_default_fields(self):
        agent = AgentDefinition(
            id="test",
            name="Test",
            description="Desc",
            system_prompt="Prompt",
            model_id="test-model",
        )
        assert agent.workspace_id is None
        assert agent.tool_groups == []
        assert agent.model_id == "test-model"
        assert agent.max_iterations == 10
        assert agent.version == 1
        assert agent.deleted_at is None
        assert agent.metadata == {}
        assert agent.created_at is not None
        assert agent.updated_at is not None

    def test_with_workspace_id(self):
        agent = AgentDefinition(
            id="test",
            name="Test",
            description="Desc",
            system_prompt="Prompt",
            model_id="test-model",
            workspace_id="ws-abc123",
        )
        assert agent.workspace_id == "ws-abc123"

    def test_soft_delete(self):
        now = datetime.now(UTC)
        agent = AgentDefinition(
            id="test",
            name="Test",
            description="Desc",
            system_prompt="Prompt",
            model_id="test-model",
            deleted_at=now,
        )
        assert agent.deleted_at == now

    def test_json_roundtrip(self):
        agent = AgentDefinition(
            id="roundtrip",
            name="Roundtrip",
            description="Test",
            system_prompt="Prompt",
            model_id="test-model",
            execution_mode=ExecutionMode.CHAT,
            max_iterations=25,
        )
        data = agent.model_dump(mode="json")
        restored = AgentDefinition.model_validate(data)
        assert restored.id == "roundtrip"
        assert restored.execution_mode == ExecutionMode.CHAT
        assert restored.max_iterations == 25


# ============================================================================
# ExecutionRecord Tests
# ============================================================================


class TestExecutionRecord:
    def test_basic_creation(self):
        now = datetime.now(UTC)
        record = ExecutionRecord(
            id="exec-1",
            user_id="user-1",
            workspace_id="ws-1",
            started_at=now,
            status=ExecutionStatus.RUNNING,
            input_messages=[{"role": "user", "content": "Hello"}],
        )
        assert record.id == "exec-1"
        assert record.status == ExecutionStatus.RUNNING
        assert record.completed_at is None

    def test_default_values(self):
        now = datetime.now(UTC)
        record = ExecutionRecord(
            id="exec-1",
            user_id="user-1",
            workspace_id="ws-1",
            started_at=now,
            status=ExecutionStatus.COMPLETED,
            input_messages=[],
        )
        assert record.output_message is None
        assert record.tool_calls == []
        assert record.token_usage == {}
        assert record.duration_ms is None
        assert record.tool_call_count == 0
        assert record.error is None
        assert record.iteration_count == 0

    def test_completed_record(self):
        now = datetime.now(UTC)
        record = ExecutionRecord(
            id="exec-1",
            user_id="user-1",
            workspace_id="ws-1",
            started_at=now,
            completed_at=now,
            status=ExecutionStatus.COMPLETED,
            input_messages=[{"role": "user", "content": "Query parks"}],
            output_message={"role": "assistant", "content": "Found 5 parks"},
            tool_calls=[{"name": "GetFeatures", "duration_ms": 150}],
            duration_ms=500,
            tool_call_count=1,
            token_usage={"input_tokens": 500, "output_tokens": 200},
        )
        assert record.status == ExecutionStatus.COMPLETED
        assert record.duration_ms == 500
        assert record.tool_call_count == 1

    def test_failed_record(self):
        now = datetime.now(UTC)
        record = ExecutionRecord(
            id="exec-1",
            user_id="user-1",
            workspace_id="ws-1",
            started_at=now,
            status=ExecutionStatus.FAILED,
            input_messages=[],
            error="Connection timeout",
        )
        assert record.status == ExecutionStatus.FAILED
        assert record.error == "Connection timeout"

    def test_with_iteration_count(self):
        now = datetime.now(UTC)
        record = ExecutionRecord(
            id="exec-1",
            user_id="user-1",
            workspace_id="ws-1",
            started_at=now,
            status=ExecutionStatus.COMPLETED,
            input_messages=[],
            iteration_count=1,
        )
        assert record.iteration_count == 1
