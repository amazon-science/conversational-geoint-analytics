"""Tests for treebeard agent template."""

import pytest

from fangorn.entmoot.domain.models.agent import ExecutionMode
from fangorn.entmoot.templates.treebeard import (
    TREEBEARD_TOOL_GROUPS,
    get_treebeard_template,
)


@pytest.fixture
def treebeard_template():
    return get_treebeard_template()


class TestTreebeardTemplate:
    def test_template_id(self, treebeard_template):
        assert treebeard_template.id == "treebeard"

    def test_template_name(self, treebeard_template):
        assert treebeard_template.name == "Treebeard"

    def test_description(self, treebeard_template):
        assert "discovery" in treebeard_template.description.lower()

    def test_execution_mode(self, treebeard_template):
        assert treebeard_template.execution_mode == ExecutionMode.CHAT

    def test_max_iterations(self, treebeard_template):
        assert treebeard_template.max_iterations == 5

    def test_system_prompt_content(self, treebeard_template):
        prompt = treebeard_template.system_prompt
        assert "Treebeard" in prompt
        assert "discovery" in prompt.lower()
        assert "SearchTools" in prompt

    def test_metadata(self, treebeard_template):
        assert treebeard_template.metadata["is_system_template"] is True
        assert treebeard_template.metadata["category"] == "discovery"

    def test_tool_groups(self):
        assert len(TREEBEARD_TOOL_GROUPS) == 1
        assert TREEBEARD_TOOL_GROUPS[0].name == "xylem-workspace"
        assert "SearchTools" in TREEBEARD_TOOL_GROUPS[0].tools
        assert "ListRegisteredServers" in TREEBEARD_TOOL_GROUPS[0].tools

    def test_get_treebeard_template(self, treebeard_template):
        assert treebeard_template.id == "treebeard"

    def test_custom_model_id(self):
        template = get_treebeard_template(model_id="custom-model-v1")
        assert template.model_id == "custom-model-v1"

    def test_default_model_id_is_empty_routes_via_policy(self, treebeard_template):
        # No config default: an unspecified template carries no model and
        # routes through the platform LLM policy at execution time.
        assert treebeard_template.model_id == ""
