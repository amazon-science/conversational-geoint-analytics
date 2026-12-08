"""Tests for heartwood tool models."""

import pytest

from fangorn.heartwood.models.tool import ToolAnnotations, ToolDefinition, ToolOverride

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def read_only_annotations():
    """Provide read-only tool annotations."""
    return ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=True,
    )


@pytest.fixture
def default_annotations():
    """Provide default tool annotations."""
    return ToolAnnotations()


@pytest.fixture
def tool_definition():
    """Provide a tool definition."""
    return ToolDefinition(
        name="GetFeatures",
        server_id="roots-geospatial-esri",
        title="Get Features",
        description="Query features from ESRI service",
        input_schema={
            "type": "object",
            "properties": {"layer": {"type": "string"}},
        },
    )


# ============================================================================
# ToolAnnotations Tests
# ============================================================================


class TestToolAnnotations:
    def test_default_values(self, default_annotations):
        assert default_annotations.read_only_hint is False
        assert default_annotations.destructive_hint is True
        assert default_annotations.idempotent_hint is False
        assert default_annotations.open_world_hint is True

    def test_read_only_annotations(self, read_only_annotations):
        assert read_only_annotations.read_only_hint is True
        assert read_only_annotations.destructive_hint is False

    def test_to_capabilities_read_only(self, read_only_annotations):
        caps = read_only_annotations.to_capabilities()
        assert "read-only" in caps
        assert "safe" in caps
        assert "idempotent" in caps

    def test_to_capabilities_default(self, default_annotations):
        caps = default_annotations.to_capabilities()
        assert "read-only" not in caps
        assert "safe" not in caps
        assert "idempotent" not in caps

    def test_open_world_hint_yields_no_capability_tag(self):
        # open_world_hint defaults True on nearly every tool, so it never
        # discriminated anything — it does not surface as a capability tag.
        assert "external" not in ToolAnnotations().to_capabilities()
        assert (
            "external" not in ToolAnnotations(open_world_hint=False).to_capabilities()
        )

    def test_alias_serialization(self, read_only_annotations):
        data = read_only_annotations.model_dump(by_alias=True)
        assert "readOnlyHint" in data
        assert "destructiveHint" in data
        assert "idempotentHint" in data
        assert "openWorldHint" in data

    def test_populate_by_alias(self):
        annotations = ToolAnnotations(readOnlyHint=True, destructiveHint=False)
        assert annotations.read_only_hint is True
        assert annotations.destructive_hint is False


# ============================================================================
# ToolDefinition Tests
# ============================================================================


class TestToolDefinition:
    def test_basic_creation(self, tool_definition):
        assert tool_definition.name == "GetFeatures"
        assert tool_definition.server_id == "roots-geospatial-esri"
        assert tool_definition.title == "Get Features"

    def test_qualified_name(self, tool_definition):
        qn = tool_definition.qualified_name
        assert "roots-geospatial-esri" in qn
        assert "GetFeatures" in qn

    def test_default_values(self):
        td = ToolDefinition(name="test", server_id="server")
        assert td.title is None
        assert td.description == ""
        assert td.input_schema == {}
        assert td.annotations is None
        assert td.capabilities == []
        assert td.indexed_at is not None

    def test_with_annotations(self, read_only_annotations):
        td = ToolDefinition(
            name="Query",
            server_id="roots-geospatial-ogc",
            annotations=read_only_annotations,
        )
        assert td.annotations.read_only_hint is True


# ============================================================================
# Tool overrides — curated state merged over introspected state
# ============================================================================


@pytest.fixture
def introspected():
    """A tool as the MCP server advertises it."""
    return ToolDefinition(
        name="GetFeatures",
        server_id="roots-geospatial-esri",
        title="Get Features",
        description="Fetch features from a layer",
        input_schema={"type": "object", "properties": {"layer": {"type": "string"}}},
        capabilities=["read-only", "external"],
    )


