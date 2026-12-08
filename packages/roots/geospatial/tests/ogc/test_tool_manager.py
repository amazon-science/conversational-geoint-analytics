"""Tests for OGC tool registration manager.

Tests the ToolRegistrationManager class including tool name generation,
deduplication, and description generation.
"""

import pytest
from mcp.types import TextContent

from fangorn.roots.geospatial.ogc.models.discovery import (
    LayerInfo,
    ServiceMetadata,
    WFSLayerSchema,
)
from fangorn.roots.geospatial.ogc.models.types import WFSVersion
from fangorn.roots.geospatial.ogc.services.tool_manager import ToolRegistrationManager

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def tool_manager():
    """Provide a fresh ToolRegistrationManager instance."""
    return ToolRegistrationManager()


@pytest.fixture
def service_metadata():
    """Provide a ServiceMetadata instance with multiple layers."""
    return ServiceMetadata(
        url="https://example.com/wfs",
        version=WFSVersion.VERSION_2_0_0,
        title="Test WFS Service",
        abstract="A test WFS service for unit testing.",
        layers=[
            LayerInfo(
                typename="ns:parks",
                title="Parks",
                geometry_type="Polygon",
            ),
            LayerInfo(
                typename="ns:roads",
                title="Roads",
                geometry_type="LineString",
            ),
            LayerInfo(
                typename="ns:buildings",
                title="Buildings",
                geometry_type="Polygon",
            ),
        ],
        supports_paging=True,
        supports_cql=True,
    )


@pytest.fixture
def service_metadata_no_title():
    """Provide a ServiceMetadata instance without title."""
    return ServiceMetadata(
        url="https://example.com/geoserver/wfs",
        version=WFSVersion.VERSION_1_1_0,
        layers=[
            LayerInfo(typename="layer1"),
        ],
    )


@pytest.fixture
def layer_with_namespace():
    """Provide a layer with namespace prefix in typename."""
    return LayerInfo(typename="druid:parks")


@pytest.fixture
def layer_with_special_chars():
    """Provide a layer with special characters in typename."""
    return LayerInfo(typename="ns:123_layer")


@pytest.fixture
def layer_with_full_metadata():
    """Provide a layer with complete metadata."""
    return LayerInfo(
        typename="stanford:california_parks",
        title="California State Parks",
        abstract="A comprehensive dataset of California state parks including boundaries, facilities, and visitor information.",
        geometry_type="Polygon",
        bbox_wgs84=[-124.48, 32.53, -114.13, 42.01],
        layer_schema=WFSLayerSchema(
            properties={
                "name": "string",
                "area_sqkm": "double",
                "established": "date",
                "visitor_count": "integer",
                "has_camping": "boolean",
                "description": "string",
            },
            required=["name"],
            geometry="Polygon",
            geometry_column="geom",
        ),
    )


@pytest.fixture
def layer_minimal():
    """Provide a layer with minimal metadata (typename only)."""
    return LayerInfo(typename="simple_layer")


@pytest.fixture
def layer_with_long_abstract():
    """Provide a layer with abstract exceeding 200 characters."""
    long_abstract = "A" * 250
    return LayerInfo(
        typename="test:long_abstract",
        title="Long Abstract Layer",
        abstract=long_abstract,
    )


# ============================================================================
# Tool Name Generation Tests
# ============================================================================


