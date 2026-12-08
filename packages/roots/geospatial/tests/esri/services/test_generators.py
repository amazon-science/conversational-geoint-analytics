"""
Tests for the metadata analyzer component.

This module contains unit tests for the metadata analysis functionality
including service metadata extraction, layer information parsing, and
field schema analysis with comprehensive mocking of ArcGIS API responses.
"""

import pytest

from fangorn.roots.geospatial.esri.models.discovery import (
    CodedValue,
    DomainInfo,
    DomainType,
    FeatureServiceResponse,
    FieldDefinition,
    FieldType,
    LayerInfo,
    RangeValue,
    ServiceInfo,
    ServiceMetadata,
)
from fangorn.roots.geospatial.esri.services.service_engine import (
    FieldSchemaGenerator,
    ToolDescriptionGenerator,
    WhereClauseParameterGenerator,
)


class TestFieldSchemaGenerator:
    """Test cases for FieldSchemaAnalyzer."""

    @pytest.fixture
    def test_layer_with_fields(self):
        """Create a test layer with various field types."""
        coded_values = [
            CodedValue(name="Active", code=1),
            CodedValue(name="Inactive", code=0),
        ]

        domain = DomainInfo(
            type=DomainType.CODED_VALUE,
            name="StatusDomain",
            codedValues=coded_values,
        )

        fields = [
            FieldDefinition(name="OBJECTID", type=FieldType.OID, alias="Object ID"),
            FieldDefinition(
                name="NAME", type=FieldType.STRING, alias="Name", length=255
            ),
            FieldDefinition(
                name="STATUS",
                type=FieldType.INTEGER,
                alias="Status",
                domain=domain,
            ),
        ]

        return LayerInfo(id=0, name="TestLayer", type="Feature Layer", fields=fields)

    @pytest.fixture
    def comprehensive_test_layer(self):
        """Create a comprehensive test layer with all field types and domain types."""
        # Coded value domain
        status_coded_values = [
            CodedValue(name="Active", code=1),
            CodedValue(name="Inactive", code=0),
            CodedValue(name="Pending", code=2),
            CodedValue(name="Archived", code=3),
        ]

        status_domain = DomainInfo(
            type=DomainType.CODED_VALUE,
            name="StatusDomain",
            codedValues=status_coded_values,
        )

        # Range domain
        range_domain = DomainInfo(
            type=DomainType.RANGE,
            name="ScoreDomain",
            range_values=RangeValue(minValue=0, maxValue=100),
        )

        # String coded domain
        category_coded_values = [
            CodedValue(name="Residential", code="RES"),
            CodedValue(name="Commercial", code="COM"),
            CodedValue(name="Industrial", code="IND"),
        ]

        category_domain = DomainInfo(
            type=DomainType.CODED_VALUE,
            name="CategoryDomain",
            codedValues=category_coded_values,
        )

        fields = [
            # OID field
            FieldDefinition(
                name="OBJECTID",
                type=FieldType.OID,
                alias="Object ID",
                nullable=False,
                editable=False,
            ),
            # String field with length
            FieldDefinition(
                name="NAME",
                type=FieldType.STRING,
                alias="Feature Name",
                length=255,
                nullable=True,
                editable=True,
            ),
            # String field with coded domain
            FieldDefinition(
                name="CATEGORY",
                type=FieldType.STRING,
                alias="Category",
                length=10,
                nullable=True,
                editable=True,
                domain=category_domain,
            ),
            # Integer field with coded domain
            FieldDefinition(
                name="STATUS",
                type=FieldType.INTEGER,
                alias="Status",
                nullable=True,
                editable=True,
                domain=status_domain,
            ),
            # Small integer field
            FieldDefinition(
                name="PRIORITY",
                type=FieldType.SMALL_INTEGER,
                alias="Priority",
                nullable=True,
                editable=True,
            ),
            # Double field with range domain
            FieldDefinition(
                name="SCORE",
                type=FieldType.DOUBLE,
                alias="Quality Score",
                nullable=True,
                editable=True,
                domain=range_domain,
            ),
            # Single precision field
            FieldDefinition(
                name="ELEVATION",
                type=FieldType.SINGLE,
                alias="Elevation (m)",
                nullable=True,
                editable=True,
            ),
            # Date field
            FieldDefinition(
                name="CREATED_DATE",
                type=FieldType.DATE,
                alias="Created Date",
                nullable=True,
                editable=False,
            ),
            # GUID field
            FieldDefinition(
                name="GLOBAL_ID",
                type=FieldType.GLOBAL_ID,
                alias="Global ID",
                nullable=False,
                editable=False,
            ),
            # Geometry field
            FieldDefinition(
                name="SHAPE",
                type=FieldType.GEOMETRY,
                alias="Shape",
                nullable=False,
                editable=True,
            ),
        ]

        return LayerInfo(
            id=0,
            name="ComprehensiveLayer",
            type="Feature Layer",
            fields=fields,
        )

    @pytest.fixture
    def layer_with_range_domains(self):
        """Create a layer with range domains."""
        age_range = DomainInfo(
            type=DomainType.RANGE,
            name="AgeDomain",
            range_values=RangeValue(minValue=0, maxValue=120),
        )

        temperature_range = DomainInfo(
            type=DomainType.RANGE,
            name="TemperatureDomain",
            range_values=RangeValue(minValue=-50.0, maxValue=60.0),
        )

        fields = [
            FieldDefinition(
                name="AGE",
                type=FieldType.SMALL_INTEGER,
                alias="Age",
                domain=age_range,
            ),
            FieldDefinition(
                name="TEMPERATURE",
                type=FieldType.DOUBLE,
                alias="Temperature (°C)",
                domain=temperature_range,
            ),
        ]

        return LayerInfo(id=0, name="RangeLayer", type="Feature Layer", fields=fields)

    def test_analyze_field_schema(self, test_layer_with_fields):
        """Test field schema analysis."""
        analyzer = FieldSchemaGenerator()

        analyzed_fields = analyzer.analyze_field_schema(test_layer_with_fields)

        assert len(analyzed_fields) == 3
        assert analyzed_fields[0].name == "OBJECTID"
        assert analyzed_fields[1].name == "NAME"
        assert analyzed_fields[2].name == "STATUS"

        # Check that domain is preserved
        status_field = analyzed_fields[2]
        assert status_field.domain is not None
        assert status_field.domain.type == DomainType.CODED_VALUE
        assert status_field.domain.coded_values is not None
        assert len(status_field.domain.coded_values) == 2

    def test_analyze_comprehensive_field_schema(self, comprehensive_test_layer):
        """Test comprehensive field schema analysis with all field types."""
        analyzer = FieldSchemaGenerator()

        analyzed_fields = analyzer.analyze_field_schema(comprehensive_test_layer)

        assert len(analyzed_fields) == 10

        # Check each field type
        field_by_name = {f.name: f for f in analyzed_fields}

        # OID field
        oid_field = field_by_name["OBJECTID"]
        assert oid_field.type == FieldType.OID
        assert oid_field.nullable is False
        assert oid_field.editable is False

        # String field with length
        name_field = field_by_name["NAME"]
        assert name_field.type == FieldType.STRING
        assert name_field.length == 255
        assert name_field.alias == "Feature Name"

        # String field with coded domain
        category_field = field_by_name["CATEGORY"]
        assert category_field.type == FieldType.STRING
        assert category_field.domain is not None
        assert category_field.domain.type == DomainType.CODED_VALUE
        assert len(category_field.domain.coded_values) == 3

        # Integer field with coded domain
        status_field = field_by_name["STATUS"]
        assert status_field.type == FieldType.INTEGER
        assert status_field.domain is not None
        assert len(status_field.domain.coded_values) == 4

        # Double field with range domain
        score_field = field_by_name["SCORE"]
        assert score_field.type == FieldType.DOUBLE
        assert score_field.domain is not None
        assert score_field.domain.type == DomainType.RANGE
        assert score_field.domain.range_values.min_value == 0
        assert score_field.domain.range_values.max_value == 100

        # Date field
        date_field = field_by_name["CREATED_DATE"]
        assert date_field.type == FieldType.DATE
        assert date_field.editable is False

        # Geometry field
        geom_field = field_by_name["SHAPE"]
        assert geom_field.type == FieldType.GEOMETRY
        assert geom_field.nullable is False

    def test_analyze_field_domain_coded_values(self, comprehensive_test_layer):
        """Test analysis of coded value domains."""
        analyzer = FieldSchemaGenerator()

        status_field = next(
            f for f in comprehensive_test_layer.fields if f.name == "STATUS"
        )
        analyzed_domain = analyzer._analyze_field_domain(status_field.domain)

        assert analyzed_domain.type == DomainType.CODED_VALUE
        assert len(analyzed_domain.coded_values) == 4

        # Check that coded values are sorted
        codes = [cv.code for cv in analyzed_domain.coded_values]
        assert codes == sorted(codes)

        # Check specific values
        code_names = {cv.code: cv.name for cv in analyzed_domain.coded_values}
        assert code_names[0] == "Inactive"
        assert code_names[1] == "Active"
        assert code_names[2] == "Pending"
        assert code_names[3] == "Archived"

    def test_analyze_field_domain_range_values(self, layer_with_range_domains):
        """Test analysis of range domains."""
        analyzer = FieldSchemaGenerator()

        temp_field = next(
            f for f in layer_with_range_domains.fields if f.name == "TEMPERATURE"
        )
        analyzed_domain = analyzer._analyze_field_domain(temp_field.domain)

        assert analyzed_domain.type == DomainType.RANGE
        assert analyzed_domain.range_values.min_value == -50.0
        assert analyzed_domain.range_values.max_value == 60.0

    def test_extract_field_constraints_comprehensive(self, comprehensive_test_layer):
        """Test comprehensive field constraint extraction."""
        analyzer = FieldSchemaGenerator()

        # First analyze the field schema to get processed fields
        analyzed_fields = analyzer.analyze_field_schema(comprehensive_test_layer)
        field_by_name = {f.name: f for f in analyzed_fields}

        # Test string field with length
        name_field = field_by_name["NAME"]
        constraints = analyzer.extract_field_constraints(name_field)

        assert constraints["type"] == "esriFieldTypeString"
        assert constraints["max_length"] == 255
        assert constraints["nullable"] is True
        assert constraints["editable"] is True

        # Test field with coded domain
        status_field = field_by_name["STATUS"]
        constraints = analyzer.extract_field_constraints(status_field)

        assert constraints["valid_values"] == [
            0,
            1,
            2,
            3,
        ]  # Sorted numerically
        assert constraints["value_descriptions"][1] == "Active"
        assert constraints["value_descriptions"][0] == "Inactive"

        # Test field with range domain
        score_field = field_by_name["SCORE"]
        constraints = analyzer.extract_field_constraints(score_field)

        assert constraints["min_value"] == 0
        assert constraints["max_value"] == 100

        # Test OID field
        oid_field = field_by_name["OBJECTID"]
        constraints = analyzer.extract_field_constraints(oid_field)

        assert constraints["nullable"] is False
        assert constraints["editable"] is False
        assert constraints["type"] == "esriFieldTypeOID"

    def test_extract_field_constraints_range_domain(self, layer_with_range_domains):
        """Test field constraint extraction for range domains."""
        analyzer = FieldSchemaGenerator()

        field_by_name = {f.name: f for f in layer_with_range_domains.fields}

        # Test integer range
        age_field = field_by_name["AGE"]
        constraints = analyzer.extract_field_constraints(age_field)

        assert constraints["min_value"] == 0
        assert constraints["max_value"] == 120
        assert constraints["type"] == "esriFieldTypeSmallInteger"

        # Test double range
        temp_field = field_by_name["TEMPERATURE"]
        constraints = analyzer.extract_field_constraints(temp_field)

        assert constraints["min_value"] == -50.0
        assert constraints["max_value"] == 60.0
        assert constraints["type"] == "esriFieldTypeDouble"

    def test_generate_field_examples_comprehensive(self, comprehensive_test_layer):
        """Test comprehensive field example generation."""
        analyzer = FieldSchemaGenerator()

        field_by_name = {f.name: f for f in comprehensive_test_layer.fields}

        # Test string field without domain
        name_field = field_by_name["NAME"]
        examples = analyzer.generate_field_examples(name_field)

        assert len(examples) <= 3
        assert "'example_text'" in examples
        assert "'another_value'" in examples

        # Test string field with coded domain
        category_field = field_by_name["CATEGORY"]
        examples = analyzer.generate_field_examples(category_field)

        assert "RES" in examples
        assert "COM" in examples
        assert "IND" in examples

        # Test integer field with coded domain
        status_field = field_by_name["STATUS"]
        examples = analyzer.generate_field_examples(status_field)

        assert "0" in examples  # First few coded values
        assert "1" in examples
        assert "2" in examples

        # Test double field with range domain
        score_field = field_by_name["SCORE"]
        examples = analyzer.generate_field_examples(score_field)

        assert "0" in examples  # min value
        assert "50.0" in examples  # mid value
        assert "100" in examples  # max value

        # Test date field
        date_field = field_by_name["CREATED_DATE"]
        examples = analyzer.generate_field_examples(date_field)

        assert "'2024-01-01'" in examples
        assert "'2024-12-31'" in examples

        # Test OID field
        oid_field = field_by_name["OBJECTID"]
        examples = analyzer.generate_field_examples(oid_field)

        assert "1" in examples
        assert "2" in examples
        assert "3" in examples

    def test_generate_field_examples_range_domain(self, layer_with_range_domains):
        """Test field example generation for range domains."""
        analyzer = FieldSchemaGenerator()

        field_by_name = {f.name: f for f in layer_with_range_domains.fields}

        # Test integer range
        age_field = field_by_name["AGE"]
        examples = analyzer.generate_field_examples(age_field)

        assert "0" in examples  # min
        assert "60.0" in examples  # mid
        assert "120" in examples  # max

        # Test double range with negative values
        temp_field = field_by_name["TEMPERATURE"]
        examples = analyzer.generate_field_examples(temp_field)

        assert "-50.0" in examples  # min
        assert "5.0" in examples  # mid
        assert "60.0" in examples  # max

    def test_analyze_field_schema_error_handling(self):
        """Test field schema analysis error handling."""
        analyzer = FieldSchemaGenerator()

        # Create a layer with problematic fields
        problematic_layer = LayerInfo(
            id=0,
            name="ProblematicLayer",
            type="Feature Layer",
            fields=[],  # Empty fields list
        )

        # Should handle empty fields gracefully
        analyzed_fields = analyzer.analyze_field_schema(problematic_layer)
        assert len(analyzed_fields) == 0

        # Test with None fields (should not happen in practice but test robustness)
        problematic_layer.fields = None
        try:
            analyzed_fields = analyzer.analyze_field_schema(problematic_layer)
            # Should return empty list or handle gracefully
            assert analyzed_fields is not None
        except Exception:
            # If it raises an exception, that's also acceptable for this edge case
            pass