class TestToolOverrideIsEmpty:
    """An override that changes nothing should not be stored as if it did."""

    def test_bare_override_is_empty(self):
        assert ToolOverride().is_empty() is True

    def test_provenance_alone_is_empty(self):
        # Provenance is not a change: an override carrying only "who touched
        # this" would otherwise claim curation happened while altering nothing.
        override = ToolOverride(updated_by="user-1", updated_at=None)
        assert override.is_empty() is True

    @pytest.mark.parametrize(
        "override",
        [
            ToolOverride(hidden=True),
            ToolOverride(title="Renamed"),
            ToolOverride(description="Reworded"),
            ToolOverride(input_schema={"type": "object"}),
            ToolOverride(capabilities=[]),
        ],
        ids=["hidden", "title", "description", "input_schema", "capabilities"],
    )
    def test_any_curated_field_is_not_empty(self, override):
        assert override.is_empty() is False

    def test_empty_capabilities_list_is_a_change(self):
        # [] is a deliberate "this tool has no capability tags", distinct from
        # None meaning "leave the server's tags alone".
        assert ToolOverride(capabilities=[]).is_empty() is False


class TestWithOverride:
    """The single merge point every agent-facing read path must use."""

    def test_no_override_returns_the_definition_unchanged(self, introspected):
        assert introspected.with_override(None) is introspected

    def test_override_replaces_only_the_fields_it_sets(self, introspected):
        effective = introspected.with_override(
            ToolOverride(description="Fetch features. Pass layer as the layer ID.")
        )

        assert effective.description == ("Fetch features. Pass layer as the layer ID.")
        # Everything not named by the override is untouched.
        assert effective.title == "Get Features"
        assert effective.input_schema == introspected.input_schema
        assert effective.capabilities == ["read-only", "external"]

    def test_none_means_not_overridden_not_cleared(self, introspected):
        # The whole reason ToolOverride is not "ToolDefinition with optionals":
        # None must preserve, not blank.
        effective = introspected.with_override(ToolOverride(title="Renamed"))

        assert effective.title == "Renamed"
        assert effective.description == "Fetch features from a layer"

    def test_empty_string_deliberately_blanks_a_field(self, introspected):
        # Distinct from None. An operator can strip a misleading description
        # rather than being forced to replace it with different prose.
        effective = introspected.with_override(ToolOverride(description=""))

        assert effective.description == ""

    def test_narrowing_an_input_schema_replaces_it_wholesale(self, introspected):
        narrowed = {
            "type": "object",
            "properties": {"layer": {"type": "string", "enum": ["parcels"]}},
            "required": ["layer"],
        }
        effective = introspected.with_override(ToolOverride(input_schema=narrowed))

        # Replacement, not a deep merge: a half-merged JSON Schema is not
        # reliably a valid schema.
        assert effective.input_schema == narrowed

    def test_identity_is_not_overridable(self, introspected):
        # name and server_id are how Xylem routes an invocation. Overriding
        # either would point the name at a different tool.
        effective = introspected.with_override(
            ToolOverride(title="Renamed", description="Reworded")
        )

        assert effective.name == "GetFeatures"
        assert effective.server_id == "roots-geospatial-esri"
        assert effective.qualified_name == introspected.qualified_name

    def test_hidden_is_not_applied_by_the_merge(self, introspected):
        # Withholding is the caller's decision — an admin facet must still
        # render a hidden tool to be able to un-hide it.
        effective = introspected.with_override(ToolOverride(hidden=True))

        assert effective.description == "Fetch features from a layer"
        assert effective.name == "GetFeatures"

    def test_merge_does_not_mutate_the_introspected_definition(self, introspected):
        # A cached introspected definition must survive being merged, or the
        # second reader sees the first reader's override.
        introspected.with_override(ToolOverride(description="Reworded"))

        assert introspected.description == "Fetch features from a layer"

    def test_provenance_does_not_leak_into_the_definition(self, introspected):
        effective = introspected.with_override(
            ToolOverride(description="Reworded", updated_by="user-1")
        )

        assert not hasattr(effective, "updated_by")
        assert effective.model_dump().get("updated_by") is None