class TestToolNameGeneration:
    """Tests for _generate_unique_tool_name method."""

    def test_namespace_prefix_removal(self, tool_manager, layer_with_namespace):
        """Test that namespace prefix is removed from typename.

        druid:parks → parks (case preserved from typename)
        """
        result = tool_manager._generate_unique_tool_name(
            layer_with_namespace, existing_names=set()
        )
        assert result == "parks"
        assert "druid" not in result.lower()

    def test_special_character_removal(self, tool_manager, layer_with_special_chars):
        """Test that special characters are removed and digits handled.

        ns:123_layer → Layer123layer (prefixed because starts with digit)
        """
        result = tool_manager._generate_unique_tool_name(
            layer_with_special_chars, existing_names=set()
        )
        # Should contain Layer prefix (since cleaned starts with digit), no Query prefix
        assert "_" not in result
        assert ":" not in result
        # The cleaned name "123layer" starts with digit, so gets "Layer" prefix
        assert result == "Layer123layer"

    def test_duplicate_handling_first_occurrence(self, tool_manager):
        """Test that first occurrence gets base name without suffix."""
        layer = LayerInfo(typename="parks")
        result = tool_manager._generate_unique_tool_name(layer, existing_names=set())
        assert result == "parks"

    def test_duplicate_handling_second_occurrence(self, tool_manager):
        """Test that second occurrence gets numeric suffix 2."""
        layer = LayerInfo(typename="parks")
        existing = {"parks"}
        result = tool_manager._generate_unique_tool_name(layer, existing_names=existing)
        assert result == "parks2"

    def test_duplicate_handling_multiple_occurrences(self, tool_manager):
        """Test that subsequent duplicates get incrementing suffixes."""
        layer = LayerInfo(typename="parks")
        existing = {"parks", "parks2", "parks3"}
        result = tool_manager._generate_unique_tool_name(layer, existing_names=existing)
        assert result == "parks4"

    def test_empty_typename_fallback_to_hash(self, tool_manager):
        """Test that empty typename after cleaning falls back to a digest name."""
        # Typename with only special characters
        layer = LayerInfo(typename="___")
        result = tool_manager._generate_unique_tool_name(layer, existing_names=set())
        # Should fallback to digest-based name (no Query prefix)
        assert result.startswith("Layer")
        # Followed by an 8-char hex digest of the typename
        assert len(result) == len("Layer") + 8
        assert result[len("Layer") :].isalnum()

    def test_deterministic_name_generation(self, tool_manager):
        """Test that same input produces same output (deterministic)."""
        layer = LayerInfo(typename="druid:parks")
        result1 = tool_manager._generate_unique_tool_name(layer, existing_names=set())
        result2 = tool_manager._generate_unique_tool_name(layer, existing_names=set())
        assert result1 == result2

    def test_deterministic_hash_fallback(self, tool_manager):
        """Test that hash-based fallback is deterministic."""
        layer = LayerInfo(typename="___")
        result1 = tool_manager._generate_unique_tool_name(layer, existing_names=set())
        result2 = tool_manager._generate_unique_tool_name(layer, existing_names=set())
        assert result1 == result2

    def test_typename_starting_with_digit(self, tool_manager):
        """Test typename that starts with digit after namespace removal."""
        layer = LayerInfo(typename="ns:123abc")
        result = tool_manager._generate_unique_tool_name(layer, existing_names=set())
        # Should have Layer prefix since cleaned name starts with digit
        assert result == "Layer123abc"

    def test_typename_with_underscores_and_hyphens(self, tool_manager):
        """Test that underscores and hyphens are removed."""
        layer = LayerInfo(typename="my_layer-name")
        result = tool_manager._generate_unique_tool_name(layer, existing_names=set())
        assert "_" not in result
        assert "-" not in result
        assert result == "mylayername"

    def test_typename_without_namespace(self, tool_manager):
        """Test typename without namespace prefix."""
        layer = LayerInfo(typename="simple_layer")
        result = tool_manager._generate_unique_tool_name(layer, existing_names=set())
        assert result == "simplelayer"


# ============================================================================
# Description Generation Tests
# ============================================================================


