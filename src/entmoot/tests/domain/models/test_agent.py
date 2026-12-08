"""Tests for agent definition models.

Tests for ExecutionMode enum and AgentDefinition execution_mode field.
"""

import pytest

from fangorn.entmoot.domain.models.agent import AgentDefinition, ExecutionMode


class TestExecutionMode:
    """Tests for ExecutionMode enum."""

    def test_all_execution_modes_exist(self):
        assert ExecutionMode.CHAT == "chat"
        assert ExecutionMode.SCRIPT == "script"

    def test_execution_mode_from_string(self):
        assert ExecutionMode("chat") == ExecutionMode.CHAT
        assert ExecutionMode("script") == ExecutionMode.SCRIPT

    def test_execution_mode_count(self):
        assert len(ExecutionMode) == 2

    def test_execution_mode_is_str_enum(self):
        for mode in ExecutionMode:
            assert isinstance(mode.value, str)
            assert isinstance(mode, str)

    def test_simple_mode_no_longer_exists(self):
        with pytest.raises(ValueError):
            ExecutionMode("simple")

    def test_plan_mode_no_longer_exists(self):
        # The DAG plan executor was removed in the plans-as-code rework;
        # scripts run under TEMPLATE mode.
        with pytest.raises(ValueError):
            ExecutionMode("plan")

    def test_graft_mode_no_longer_exists(self):
        with pytest.raises(ValueError):
            ExecutionMode("graft")

    def test_cedar_mode_no_longer_exists(self):
        with pytest.raises(ValueError):
            ExecutionMode("cedar")

    def test_seads_mode_no_longer_exists(self):
        # Capability builds are an ordinary chat turn that activates the automl
        # skill, not their own execution mode.
        with pytest.raises(ValueError):
            ExecutionMode("seads")


class TestAgentDefinitionExecutionMode:
    """Tests for AgentDefinition execution_mode field.

    **Validates: Requirements 5.1, 5.2, 5.4**
    """

    def test_default_execution_mode_is_chat(self):
        agent = AgentDefinition(
            id="test-agent",
            name="Test Agent",
            description="A test agent",
            system_prompt="You are a test agent.",
            model_id="test-model",
        )

        assert agent.execution_mode == ExecutionMode.CHAT

    def test_execution_mode_chat_accepted(self):
        agent = AgentDefinition(
            id="chat-agent",
            name="Chat Agent",
            description="A chat agent",
            system_prompt="You are a chat agent.",
            model_id="test-model",
            execution_mode=ExecutionMode.CHAT,
        )

        assert agent.execution_mode == ExecutionMode.CHAT

    def test_execution_mode_cedar_accepted(self):
        """Test that CEDAR execution mode is accepted.

        **Validates: Requirements 5.1, 5.2**
        """
        agent = AgentDefinition(
            id="cedar-agent",
            name="CEDAR Agent",
            description="A CEDAR agent",
            system_prompt="You are a CEDAR agent.",
            model_id="test-model",
            execution_mode=ExecutionMode.CHAT,
        )

        assert agent.execution_mode == ExecutionMode.CHAT

    def test_execution_mode_string_value_accepted(self):
        agent = AgentDefinition(
            id="string-mode-agent",
            name="String Mode Agent",
            description="An agent with string mode",
            system_prompt="You are an agent.",
            model_id="test-model",
            execution_mode="chat",  # type: ignore[arg-type]
        )

        assert agent.execution_mode == ExecutionMode.CHAT
        assert agent.execution_mode == "chat"

    def test_execution_mode_serialization(self):
        """Test that execution_mode serializes correctly."""
        agent = AgentDefinition(
            id="serialize-agent",
            name="Serialize Agent",
            description="An agent for serialization test",
            system_prompt="You are an agent.",
            model_id="test-model",
            execution_mode=ExecutionMode.CHAT,
        )

        data = agent.model_dump()
        assert data["execution_mode"] == "chat"

    def test_execution_mode_deserialization(self):
        """Test that execution_mode deserializes correctly."""
        data = {
            "id": "deserialize-agent",
            "name": "Deserialize Agent",
            "description": "An agent for deserialization test",
            "system_prompt": "You are an agent.",
            "model_id": "test-model",
            "execution_mode": "chat",
        }

        agent = AgentDefinition.model_validate(data)
        assert agent.execution_mode == ExecutionMode.CHAT

    def test_invalid_execution_mode_rejected(self):
        """Test that invalid execution mode values are rejected."""
        with pytest.raises(ValueError):
            AgentDefinition(
                id="invalid-agent",
                name="Invalid Agent",
                description="An agent with invalid mode",
                system_prompt="You are an agent.",
                model_id="test-model",
                execution_mode="invalid_mode",  # type: ignore[arg-type]
            )

    def test_all_execution_modes_round_trip(self):
        """Test that all execution modes survive serialization round-trip."""
        for mode in ExecutionMode:
            agent = AgentDefinition(
                id=f"{mode.value}-agent",
                name=f"{mode.value.title()} Agent",
                description=f"An agent with {mode.value} mode",
                system_prompt="You are an agent.",
                model_id="test-model",
                execution_mode=mode,
            )

            # Serialize and deserialize
            data = agent.model_dump()
            restored = AgentDefinition.model_validate(data)

            assert restored.execution_mode == mode
            assert restored.execution_mode.value == mode.value