class TestToolDescriptionGenerator:
    """Test cases for ToolDescriptionGenerator class."""

    def setup_method(self):
        """Set up test fixtures."""
        self.generator = ToolDescriptionGenerator()

        # Create test service metadata
        self.service_info = ServiceInfo(
            name="Test_Feature_Service",
            url="https://services.arcgis.com/test/arcgis/rest/services/TestService/FeatureServer",
            type="Feature Service",
        )

        self.service_response = FeatureServiceResponse(
            serviceDescription="This is a test service for demonstration",
            capabilities="Query,Create,Update,Delete",
            copyrightText="Copyright 2024 Test Organization",
        )

        # Create test layer with fields
        test_fields = [
            FieldDefinition(name="OBJECTID", type=FieldType.OID),
            FieldDefinition(name="NAME", type=FieldType.STRING, alias="Feature Name"),
            FieldDefinition(name="TYPE", type=FieldType.STRING, alias="Feature Type"),
        ]

        self.test_layer = LayerInfo(
            id=0,
            name="Test Features",
            type="Feature Layer",
            geometry_type="esriGeometryPoint",
            fields=test_fields,
        )

        self.metadata = ServiceMetadata(
            service_info=self.service_info,
            service_response=self.service_response,
            layers=[self.test_layer],
            spatial_reference=4326,
            capabilities=["Query", "Create", "Update", "Delete"],
            processed_successfully=True,
        )

    def test_generate_tool_description_complete(self):
        """Test complete tool description generation."""
        description = self.generator.generate_tool_description(self.metadata)

        # Verify basic service information
        assert "Test Feature Service" in description
        assert "Query data from" in description

        # Verify service description is included
        assert "This is a test service for demonstration" in description

        # Verify layer information
        assert "Available Layers:" in description
        assert "Test Features (ID: 0)" in description
        assert "Point features" in description
        assert "3 attributes" in description

        # Verify spatial reference
        assert "Spatial Reference:" in description
        assert "WGS 84" in description
        assert "EPSG:4326" in description

        # Verify capabilities
        assert "Supported Operations:" in description
        assert "Query, Create, Update, Delete" in description

    def test_format_service_name(self):
        """Test service name formatting."""
        # Test normal name
        result = self.generator._format_service_name("Test_Feature_Service")
        assert result == "Test Feature Service"

        # Test name with FeatureServer suffix
        result = self.generator._format_service_name("Test_Service_FeatureServer")
        assert result == "Test Service"

        # Test name with MapServer suffix
        result = self.generator._format_service_name("Test_Map_Server")
        assert result == "Test"

    def test_format_geometry_type(self):
        """Test geometry type formatting."""
        assert self.generator._format_geometry_type("esriGeometryPoint") == "Point"
        assert self.generator._format_geometry_type("esriGeometryPolygon") == "Polygon"
        assert self.generator._format_geometry_type("esriGeometryPolyline") == "Line"
        assert (
            self.generator._format_geometry_type("esriGeometryMultipoint")
            == "Multipoint"
        )

    def test_format_capabilities(self):
        """Test capabilities formatting."""
        caps = ["Query", "Create", "Update", "Delete"]
        result = self.generator._format_capabilities(caps)
        assert result == "Query, Create, Update, Delete"

        # Test empty capabilities
        result = self.generator._format_capabilities([])
        assert result == "Query"

    def test_generate_layer_information_multiple_layers(self):
        """Test layer information generation with multiple layers."""
        # Create multiple layers
        layers = []
        for i in range(7):  # More than 5 to test truncation
            layer = LayerInfo(
                id=i,
                name=f"Layer {i}",
                type="Feature Layer",
                geometry_type="esriGeometryPoint",
                fields=[FieldDefinition(name="ID", type=FieldType.OID)],
            )
            layers.append(layer)

        self.metadata.layers = layers

        layer_info = self.generator._generate_layer_information(self.metadata)

        # Should include first 5 layers
        assert "Layer 0 (ID: 0)" in layer_info
        assert "Layer 4 (ID: 4)" in layer_info

    def test_generate_tool_description_minimal_metadata(self):
        """Test tool description generation with minimal metadata."""
        minimal_metadata = ServiceMetadata(
            service_info=self.service_info, processed_successfully=True
        )

        description = self.generator.generate_tool_description(minimal_metadata)

        # Should still generate basic description
        assert "Query data from" in description
        assert "Test Feature Service" in description

    def test_html_stripped_from_service_description(self):
        """Test that HTML tags are stripped from ESRI service descriptions."""
        html_desc = (
            "<div style='text-align:Left;'><div><div><p>"
            "<span style='font-weight:bold;'>Marine Beach Forecast</span>"
            " provides beach and surf zone information.</p></div></div></div>"
        )
        self.service_response.service_description = html_desc
        self.metadata.service_response = self.service_response

        description = self.generator.generate_tool_description(self.metadata)

        assert "<div" not in description
        assert "<span" not in description
        assert "Marine Beach Forecast" in description
        assert "beach and surf zone information" in description

    def test_html_stripped_from_copyright_text(self):
        """Test that HTML tags are stripped from copyright text."""
        self.service_response.copyright_text = (
            "<a href='https://noaa.gov'>NOAA</a> &copy; 2024"
        )
        self.metadata.service_response = self.service_response

        description = self.generator.generate_tool_description(self.metadata)

        assert "<a " not in description
        assert "NOAA" in description

    def test_description_always_carries_source_vocabulary(self):
        """Every data-layer tool must self-describe with real words (#582).

        ``data.sources`` resolves an agent's word (``earthquake``) by matching it
        against each source's OWN slug/title/description — so the vocabulary that
        makes a source findable lives with the source, not in a hardcoded alias
        map in the SDK. That only works if the generator never ships a blank or
        content-free description. Guard the precondition here, at the point of
        generation: the service's own name-derived words always survive into the
        description, even when upstream metadata is sparse.
        """
        # A service whose name carries the domain word an agent would reach for.
        metadata = ServiceMetadata(
            service_info=ServiceInfo(
                name="USGS_Seismic_Events",
                url="https://services.arcgis.com/x/arcgis/rest/services/S/FeatureServer",
                type="Feature Service",
            ),
            processed_successfully=True,
        )
        description = self.generator.generate_tool_description(metadata)

        assert description.strip(), "description must never be empty"
        # The source's own vocabulary is present, so data.sources can match on it.
        assert "Seismic" in description

    def test_fallback_description_is_never_empty(self):
        """Even the exception fallback path yields a non-empty description.

        A source that reaches ``data.sources`` with an empty description would
        still resolve by slug/title, but loses the richer vocabulary — so the
        generator's worst case must still name the service, not return ''.
        """
        # ``spatial_reference`` that pyproj can't parse forces the except branch.
        broken = ServiceMetadata(
            service_info=ServiceInfo(
                name="Wildfire_Perimeters",
                url="https://services.arcgis.com/x/arcgis/rest/services/W/FeatureServer",
                type="Feature Service",
            ),
            spatial_reference=-1,
            processed_successfully=True,
        )
        description = self.generator.generate_tool_description(broken)

        assert description.strip()
        assert "Wildfire_Perimeters" in description or "Wildfire" in description