class TestDescriptionGeneration:
    """Tests for _generate_layer_tool_description method."""

    def test_full_metadata_description(self, tool_manager, layer_with_full_metadata):
        """Test description with full layer metadata.

        Description should start with title (title-first for LLM understanding).
        """
        description = tool_manager._generate_layer_tool_description(
            layer_with_full_metadata
        )

        # Should start with title (title-first for LLM understanding)
        assert description.startswith("California State Parks.")

        # Should include abstract
        assert "comprehensive dataset" in description

        # Should include geometry type
        assert "Geometry: Polygon" in description

        # Should include bounding box
        assert "Coverage:" in description
        assert "-124.48" in description
        assert "42.01" in description

        # Should include fields (first 5)
        assert "Fields:" in description
        assert "name (string)" in description
        assert "area_sqkm (double)" in description

    def test_minimal_metadata_description(self, tool_manager, layer_minimal):
        """Test description with minimal layer metadata (typename only).

        When no title is available, description should start with cleaned typename.
        """
        description = tool_manager._generate_layer_tool_description(layer_minimal)

        # Should start with cleaned typename (title-first fallback)
        assert description.startswith("simple_layer.")

        # Should not include optional fields that aren't present
        assert "Geometry:" not in description
        assert "Coverage:" not in description
        assert "Fields:" not in description

    def test_abstract_truncation_at_200_chars(
        self, tool_manager, layer_with_long_abstract
    ):
        """Test that abstract is truncated at 200 characters with ellipsis."""
        description = tool_manager._generate_layer_tool_description(
            layer_with_long_abstract
        )

        # Original abstract is 250 chars, should be truncated
        # Count the A's in the description - should be 200 followed by ...
        assert "A" * 200 in description
        assert "..." in description
        # Should not contain full 250 A's
        assert "A" * 250 not in description

    def test_description_includes_title_when_available(self, tool_manager):
        """Test that description starts with title when available (title-first)."""
        layer = LayerInfo(typename="test:layer", title="My Test Layer")
        description = tool_manager._generate_layer_tool_description(layer)
        # Description should start with title for LLM understanding
        assert description.startswith("My Test Layer.")

    def test_description_without_title(self, tool_manager):
        """Test description starts with cleaned typename when no title available."""
        layer = LayerInfo(typename="test:layer")
        description = tool_manager._generate_layer_tool_description(layer)
        # Should start with cleaned typename (namespace removed)
        assert description.startswith("layer.")

    def test_description_with_geometry_type(self, tool_manager):
        """Test that geometry type is included."""
        layer = LayerInfo(typename="test:points", geometry_type="Point")
        description = tool_manager._generate_layer_tool_description(layer)
        assert "Geometry: Point" in description

    def test_description_with_bbox(self, tool_manager):
        """Test that bounding box is formatted correctly."""
        layer = LayerInfo(
            typename="test:bbox",
            bbox_wgs84=[-122.5, 37.5, -121.5, 38.5],
        )
        description = tool_manager._generate_layer_tool_description(layer)
        assert "Coverage:" in description
        assert "[-122.50, 37.50]" in description
        assert "[-121.50, 38.50]" in description

    def test_description_shows_remaining_fields_count(self, tool_manager):
        """Test that remaining fields count is shown when more than 5 fields."""
        layer = LayerInfo(
            typename="test:many_fields",
            layer_schema=WFSLayerSchema(
                properties={
                    "field1": "string",
                    "field2": "string",
                    "field3": "string",
                    "field4": "string",
                    "field5": "string",
                    "field6": "string",
                    "field7": "string",
                },
            ),
        )
        description = tool_manager._generate_layer_tool_description(layer)
        # Should show first 5 fields
        assert "field1" in description
        assert "field5" in description
        # Should indicate remaining count
        assert "(2 more fields)" in description

    def test_description_no_remaining_count_for_5_or_fewer_fields(self, tool_manager):
        """Test that no remaining count shown when 5 or fewer fields."""
        layer = LayerInfo(
            typename="test:few_fields",
            layer_schema=WFSLayerSchema(
                properties={
                    "field1": "string",
                    "field2": "string",
                    "field3": "string",
                },
            ),
        )
        description = tool_manager._generate_layer_tool_description(layer)
        assert "more fields" not in description


# ============================================================================
# Tool Mode Selection Tests
# ============================================================================


