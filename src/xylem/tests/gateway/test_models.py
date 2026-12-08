"""Property-based tests for gateway data models.

Tests the ToolDefinition model using Hypothesis for property-based testing.
"""

from hypothesis import given
from hypothesis import strategies as st

from fangorn.heartwood.models import ToolAnnotations, ToolDefinition

# Strategies for generating valid inputs
# Server IDs: alphanumeric and hyphens only (no underscores)
valid_server_id_chars = st.sampled_from(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-"
)
# Tool names: alphanumeric only
valid_tool_name_chars = st.sampled_from(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
)

# Strategy for valid server IDs (no underscores, 1-64 chars)
valid_server_id_strategy = st.text(
    alphabet=valid_server_id_chars,
    min_size=1,
    max_size=64,
)

# Strategy for valid tool names (alphanumeric only, 1-64 chars)
valid_tool_name_strategy = st.text(
    alphabet=valid_tool_name_chars,
    min_size=1,
    max_size=64,
)


class TestToolDefinitionQualifiedNameFormat:
    """Property 12: Qualified Name Format.

    **Feature: postgres-tool-registry, Property 12: Qualified Name Format**
    **Validates: Requirements 8.5**
    """

    @given(
        server_id=valid_server_id_strategy,
        tool_name=valid_tool_name_strategy,
    )
    def test_qualified_name_uses_underscore_separator(
        self, server_id: str, tool_name: str
    ):
        """For any ToolDefinition with server_id S and name N,
        the qualified_name property should equal S_N (underscore-separated).
        """
        tool = ToolDefinition(
            name=tool_name,
            server_id=server_id,
        )

        # Verify the qualified_name format
        assert tool.qualified_name == f"{server_id}_{tool_name}"

    @given(
        server_id=valid_server_id_strategy,
        tool_name=valid_tool_name_strategy,
    )
    def test_qualified_name_starts_with_server_id(self, server_id: str, tool_name: str):
        """The qualified_name should start with server_id followed by underscore."""
        tool = ToolDefinition(
            name=tool_name,
            server_id=server_id,
        )

        assert tool.qualified_name.startswith(server_id + "_")

    @given(
        server_id=valid_server_id_strategy,
        tool_name=valid_tool_name_strategy,
    )
    def test_qualified_name_ends_with_tool_name(self, server_id: str, tool_name: str):
        """The qualified_name should end with underscore followed by tool_name."""
        tool = ToolDefinition(
            name=tool_name,
            server_id=server_id,
        )

        assert tool.qualified_name.endswith("_" + tool_name)


class TestToolDefinitionFields:
    """Tests for ToolDefinition field behavior."""

    def test_tool_definition_has_title_field(self):
        """Verify ToolDefinition has the title field."""
        tool = ToolDefinition(
            name="TestTool",
            server_id="test-server",
            title="Test Tool Title",
        )
        assert tool.title == "Test Tool Title"

    def test_tool_definition_has_annotations_field(self):
        """Verify ToolDefinition has the annotations field."""
        annotations = ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
        )
        tool = ToolDefinition(
            name="TestTool",
            server_id="test-server",
            annotations=annotations,
        )
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False

    def test_tool_annotations_default_values(self):
        """Verify ToolAnnotations has correct MCP spec defaults."""
        annotations = ToolAnnotations()
        assert annotations.read_only_hint is False
        assert annotations.destructive_hint is True
        assert annotations.idempotent_hint is False
        assert annotations.open_world_hint is True