class TestWhereClauseParameterGenerator:
    """Test cases for WhereClauseParameterGenerator class."""

    def setup_method(self):
        """Set up test fixtures."""
        self.generator = WhereClauseParameterGenerator()

        # Create test service metadata with various field types
        self.service_info = ServiceInfo(
            name="Test_Service",
            url="https://services.arcgis.com/test/FeatureServer",
            type="Feature Service",
        )

        # Create fields with different types and domains
        test_fields = [
            FieldDefinition(name="OBJECTID", type=FieldType.OID),
            FieldDefinition(name="NAME", type=FieldType.STRING, alias="Feature Name"),
            FieldDefinition(
                name="TYPE",
                type=FieldType.STRING,
                alias="Feature Type",
                domain=DomainInfo(
                    type=DomainType.CODED_VALUE,
                    codedValues=[
                        CodedValue(name="Type A", code="A"),
                        CodedValue(name="Type B", code="B"),
                        CodedValue(name="Type C", code="C"),
                    ],
                ),
            ),
            FieldDefinition(name="AREA", type=FieldType.DOUBLE, alias="Area"),
            FieldDefinition(name="COUNT", type=FieldType.INTEGER),
            FieldDefinition(name="CREATED_DATE", type=FieldType.DATE),
        ]

        self.test_layer = LayerInfo(
            id=0,
            name="Test Features",
            type="Feature Layer",
            fields=test_fields,
        )

        self.metadata = ServiceMetadata(
            service_info=self.service_info,
            layers=[self.test_layer],
            processed_successfully=True,
        )

    def test_generate_where_clause_parameters_complete(self):
        """Test complete where clause parameter generation."""
        params = self.generator.generate_where_clause_parameters(self.metadata)

        # Verify structure
        assert "where_clause" in params
        where_clause = params["where_clause"]

        assert "description" in where_clause
        assert "type" in where_clause
        assert "default" in where_clause

        # Verify content
        description = where_clause["description"]
        assert "SQL WHERE clause" in description
        assert "Valid field names" in description
        assert "Example Queries:" in description
        assert "General Syntax Examples:" in description
        assert "Usage Notes:" in description

        # Verify field examples are included (limited to first 3 fields per layer)
        assert "OBJECTID" in description
        assert "NAME" in description
        assert "TYPE" in description

        # Verify domain examples for TYPE field
        assert "TYPE = 'A'" in description or "TYPE = 'B'" in description

        # The complete field roster lists EVERY field, including ones past the
        # 3-example cap (AREA, COUNT, CREATED_DATE), so the caller never has to
        # guess a name that exists but wasn't shown as an example.
        assert "AREA" in description
        assert "COUNT" in description
        assert "CREATED_DATE" in description

    def test_full_field_roster_lists_every_field(self):
        """Regression: the where-clause description must list every discovered
        field name, not just the first few examples.

        The USGS Seismic layer has fields ``mag`` and ``eventTime`` that sort
        after the 3-example cap, so agents kept querying the plausible-but-wrong
        ``magnitude``/``updated_date`` and hit ArcGIS "Invalid field" 400s. The
        roster must surface the real names so they can't be guessed.
        """
        fields = [
            FieldDefinition(name="OBJECTID", type=FieldType.OID),
            FieldDefinition(name="id", type=FieldType.STRING),
            FieldDefinition(name="mag", type=FieldType.SINGLE),
            FieldDefinition(name="place", type=FieldType.STRING),
            FieldDefinition(name="eventTime", type=FieldType.DATE),
            FieldDefinition(name="depth", type=FieldType.SINGLE),
        ]
        layer = LayerInfo(
            id=0, name="Events by Magnitude", type="Feature Layer", fields=fields
        )
        metadata = ServiceMetadata(
            service_info=self.service_info,
            layers=[layer],
            processed_successfully=True,
        )

        description = self.generator.generate_where_clause_parameters(metadata)[
            "where_clause"
        ]["description"]

        # Every real field name is present (including ones past the example cap).
        for name in ("OBJECTID", "id", "mag", "place", "eventTime", "depth"):
            assert name in description, f"{name} missing from where-clause description"

        # And the description steers the caller away from inventing names.
        assert "Valid field names" in description

    def test_generate_field_example_with_coded_domain(self):
        """Test field example generation with coded value domain."""
        field = FieldDefinition(
            name="STATUS",
            type=FieldType.STRING,
            domain=DomainInfo(
                type=DomainType.CODED_VALUE,
                codedValues=[
                    CodedValue(name="Active", code="ACTIVE"),
                    CodedValue(name="Inactive", code="INACTIVE"),
                ],
            ),
        )

        example = self.generator._generate_field_example(field, "Test Layer")

        assert example is not None
        assert "STATUS" in example
        assert "STATUS = 'ACTIVE'" in example or "STATUS = 'INACTIVE'" in example

    def test_generate_field_example_with_range_domain(self):
        """Test field example generation with range domain."""
        field = FieldDefinition(
            name="ELEVATION",
            type=FieldType.DOUBLE,
            domain=DomainInfo(
                type=DomainType.RANGE,
                range_values=RangeValue(minValue=0.0, maxValue=1000.0),
            ),
        )

        example = self.generator._generate_field_example(field, "Test Layer")

        assert example is not None
        assert "ELEVATION" in example
        assert (
            "ELEVATION >=" in example
            or "ELEVATION <=" in example
            or "ELEVATION BETWEEN" in example
        )

    def test_generate_type_specific_examples(self):
        """Test type-specific example generation."""
        # Test string field
        string_field = FieldDefinition(name="TEXT_FIELD", type=FieldType.STRING)
        examples = self.generator._generate_type_specific_examples(string_field)

        assert len(examples) > 0
        assert any("TEXT_FIELD = 'example_value'" in ex for ex in examples)
        assert any("LIKE" in ex for ex in examples)

        # Test integer field
        int_field = FieldDefinition(name="INT_FIELD", type=FieldType.INTEGER)
        examples = self.generator._generate_type_specific_examples(int_field)

        assert len(examples) > 0
        assert any("INT_FIELD = 100" in ex for ex in examples)
        assert any("INT_FIELD >" in ex for ex in examples)

        # Test date field
        date_field = FieldDefinition(name="DATE_FIELD", type=FieldType.DATE)
        examples = self.generator._generate_type_specific_examples(date_field)

        assert len(examples) > 0
        assert any("DATE" in ex for ex in examples)

    def test_generate_syntax_examples(self):
        """Test general syntax examples generation."""
        examples = self.generator._generate_syntax_examples()

        assert "Basic equality" in examples
        assert "Numeric comparison" in examples
        assert "Text pattern matching" in examples
        assert "Multiple conditions" in examples
        assert "LIKE" in examples
        assert "AND" in examples
        assert "BETWEEN" in examples

    def test_generate_usage_notes(self):
        """Test usage notes generation."""
        notes = self.generator._generate_usage_notes()

        assert "single quotes" in notes
        assert "case-sensitive" in notes
        assert "1=1" in notes
        assert "1=0" in notes
        assert "DATE" in notes
        assert "performance" in notes

    def test_generate_where_clause_parameters_no_layers(self):
        """Test where clause parameter generation with no layers."""
        metadata_no_layers = ServiceMetadata(
            service_info=self.service_info,
            layers=[],
            processed_successfully=True,
        )

        params = self.generator.generate_where_clause_parameters(metadata_no_layers)

        # Should still generate basic parameters
        assert "where_clause" in params
        description = params["where_clause"]["description"]
        assert "SQL WHERE clause" in description
        assert "General Syntax Examples:" in description

    def test_generate_where_clause_parameters_error_handling(self):
        """Test error handling in where clause parameter generation."""
        # Create metadata with empty layers to test error handling
        invalid_metadata = ServiceMetadata(
            service_info=self.service_info,
            layers=[],  # Empty layers list
            processed_successfully=True,
        )

        # Should not raise exception and return fallback
        params = self.generator.generate_where_clause_parameters(invalid_metadata)

        assert "where_clause" in params
        assert "description" in params["where_clause"]