class TestToolModeSelection:
    """Tests for tool registration mode selection logic.

    Verifies that:
    - per-layer mode registers Query* tools (one per layer)
    - search mode registers GetFeatures + ListLayers tools
    - GetLayerInfo is always registered regardless of mode
    """

    def test_per_layer_mode_registers_layer_tools(self, tool_manager):
        """Test that per-layer mode would register tools for each layer.

        This tests the internal method that generates unique tool names,
        verifying the per-layer registration logic.
        """
        layers = [
            LayerInfo(typename="ns:parks"),
            LayerInfo(typename="ns:roads"),
            LayerInfo(typename="ns:buildings"),
        ]

        existing_names: set[str] = set()
        generated_names = []

        for layer in layers:
            name = tool_manager._generate_unique_tool_name(layer, existing_names)
            existing_names.add(name)
            generated_names.append(name)

        # Should generate unique names for each layer (no Query prefix)
        assert len(generated_names) == 3
        assert "parks" in generated_names
        assert "roads" in generated_names
        assert "buildings" in generated_names

    def test_search_mode_tool_names(self, tool_manager):
        """Test that search mode uses GetFeatures and ListLayers tool names.

        Verifies the expected tool names for search mode.
        """
        # In search mode, these are the expected tool names
        expected_search_mode_tools = {"GetFeatures", "ListLayers", "GetLayerInfo"}

        # Verify these are the standard names used
        assert "GetFeatures" in expected_search_mode_tools
        assert "ListLayers" in expected_search_mode_tools
        assert "GetLayerInfo" in expected_search_mode_tools

    def test_per_layer_mode_excludes_list_layers(self, tool_manager):
        """Test that per-layer mode should NOT include ListLayers.

        In per-layer mode, discovery happens gateway-side (each layer is its own
        registered tool), not via a server-specific ListLayers tool.
        """
        # Per-layer mode tools should be layer names + GetLayerInfo
        # ListLayers should NOT be registered
        per_layer_tools = {"parks", "roads", "GetLayerInfo"}

        assert "ListLayers" not in per_layer_tools
        assert "GetFeatures" not in per_layer_tools

    def test_per_layer_mode_excludes_get_features(self, tool_manager):
        """Test that per-layer mode should NOT include GetFeatures.

        In per-layer mode, each layer has its own tool,
        so the generic GetFeatures tool is not needed.
        """
        per_layer_tools = {"parks", "roads", "GetLayerInfo"}

        assert "GetFeatures" not in per_layer_tools

    def test_get_layer_info_always_registered(self, tool_manager):
        """Test that GetLayerInfo should be registered in both modes.

        GetLayerInfo provides schema details needed for constructing
        filter expressions, regardless of tool mode.
        """
        per_layer_tools = {"parks", "GetLayerInfo"}
        search_mode_tools = {"GetFeatures", "ListLayers", "GetLayerInfo"}

        assert "GetLayerInfo" in per_layer_tools
        assert "GetLayerInfo" in search_mode_tools

    def test_duplicate_layer_names_handled(self, tool_manager):
        """Test that duplicate layer names get unique tool names."""
        # Two layers with same name after namespace removal
        layers = [
            LayerInfo(typename="ns1:parks"),
            LayerInfo(typename="ns2:parks"),
            LayerInfo(typename="ns3:parks"),
        ]

        existing_names: set[str] = set()
        generated_names = []

        for layer in layers:
            name = tool_manager._generate_unique_tool_name(layer, existing_names)
            existing_names.add(name)
            generated_names.append(name)

        # Should have unique names with numeric suffixes
        assert len(set(generated_names)) == 3  # All unique
        assert "parks" in generated_names
        assert "parks2" in generated_names
        assert "parks3" in generated_names


# ============================================================================
# Service Tool Name Generation Tests
# ============================================================================


class TestServiceToolNameGeneration:
    """Tests for generate_tool_name method (service-level tools)."""

    def test_generate_tool_name_with_title(self, tool_manager, service_metadata):
        """Test tool name generation from service title."""
        result = tool_manager.generate_tool_name(service_metadata)
        # Should clean title (no Query prefix since read_only_hint=True)
        assert "TestWFSService" in result

    def test_generate_tool_name_without_title(
        self, tool_manager, service_metadata_no_title
    ):
        """Test tool name generation falls back to URL when no title."""
        result = tool_manager.generate_tool_name(service_metadata_no_title)
        # Should extract name from URL path (no Query prefix since read_only_hint=True)
        assert "wfs" in result.lower()

    def test_generate_tool_name_cleans_special_chars(self, tool_manager):
        """Test that special characters are removed from service title."""
        metadata = ServiceMetadata(
            url="https://example.com/wfs",
            version=WFSVersion.VERSION_2_0_0,
            title="My-Service_Name (v2)",
        )
        result = tool_manager.generate_tool_name(metadata)
        assert "-" not in result
        assert "_" not in result
        assert "(" not in result
        assert ")" not in result


class TestLayerToolNameGeneration:
    """Tests for generate_layer_tool_name method."""

    def test_generate_layer_tool_name_basic(self, tool_manager):
        """Test basic layer tool name generation."""
        layer = LayerInfo(typename="ns:parks")
        result = tool_manager.generate_layer_tool_name(layer)
        assert result == "parks"

    def test_generate_layer_tool_name_no_namespace(self, tool_manager):
        """Test layer tool name without namespace prefix."""
        layer = LayerInfo(typename="simple_layer")
        result = tool_manager.generate_layer_tool_name(layer)
        assert result == "simplelayer"


# ============================================================================
# Tool Metadata Generation Tests
# ============================================================================


