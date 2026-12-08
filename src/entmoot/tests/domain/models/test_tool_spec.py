"""Tests for entmoot tool specification model."""

from fangorn.entmoot.domain.models.tool_spec import ToolSpecification


class TestToolSpecification:
    def test_basic_creation(self):
        spec = ToolSpecification(
            qualified_name="roots-esri.QueryFeatures",
            name="QueryFeatures",
            description="Query features from ESRI service",
            server_id="roots-geospatial-esri",
        )
        assert spec.qualified_name == "roots-esri.QueryFeatures"
        assert spec.name == "QueryFeatures"
        assert spec.server_id == "roots-geospatial-esri"

    def test_default_values(self):
        spec = ToolSpecification(
            qualified_name="server.tool",
            name="tool",
            description="desc",
            server_id="server",
        )
        assert spec.input_schema == {}
        assert spec.capabilities == []

    def test_with_schema_and_capabilities(self):
        spec = ToolSpecification(
            qualified_name="roots-ogc.GetFeatures",
            name="GetFeatures",
            description="Get features",
            server_id="roots-geospatial-ogc",
            input_schema={
                "type": "object",
                "properties": {"layer": {"type": "string"}},
            },
            capabilities=["geospatial", "query"],
        )
        assert "layer" in spec.input_schema["properties"]
        assert "geospatial" in spec.capabilities
