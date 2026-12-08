"""Tests for entmoot base agent template."""

import pytest

from fangorn.entmoot.domain.models.agent import AgentDefinition, ToolGroup
from fangorn.entmoot.templates.base import BaseAgentTemplate, TemplateConfig


class ConcreteTemplate(BaseAgentTemplate):
    """Concrete test implementation of BaseAgentTemplate."""

    @property
    def template_name(self) -> str:
        return "test-template"

    @property
    def default_name(self) -> str:
        return "Test Agent"

    @property
    def default_description(self) -> str:
        return "A test agent for unit testing."

    @property
    def default_system_prompt(self) -> str:
        return "You are a test agent."

    @property
    def default_tool_groups(self) -> list[ToolGroup]:
        return [
            ToolGroup(name="xylem-workspace", description="Workspace tools"),
        ]


@pytest.fixture
def template():
    """Provide a concrete template instance."""
    return ConcreteTemplate()


@pytest.fixture
def basic_config():
    """Provide a basic TemplateConfig."""
    return TemplateConfig(agent_id="agent-1", model_id="test-model")


class TestTemplateConfig:
    def test_basic_creation(self):
        config = TemplateConfig(agent_id="agent-1")
        assert config.agent_id == "agent-1"

    def test_default_values(self):
        config = TemplateConfig(agent_id="agent-1")
        assert config.name_override is None
        assert config.description_override is None
        assert config.system_prompt_override is None
        assert config.additional_tool_groups == []
        assert config.model_id is None
        assert config.max_iterations is None
        assert config.created_by is None
        assert config.metadata == {}

    def test_with_overrides(self):
        config = TemplateConfig(
            agent_id="agent-1",
            name_override="Custom Name",
            description_override="Custom description",
            model_id="custom-model",
            max_iterations=25,
        )
        assert config.name_override == "Custom Name"
        assert config.max_iterations == 25


class TestBaseAgentTemplate:
    def test_template_name(self, template):
        assert template.template_name == "test-template"

    def test_default_properties(self, template):
        assert template.default_name == "Test Agent"
        assert template.default_description == "A test agent for unit testing."
        assert template.default_system_prompt == "You are a test agent."
        assert len(template.default_tool_groups) == 1

    def test_optional_defaults(self, template):
        assert template.default_model_id is None
        assert template.default_max_iterations == 10

    def test_default_metadata(self, template):
        meta = template.default_metadata
        assert meta == {"template": "test-template"}

    def test_instantiate_basic(self, template, basic_config):
        agent = template.instantiate(basic_config)
        assert isinstance(agent, AgentDefinition)
        assert agent.id == "agent-1"
        assert agent.name == "Test Agent"
        assert agent.description == "A test agent for unit testing."
        assert agent.system_prompt == "You are a test agent."

    def test_instantiate_with_name_override(self, template):
        config = TemplateConfig(
            agent_id="agent-1", model_id="test-model", name_override="Custom Name"
        )
        agent = template.instantiate(config)
        assert agent.name == "Custom Name"

    def test_instantiate_with_description_override(self, template):
        config = TemplateConfig(
            agent_id="agent-1",
            model_id="test-model",
            description_override="Custom desc",
        )
        agent = template.instantiate(config)
        assert agent.description == "Custom desc"

    def test_instantiate_with_system_prompt_override(self, template):
        config = TemplateConfig(
            agent_id="agent-1",
            model_id="test-model",
            system_prompt_override="Custom prompt",
        )
        agent = template.instantiate(config)
        assert agent.system_prompt == "Custom prompt"

    def test_instantiate_with_additional_tool_groups(self, template):
        additional = ToolGroup(name="roots-geospatial-esri", description="ESRI tools")
        config = TemplateConfig(
            agent_id="agent-1",
            model_id="test-model",
            additional_tool_groups=[additional],
        )
        agent = template.instantiate(config)
        group_names = [tg.name for tg in agent.tool_groups]
        assert "xylem-workspace" in group_names
        assert "roots-geospatial-esri" in group_names

    def test_instantiate_deduplicates_tool_groups(self, template):
        duplicate = ToolGroup(name="xylem-workspace", description="Duplicate")
        config = TemplateConfig(
            agent_id="agent-1",
            model_id="test-model",
            additional_tool_groups=[duplicate],
        )
        agent = template.instantiate(config)
        # Should not have duplicates
        names = [tg.name for tg in agent.tool_groups]
        assert names.count("xylem-workspace") == 1

    def test_instantiate_merges_metadata(self, template):
        config = TemplateConfig(
            agent_id="agent-1", model_id="test-model", metadata={"custom": "value"}
        )
        agent = template.instantiate(config)
        assert agent.metadata["template"] == "test-template"
        assert agent.metadata["custom"] == "value"

    def test_instantiate_with_created_by(self, template):
        config = TemplateConfig(
            agent_id="agent-1", model_id="test-model", created_by="user-123"
        )
        agent = template.instantiate(config)
        assert agent.created_by == "user-123"

    def test_instantiate_with_model_id(self, template):
        config = TemplateConfig(agent_id="agent-1", model_id="custom-model")
        agent = template.instantiate(config)
        assert agent.model_id == "custom-model"

    def test_instantiate_with_max_iterations(self, template):
        config = TemplateConfig(
            agent_id="agent-1", model_id="test-model", max_iterations=25
        )
        agent = template.instantiate(config)
        assert agent.max_iterations == 25