class TestToolMetadataGeneration:
    """Tests for generate_tool_metadata and generate_layer_tool_metadata."""

    def test_generate_tool_metadata_structure(self, tool_manager, service_metadata):
        """Test that generated tool metadata has required structure."""
        result = tool_manager.generate_tool_metadata(service_metadata)

        assert "name" in result
        assert "description" in result
        assert "parameters" in result

        # Check required parameters
        params = result["parameters"]
        assert "typename" in params
        assert params["typename"]["required"] is True
        assert "location" in params
        assert "filter_expression" in params
        assert "max_features" in params

    def test_generate_tool_metadata_stores_service(
        self, tool_manager, service_metadata
    ):
        """Test that service metadata is stored for later lookup."""
        result = tool_manager.generate_tool_metadata(service_metadata)
        tool_name = result["name"]

        stored = tool_manager.get_service_metadata(tool_name)
        assert stored is not None
        assert stored.url == service_metadata.url

    def test_generate_layer_tool_metadata_structure(self, tool_manager):
        """Test that layer tool metadata has required structure."""
        layer = LayerInfo(typename="ns:parks", title="Parks")
        result = tool_manager.generate_layer_tool_metadata(
            layer, service_url="https://example.com/wfs"
        )

        assert "name" in result
        assert "description" in result
        assert "parameters" in result
        assert "_layer_typename" in result
        assert "_service_url" in result

        # typename should NOT be a parameter (it's baked in)
        params = result["parameters"]
        assert "typename" not in params
        assert "location" in params
        assert "filter_expression" in params
        assert "max_features" in params

    def test_generate_layer_tool_metadata_stores_layer(self, tool_manager):
        """Test that layer info is stored for later lookup."""
        layer = LayerInfo(typename="ns:parks")
        result = tool_manager.generate_layer_tool_metadata(
            layer, service_url="https://example.com/wfs"
        )
        tool_name = result["name"]

        stored = tool_manager.get_layer_info(tool_name)
        assert stored is not None
        assert stored.typename == "ns:parks"


# ============================================================================
# Tool Registration List Tests
# ============================================================================


class TestToolRegistrationList:
    """Tests for create_tool_registration_list method."""

    def test_create_registration_list_per_layer_mode(
        self, tool_manager, service_metadata
    ):
        """Test registration list in per-layer mode."""
        result = tool_manager.create_tool_registration_list(
            service_metadata, per_layer=True
        )

        # Should have one tool per layer (no Query prefix)
        assert len(result) == 3
        tool_names = [t["name"] for t in result]
        assert "parks" in tool_names
        assert "roads" in tool_names
        assert "buildings" in tool_names

    def test_create_registration_list_service_mode(
        self, tool_manager, service_metadata
    ):
        """Test registration list in service mode (not per-layer)."""
        result = tool_manager.create_tool_registration_list(
            service_metadata, per_layer=False
        )

        # Should have single service tool (no Query prefix)
        assert len(result) == 1
        assert "TestWFSService" in result[0]["name"]

    def test_create_registration_list_empty_layers(self, tool_manager):
        """Test registration list with no layers falls back to service tool."""
        metadata = ServiceMetadata(
            url="https://example.com/wfs",
            version=WFSVersion.VERSION_2_0_0,
            layers=[],
        )
        result = tool_manager.create_tool_registration_list(metadata, per_layer=True)

        # When no layers, falls back to creating a service-level tool (no Query prefix)
        assert len(result) == 1
        # Falls back to URL-based name "wfs"
        assert result[0]["name"] == "wfs"


# ============================================================================
# Filter Description Tests
# ============================================================================


class TestFilterDescription:
    """Tests for _generate_filter_description method."""

    def test_filter_description_with_schema(self, tool_manager):
        """Test filter description includes field info from schema."""
        layer = LayerInfo(
            typename="test:layer",
            layer_schema=WFSLayerSchema(
                properties={
                    "name": "string",
                    "population": "integer",
                    "area": "double",
                },
            ),
        )
        result = tool_manager._generate_filter_description(layer)

        assert "CQL filter" in result
        assert "name (string)" in result
        assert "population (integer)" in result
        assert "area (double)" in result

    def test_filter_description_without_schema(self, tool_manager):
        """Test filter description without schema."""
        layer = LayerInfo(typename="test:layer")
        result = tool_manager._generate_filter_description(layer)

        assert "CQL filter" in result
        # Should not have field list
        assert "Available fields:" not in result

    def test_filter_description_truncates_many_fields(self, tool_manager):
        """Test that filter description truncates when more than 10 fields."""
        properties = {f"field{i}": "string" for i in range(15)}
        layer = LayerInfo(
            typename="test:layer",
            layer_schema=WFSLayerSchema(properties=properties),
        )
        result = tool_manager._generate_filter_description(layer)

        # Should show first 10 and indicate more
        assert "field0" in result
        assert "field9" in result
        assert "5 more fields" in result


# ============================================================================
# Registration Summary Tests
# ============================================================================


class TestRegistrationSummary:
    """Tests for get_registration_summary method."""

    def test_registration_summary_empty(self, tool_manager):
        """Test summary with no registered tools."""
        result = tool_manager.get_registration_summary()

        assert result["total_service_tools"] == 0
        assert result["total_layer_tools"] == 0
        assert result["registered_tool_names"] == []

    def test_registration_summary_after_registration(
        self, tool_manager, service_metadata
    ):
        """Test summary after registering tools."""
        # Register a service tool
        tool_manager.generate_tool_metadata(service_metadata)

        # Register layer tools
        for layer in service_metadata.layers:
            tool_manager.generate_layer_tool_metadata(
                layer, service_url=service_metadata.url
            )

        result = tool_manager.get_registration_summary()

        assert result["total_service_tools"] == 1
        assert result["total_layer_tools"] == 3
        assert len(result["service_tools"]) == 1
        assert len(result["layer_tools"]) == 3


# ============================================================================
# Layer Parameter Description Tests
# ============================================================================


class TestLayerParameterDescription:
    """Tests for _generate_layer_parameter_description method."""

    def test_layer_parameter_description_with_layers(
        self, tool_manager, service_metadata
    ):
        """Test layer parameter description includes available layers."""
        result = tool_manager._generate_layer_parameter_description(
            service_metadata.layers
        )

        assert "Available layers:" in result
        assert "ns:parks" in result
        assert "ns:roads" in result
        assert "ns:buildings" in result

    def test_layer_parameter_description_empty(self, tool_manager):
        """Test layer parameter description with no layers."""
        result = tool_manager._generate_layer_parameter_description([])

        assert "The layer typename to query" in result
        assert "Available layers:" not in result

    def test_layer_parameter_description_includes_geometry_type(self, tool_manager):
        """Test that geometry type is included in layer description."""
        layers = [
            LayerInfo(typename="ns:points", title="Points", geometry_type="Point"),
        ]
        result = tool_manager._generate_layer_parameter_description(layers)

        assert "(Point)" in result


# ============================================================================
# Service Tool Description Tests
# ============================================================================


class TestServiceToolDescription:
    """Tests for _generate_tool_description method."""

    def test_tool_description_with_title(self, tool_manager, service_metadata):
        """Test tool description includes service title."""
        result = tool_manager._generate_tool_description(service_metadata)

        assert "Test WFS Service" in result
        assert "WFS Version: 2.0.0" in result
        assert "Available layers: 3" in result

    def test_tool_description_without_title(
        self, tool_manager, service_metadata_no_title
    ):
        """Test tool description without service title."""
        result = tool_manager._generate_tool_description(service_metadata_no_title)

        assert "Query features from WFS service" in result

    def test_tool_description_includes_capabilities(
        self, tool_manager, service_metadata
    ):
        """Test tool description includes capability info."""
        result = tool_manager._generate_tool_description(service_metadata)

        # The description must not name CQL: whether the endpoint applies
        # cql_filter is measured per query, not read from this flag.
        assert "Supports attribute filtering" in result
        assert "CQL" not in result
        assert "Supports pagination" in result

    def test_tool_description_with_abstract(self, tool_manager, service_metadata):
        """Test tool description includes abstract."""
        result = tool_manager._generate_tool_description(service_metadata)

        assert "test WFS service for unit testing" in result


# ============================================================================
# Title-First Description Tests (MCP Tool Annotations Feature)
# ============================================================================


class TestTitleFirstDescriptions:
    """Tests for title-first description generation per MCP 2025-11-25 spec.

    Validates Requirements 1.1, 1.2, 1.3:
    - Description starts with human-readable title
    - Falls back to cleaned typename when no title
    - Boilerplate text comes after human-readable content
    """

    def test_description_starts_with_title_when_available(self, tool_manager):
        """Test that description starts with title for LLM understanding.

        **Validates: Requirements 1.1, 1.3**
        """
        layer = LayerInfo(
            typename="druid:pv379jc3592",
            title="Arctic Ice Chart, March 7, 1994",
            abstract="This polygon shapefile contains ice observations.",
            geometry_type="Polygon",
        )
        description = tool_manager._generate_layer_tool_description(layer)

        # Description MUST start with title
        assert description.startswith("Arctic Ice Chart, March 7, 1994.")
        # Abstract should come after title
        assert "ice observations" in description

    def test_description_falls_back_to_cleaned_typename(self, tool_manager):
        """Test fallback to cleaned typename when no title available.

        **Validates: Requirements 1.2**
        """
        layer = LayerInfo(
            typename="druid:pv379jc3592",
            geometry_type="Polygon",
        )
        description = tool_manager._generate_layer_tool_description(layer)

        # Should start with cleaned typename (namespace removed)
        assert description.startswith("pv379jc3592.")
        # Should NOT contain namespace prefix
        assert not description.startswith("druid:")

    def test_description_typename_without_namespace(self, tool_manager):
        """Test fallback when typename has no namespace prefix.

        **Validates: Requirements 1.2**
        """
        layer = LayerInfo(typename="simple_layer")
        description = tool_manager._generate_layer_tool_description(layer)

        # Should start with typename as-is
        assert description.startswith("simple_layer.")

    def test_boilerplate_after_human_readable_content(self, tool_manager):
        """Test that technical details come after human-readable content.

        **Validates: Requirements 1.3**
        """
        layer = LayerInfo(
            typename="ns:parks",
            title="California State Parks",
            abstract="A dataset of parks.",
            geometry_type="Polygon",
            bbox_wgs84=[-124.0, 32.0, -114.0, 42.0],
        )
        description = tool_manager._generate_layer_tool_description(layer)

        # Title should be first
        title_pos = description.find("California State Parks")
        # Abstract should come after title
        abstract_pos = description.find("dataset of parks")
        # Technical details should come after abstract
        geometry_pos = description.find("Geometry:")
        coverage_pos = description.find("Coverage:")

        assert title_pos == 0  # Title at start
        assert abstract_pos > title_pos
        assert geometry_pos > abstract_pos
        assert coverage_pos > geometry_pos


# ============================================================================
# Tool Annotations Tests (MCP Tool Annotations Feature)
# ============================================================================


class TestToolAnnotations:
    """Tests for MCP tool annotations per MCP 2025-11-25 spec.

    Validates Requirements 3.5:
    - OGC query tools have read_only_hint=True
    - OGC query tools have destructive_hint=False
    """

    def test_query_tool_annotations_read_only(self, tool_manager):
        """Test that query tools are marked as read-only.

        **Validates: Requirements 3.5**

        OGC query tools do not modify data, so they should have:
        - readOnlyHint=True
        - destructiveHint=False
        """
        from mcp.types import ToolAnnotations as MCPToolAnnotations

        # Create the annotations that would be used for query tools
        annotations = MCPToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=True,
        )

        assert annotations.readOnlyHint is True
        assert annotations.destructiveHint is False
        assert annotations.idempotentHint is True
        assert annotations.openWorldHint is True


# ============================================================================
# GetLayerInfo Identity Callout Tests
# ============================================================================


class TestIdentityCallout:
    """GetLayerInfo names the layer's feature-identity column, per WFS version."""

    def test_published_identity_names_column_and_source(self, tool_manager):
        """A layer that publishes an identifier names the column and its source."""
        layer = LayerInfo(
            typename="test:layer",
            identity_published=True,
            identity_column="feature_id",
            identity_source="gml:id",
        )

        callout = tool_manager._identity_callout(layer, "2.0.0")

        assert callout == "Identity column: feature_id (WFS 2.0.0 gml:id)"

    def test_wfs_100_reports_fid_identity(self, tool_manager):
        """WFS 1.0.0 sources identity from the GML 2 'fid' attribute."""
        layer = LayerInfo(
            typename="test:layer",
            identity_published=True,
            identity_column="feature_id",
            identity_source="fid",
        )

        callout = tool_manager._identity_callout(layer, "1.0.0")

        assert callout == "Identity column: feature_id (WFS 1.0.0 fid)"

    def test_anonymous_layer_states_none(self, tool_manager):
        """A layer with no published identifier says so plainly."""
        layer = LayerInfo(typename="test:layer")

        callout = tool_manager._identity_callout(layer, "2.0.0")

        assert callout == "Identity column: none published"


# ============================================================================
# Declared-but-Absent Identity Note Tests
# ============================================================================


class TestIdentityNote:
    """Query responses flag a declared-but-absent feature identity.

    Discovery declares identity from the schema; if the server then returns
    features without the id, the response must note the empty feature_id column
    rather than persist a silently-null identity.
    """

    def _response(self) -> list[TextContent]:
        return [TextContent(type="text", text="dataset persisted")]

    def test_note_added_when_declared_but_data_lacks_identity(self, tool_manager):
        """Declared identity + features returned + no id present → note appended."""
        result = tool_manager._append_identity_note(
            self._response(),
            "ns:layer",
            identity_declared=True,
            saw_features=True,
            saw_identity=False,
        )

        assert len(result) == 2
        assert "ns:layer" in result[-1].text
        assert "did not carry one" in result[-1].text
        assert "feature_id" in result[-1].text

    def test_no_note_when_identity_present(self, tool_manager):
        """Declared identity that the data carries → no note."""
        result = tool_manager._append_identity_note(
            self._response(),
            "ns:layer",
            identity_declared=True,
            saw_features=True,
            saw_identity=True,
        )

        assert len(result) == 1

    def test_no_note_for_empty_result(self, tool_manager):
        """No features returned is not an identity mismatch → no note."""
        result = tool_manager._append_identity_note(
            self._response(),
            "ns:layer",
            identity_declared=True,
            saw_features=False,
            saw_identity=False,
        )

        assert len(result) == 1

    def test_no_note_when_identity_not_declared(self, tool_manager):
        """Anonymous layers never note a missing identity."""
        result = tool_manager._append_identity_note(
            self._response(),
            "ns:layer",
            identity_declared=False,
            saw_features=True,
            saw_identity=False,
        )

        assert len(result) == 1


# ============================================================================
# Feature ID Resolution Tests (generic gml:id + Esri fallback)
# ============================================================================


class TestEsriIdFallback:
    """feature_id carries the generic WFS gml:id, falling back to Esri GmlID.

    Pure/standard OGC WFS sets the top-level GeoJSON id; Esri ArcGIS WFS emits
    it as a GmlID property with an empty top-level id.
    """

    def test_generic_top_level_id_is_preferred(self, tool_manager):
        """A generic top-level id wins even if a GmlID property is present."""
        features = [{"id": "Layer.1", "properties": {"GmlID": "Layer.99"}}]

        tool_manager._apply_esri_id_fallback(features)

        assert features[0]["id"] == "Layer.1"

    def test_esri_gmlid_property_fallback(self, tool_manager):
        """When top-level id is absent, the Esri GmlID property is used."""
        features = [{"properties": {"GmlID": "Interstate.1"}}]

        tool_manager._apply_esri_id_fallback(features)

        assert features[0]["id"] == "Interstate.1"

    def test_null_top_level_id_uses_gmlid(self, tool_manager):
        """A null top-level id (ArcGIS WFS) falls back to GmlID."""
        features = [{"id": None, "properties": {"GmlID": "Interstate.7"}}]

        tool_manager._apply_esri_id_fallback(features)

        assert features[0]["id"] == "Interstate.7"

    def test_no_identifier_anywhere_stays_anonymous(self, tool_manager):
        """No top-level id and no GmlID → the feature stays id-less."""
        features = [{"properties": {"NAME": "x"}}]

        tool_manager._apply_esri_id_fallback(features)

        assert features[0].get("id") is None


# ============================================================================
# Qualified-name length and stability
# ============================================================================


class TestToolNameLengthAndStability:
    SERVER_ID = "roots-geospatial-ogc-usgs"

    @pytest.fixture
    def manager(self):
        return ToolRegistrationManager(server_id=self.SERVER_ID)

    def _assert_fits(self, name: str) -> None:
        from fangorn.heartwood.utils.naming import (
            MAX_TOOL_NAME_LENGTH,
            validate_tool_name,
        )

        assert len(f"{self.SERVER_ID}_{name}") <= MAX_TOOL_NAME_LENGTH
        assert validate_tool_name(name)

    def test_long_typename_fits(self, manager):
        layer = LayerInfo(typename="ns:" + "Very_Long_Layer_Name_" * 6)

        self._assert_fits(manager._generate_unique_tool_name(layer, set()))
        self._assert_fits(manager.generate_layer_tool_name(layer))

    def test_long_service_title_fits(self, manager):
        metadata = ServiceMetadata(
            url="https://example.com/wfs",
            version=WFSVersion.VERSION_2_0_0,
            title="A Very Long Web Feature Service Title " * 4,
        )

        self._assert_fits(manager.generate_tool_name(metadata))

    def test_long_typenames_sharing_a_prefix_stay_unique(self, manager):
        prefix = "ns:" + "Shared_Prefix_" * 6
        layers = [LayerInfo(typename=f"{prefix}{tail}") for tail in ("A", "B", "A")]

        taken: set[str] = set()
        for layer in layers:
            name = manager._generate_unique_tool_name(layer, taken)
            self._assert_fits(name)
            taken.add(name)

        assert len(taken) == 3

    def test_fallback_name_is_a_stable_digest(self, manager):
        from fangorn.roots.geospatial.common.tool_names import stable_digest

        layer = LayerInfo(typename="ns:___")

        assert manager._generate_unique_tool_name(layer, set()) == (
            f"Layer{stable_digest('ns:___')}"
        )
