"""
Integration tests for service discovery and tool registration.
"""

import pytest

from fangorn.roots.geospatial.esri.models.discovery import (
    FeatureServiceResponse,
    FieldDefinition,
    FieldType,
    LayerInfo,
    LayerReference,
    ServiceInfo,
    ServiceMetadata,
)
from fangorn.roots.geospatial.esri.models.server_settings import EsriMCPServerConfig
from fangorn.roots.geospatial.esri.services import ToolRegistrationManager


class TestDiscoveryIntegration:
    """Test the complete discovery and tool registration flow."""

    def test_config_discovery_mode(self):
        """Test that config properly validates discovery mode."""
        config = EsriMCPServerConfig(
            server_name="test_server",
            services_endpoint="https://services.arcgis.com/test/rest/services",
            warden_url="http://localhost:8001",
            s3_bucket="test-bucket",
            max_output=1000,
            default_spatial_reference=4326,
        )

        assert config.server_name == "test_server"
        assert (
            config.services_endpoint == "https://services.arcgis.com/test/rest/services"
        )
        assert config.warden_url == "http://localhost:8001"
        assert config.s3_bucket == "test-bucket"
        assert config.max_output == 1000
        assert config.default_spatial_reference == 4326
        assert config.max_concurrent_requests == 10  # default
        assert config.request_timeout == 30  # default

    def test_config_missing_endpoint_raises_error(self):
        """Test that config without services_endpoint raises validation error."""
        with pytest.raises(Exception):  # Pydantic ValidationError
            EsriMCPServerConfig(
                server_name="test_server",
                warden_url="http://localhost:8001",
                s3_bucket="test-bucket",
                max_output=1000,
            )

    def test_service_urls_default_empty(self):
        """When unset, service_urls is an empty list (directory crawl mode)."""
        config = EsriMCPServerConfig(
            server_name="test_server",
            services_endpoint="https://services.arcgis.com/test/rest/services",
            warden_url="http://localhost:8001",
            s3_bucket="test-bucket",
        )
        assert config.service_urls == []

    def test_service_urls_from_comma_separated_string(self):
        """Env vars deliver service_urls as a comma-separated string."""
        config = EsriMCPServerConfig(
            server_name="test_server",
            services_endpoint="https://services.arcgis.com/test/rest/services",
            warden_url="http://localhost:8001",
            s3_bucket="test-bucket",
            service_urls=(
                "https://example.com/rest/services/A/FeatureServer, "
                "https://example.com/rest/services/B/FeatureServer"
            ),
        )
        assert config.service_urls == [
            "https://example.com/rest/services/A/FeatureServer",
            "https://example.com/rest/services/B/FeatureServer",
        ]

    def test_service_urls_from_yaml_list(self):
        """Helm values deliver service_urls as a YAML list."""
        config = EsriMCPServerConfig(
            server_name="test_server",
            services_endpoint="https://services.arcgis.com/test/rest/services",
            warden_url="http://localhost:8001",
            s3_bucket="test-bucket",
            service_urls=[
                "https://example.com/rest/services/A/FeatureServer",
                "https://example.com/rest/services/B/FeatureServer",
            ],
        )
        assert len(config.service_urls) == 2

    def test_service_urls_strips_blank_entries(self):
        """Trailing commas / extra whitespace must not produce empty URLs."""
        config = EsriMCPServerConfig(
            server_name="test_server",
            services_endpoint="https://services.arcgis.com/test/rest/services",
            warden_url="http://localhost:8001",
            s3_bucket="test-bucket",
            service_urls="https://example.com/A/FeatureServer,, ,",
        )
        assert config.service_urls == ["https://example.com/A/FeatureServer"]

    def test_service_urls_from_env_var_string(self, monkeypatch):
        """Regression: env var delivers a comma-separated string, NOT JSON.

        pydantic-settings tries to JSON-decode any complex-typed (list/dict)
        field read from an env var, which crashes on a CSV like
        "https://a/F,https://b/F" with JSONDecodeError before the validator
        can run. NoDecode on the field annotation prevents that.
        Live failure: 2026-06-11 review1 ESRI server CrashLoopBackOff.
        """
        monkeypatch.setenv("ROOTS_ESRI_SERVER_NAME", "esri-test")
        monkeypatch.setenv(
            "ROOTS_ESRI_SERVICES_ENDPOINT",
            "https://services.arcgis.com/test/rest/services",
        )
        monkeypatch.setenv("ROOTS_ESRI_WARDEN_URL", "http://localhost:8001")
        monkeypatch.setenv("ROOTS_ESRI_S3_BUCKET", "test-bucket")
        monkeypatch.setenv(
            "ROOTS_ESRI_SERVICE_URLS",
            "https://example.com/A/FeatureServer,https://example.com/B/FeatureServer",
        )

        # Construct without explicit kwargs so env-var resolution path runs —
        # this is the path that crashed in production.
        config = EsriMCPServerConfig()
        assert config.service_urls == [
            "https://example.com/A/FeatureServer",
            "https://example.com/B/FeatureServer",
        ]

    def test_service_urls_from_env_var_unset(self, monkeypatch):
        """Unset env var must yield an empty list, not crash."""
        monkeypatch.setenv("ROOTS_ESRI_SERVER_NAME", "esri-test")
        monkeypatch.setenv(
            "ROOTS_ESRI_SERVICES_ENDPOINT",
            "https://services.arcgis.com/test/rest/services",
        )
        monkeypatch.setenv("ROOTS_ESRI_WARDEN_URL", "http://localhost:8001")
        monkeypatch.setenv("ROOTS_ESRI_S3_BUCKET", "test-bucket")
        monkeypatch.delenv("ROOTS_ESRI_SERVICE_URLS", raising=False)

        config = EsriMCPServerConfig()
        assert config.service_urls == []

    def test_tool_manager_initialization(self):
        """Test tool manager initialization."""
        manager = ToolRegistrationManager(
            max_output=1000, default_spatial_reference=4326
        )

        assert manager.max_output == 1000
        assert manager.default_spatial_reference == 4326
        assert len(manager.registered_tools) == 0

    def test_tool_name_generation(self):
        """Test tool name generation from service metadata."""
        manager = ToolRegistrationManager()

        # Create mock service metadata
        service_info = ServiceInfo(
            name="Active_Hurricanes",
            url="https://services.arcgis.com/test/rest/services/Active_Hurricanes/FeatureServer",
            type="FeatureServer",
        )

        service_metadata = ServiceMetadata(
            service_info=service_info, processed_successfully=True
        )

        tool_name = manager.generate_tool_name(service_metadata)

        # No "Query" prefix since read_only_hint=True indicates retrieval-only
        assert tool_name == "ActiveHurricanes"
        assert tool_name[0].isalpha()  # Must start with letter
        assert all(
            c.isalnum() or c in ["_", "-"] for c in tool_name
        )  # Valid characters

    def test_tool_metadata_generation(self):
        """Test complete tool metadata generation."""
        manager = ToolRegistrationManager()

        # Create comprehensive mock service metadata
        service_info = ServiceInfo(
            name="Test_Service",
            url="https://services.arcgis.com/test/rest/services/Test_Service/FeatureServer",
            type="FeatureServer",
        )

        # Create mock layers
        layers = [
            LayerInfo(
                id=0,
                name="Points",
                type="Feature Layer",
                geometry_type="esriGeometryPoint",
                fields=[
                    FieldDefinition(
                        name="OBJECTID", type=FieldType.OID, alias="Object ID"
                    ),
                    FieldDefinition(
                        name="NAME",
                        type=FieldType.STRING,
                        alias="Name",
                        length=255,
                    ),
                ],
            )
        ]

        # Create mock service response
        service_response = FeatureServiceResponse(
            currentVersion=10.9,
            serviceDescription="Test service description",
            layers=[LayerReference(id=0, name="Points")],
            tables=[],
            spatialReference={"wkid": 4326, "latestWkid": 4326},
        )

        service_metadata = ServiceMetadata(
            service_info=service_info,
            service_response=service_response,
            layers=layers,
            spatial_reference=4326,
            processed_successfully=True,
        )

        # Generate tool metadata
        tool_metadata = manager.generate_tool_metadata(service_metadata)

        # Verify tool metadata structure
        assert "name" in tool_metadata
        assert "description" in tool_metadata
        assert "parameters" in tool_metadata

        # No "Query" prefix since read_only_hint=True indicates retrieval-only
        assert tool_metadata["name"] == "TestService"
        assert isinstance(tool_metadata["description"], str)
        assert len(tool_metadata["description"]) > 0

        # Verify parameters
        params = tool_metadata["parameters"]
        assert "layer" in params
        assert "location" in params
        assert "where_clause" in params

        assert params["layer"]["type"] == "integer"
        # layer/location/where_clause all have sensible defaults, so none is
        # required — forcing them produced pydantic `field required` errors on
        # a valid "just fetch this source" call (#586).
        assert params["layer"]["required"] is False
        assert params["layer"]["default"] == 0
        assert params["location"]["type"] == "string"
        assert params["location"]["required"] is False
        assert params["where_clause"]["required"] is False
        assert params["where_clause"]["default"] == "1=1"

    def test_tool_registration_list_creation(self):
        """Test creating tool registration list from multiple services."""
        manager = ToolRegistrationManager()

        # Create multiple mock service metadata
        service_metadata_list = []

        for i in range(3):
            service_info = ServiceInfo(
                name=f"Service_{i}",
                url=f"https://services.arcgis.com/test/Service_{i}/FeatureServer",
                type="FeatureServer",
            )

            service_metadata = ServiceMetadata(
                service_info=service_info,
                service_response=FeatureServiceResponse(
                    currentVersion=10.9, layers=[], tables=[]
                ),
                layers=[],
                processed_successfully=True,
            )

            service_metadata_list.append(service_metadata)

        # Generate tool registrations
        tool_registrations = manager.create_tool_registration_list(
            service_metadata_list
        )

        assert len(tool_registrations) == 3
        assert all("name" in tool for tool in tool_registrations)
        assert all("description" in tool for tool in tool_registrations)
        assert all("parameters" in tool for tool in tool_registrations)

    def test_tool_registration_skips_failed_services(self):
        """Test that tool registration skips services that failed processing."""
        manager = ToolRegistrationManager()

        # Create mix of successful and failed services
        service_metadata_list = []

        # Successful service
        service_info_1 = ServiceInfo(
            name="Success_Service",
            url="https://services.arcgis.com/test/Success/FeatureServer",
            type="FeatureServer",
        )
        service_metadata_1 = ServiceMetadata(
            service_info=service_info_1, processed_successfully=True
        )
        service_metadata_list.append(service_metadata_1)

        # Failed service
        service_info_2 = ServiceInfo(
            name="Failed_Service",
            url="https://services.arcgis.com/test/Failed/FeatureServer",
            type="FeatureServer",
        )
        service_metadata_2 = ServiceMetadata(
            service_info=service_info_2,
            error="Network error",
            processed_successfully=False,
        )
        service_metadata_list.append(service_metadata_2)

        # Generate tool registrations
        tool_registrations = manager.create_tool_registration_list(
            service_metadata_list
        )

        # Should only register successful service (no Query prefix)
        assert len(tool_registrations) == 1
        assert tool_registrations[0]["name"] == "SuccessService"

    def test_get_service_metadata_for_tool(self):
        """Test retrieving service metadata for a registered tool."""
        manager = ToolRegistrationManager()

        service_info = ServiceInfo(
            name="Test_Service",
            url="https://services.arcgis.com/test/Test_Service/FeatureServer",
            type="FeatureServer",
        )

        service_metadata = ServiceMetadata(
            service_info=service_info, processed_successfully=True
        )

        # Generate and register tool
        tool_metadata = manager.generate_tool_metadata(service_metadata)
        tool_name = tool_metadata["name"]

        # Retrieve service metadata
        retrieved_metadata = manager.get_service_metadata(tool_name)

        assert retrieved_metadata is not None
        assert retrieved_metadata.service_info.name == "Test_Service"
        assert str(retrieved_metadata.service_info.url) == str(service_info.url)

    def test_get_service_url_for_tool(self):
        """Test retrieving service URL for a registered tool."""
        manager = ToolRegistrationManager()

        service_info = ServiceInfo(
            name="Test_Service",
            url="https://services.arcgis.com/test/Test_Service/FeatureServer",
            type="FeatureServer",
        )

        service_metadata = ServiceMetadata(
            service_info=service_info, processed_successfully=True
        )

        tool_metadata = manager.generate_tool_metadata(service_metadata)
        tool_name = tool_metadata["name"]

        # Get service URL
        service_url = manager.get_service_url(tool_name)

        assert service_url == str(service_info.url)

    def test_get_spatial_reference_for_tool(self):
        """Test retrieving spatial reference for a registered tool."""
        manager = ToolRegistrationManager(default_spatial_reference=4326)

        service_info = ServiceInfo(
            name="Test_Service",
            url="https://services.arcgis.com/test/Test_Service/FeatureServer",
            type="FeatureServer",
        )

        service_metadata = ServiceMetadata(
            service_info=service_info,
            spatial_reference=3857,  # Web Mercator
            processed_successfully=True,
        )

        tool_metadata = manager.generate_tool_metadata(service_metadata)
        tool_name = tool_metadata["name"]

        # Get spatial reference
        srid = manager.get_spatial_reference(tool_name)

        assert srid == 3857

    def test_get_spatial_reference_uses_default(self):
        """Test that default spatial reference is used when service doesn't specify one."""
        manager = ToolRegistrationManager(default_spatial_reference=4326)

        service_info = ServiceInfo(
            name="Test_Service",
            url="https://services.arcgis.com/test/Test_Service/FeatureServer",
            type="FeatureServer",
        )

        service_metadata = ServiceMetadata(
            service_info=service_info,
            spatial_reference=None,  # No SRID specified
            processed_successfully=True,
        )

        tool_metadata = manager.generate_tool_metadata(service_metadata)
        tool_name = tool_metadata["name"]

        # Get spatial reference - should use default
        srid = manager.get_spatial_reference(tool_name)

        assert srid == 4326

    def test_registration_summary(self):
        """Test getting registration summary."""
        manager = ToolRegistrationManager()

        # Register multiple tools
        for i in range(3):
            service_info = ServiceInfo(
                name=f"Service_{i}",
                url=f"https://services.arcgis.com/test/Service_{i}/FeatureServer",
                type="FeatureServer",
            )

            service_metadata = ServiceMetadata(
                service_info=service_info,
                layers=[],
                processed_successfully=True,
            )

            manager.generate_tool_metadata(service_metadata)

        # Get summary
        summary = manager.get_registration_summary()

        assert summary["total_tools"] == 3
        assert len(summary["tool_names"]) == 3
        assert len(summary["services"]) == 3
        assert all("tool_name" in s for s in summary["services"])
        assert all("service_name" in s for s in summary["services"])
        assert all("service_url" in s for s in summary["services"])

    def test_tool_title_is_clean_service_name(self):
        """Test that tool title is the clean service name without Query prefix.

        Requirements: 1.4, 4.3
        """
        manager = ToolRegistrationManager()

        service_info = ServiceInfo(
            name="Active_Hurricanes",
            url="https://services.arcgis.com/test/Active_Hurricanes/FeatureServer",
            type="FeatureServer",
        )

        service_metadata = ServiceMetadata(
            service_info=service_info, processed_successfully=True
        )

        tool_metadata = manager.generate_tool_metadata(service_metadata)

        # Title should be the clean service name (no "Query" prefix)
        assert "title" in tool_metadata
        assert tool_metadata["title"] == "Active_Hurricanes"
        # Name should NOT have "Query" prefix (read_only_hint indicates retrieval)
        assert tool_metadata["name"] == "ActiveHurricanes"
        # Title should NOT have "Query" prefix
        assert not tool_metadata["title"].startswith("Query")

    def test_tool_annotations_are_read_only(self):
        """Test that tool annotations have read_only_hint=True, destructive_hint=False.

        Requirements: 3.6, 4.3
        """
        from fangorn.heartwood.models import ToolAnnotations

        manager = ToolRegistrationManager()

        service_info = ServiceInfo(
            name="Test_Service",
            url="https://services.arcgis.com/test/Test_Service/FeatureServer",
            type="FeatureServer",
        )

        service_metadata = ServiceMetadata(
            service_info=service_info, processed_successfully=True
        )

        tool_metadata = manager.generate_tool_metadata(service_metadata)

        # Verify annotations are present
        assert "annotations" in tool_metadata
        annotations = tool_metadata["annotations"]
        assert isinstance(annotations, ToolAnnotations)

        # Query tools should be read-only (they don't modify data)
        assert annotations.read_only_hint is True
        assert annotations.destructive_hint is False
        # Query tools are idempotent (same query returns same results)
        assert annotations.idempotent_hint is True
        # Query tools interact with external services
        assert annotations.open_world_hint is True

    def test_tool_annotations_serialization(self):
        """Test that tool annotations serialize correctly with MCP camelCase aliases.

        Requirements: 3.6
        """
        manager = ToolRegistrationManager()

        service_info = ServiceInfo(
            name="Test_Service",
            url="https://services.arcgis.com/test/Test_Service/FeatureServer",
            type="FeatureServer",
        )

        service_metadata = ServiceMetadata(
            service_info=service_info, processed_successfully=True
        )

        tool_metadata = manager.generate_tool_metadata(service_metadata)
        annotations = tool_metadata["annotations"]

        # Serialize with aliases for MCP compatibility
        serialized = annotations.model_dump(by_alias=True)

        assert "readOnlyHint" in serialized
        assert "destructiveHint" in serialized
        assert "idempotentHint" in serialized
        assert "openWorldHint" in serialized

        assert serialized["readOnlyHint"] is True
        assert serialized["destructiveHint"] is False


class TestDynamicToolWhereClauseNullable:
    """The registered query tool must accept a null where_clause.

    Regression for the plan-authoring flow (#367): interactive data.query()
    omits where_clause when the caller passes no filter, so the Field default
    ("1=1") applies. But ExecutePlan replays captured node params with
    where_clause=None sent *explicitly*, and an explicit null only validates if
    the parameter is typed nullable. A bare `str` field rejects it with
    "Input should be a valid string", failing the plan run mid-flight.
    """

    @pytest.fixture(autouse=True)
    def _esri_env(self, monkeypatch):
        """Importing fangorn.roots.geospatial.esri.app builds the app at module load, which needs
        the server config env vars present."""
        monkeypatch.setenv("ROOTS_ESRI_SERVER_NAME", "esri-test")
        monkeypatch.setenv(
            "ROOTS_ESRI_SERVICES_ENDPOINT",
            "https://services.arcgis.com/test/rest/services",
        )
        monkeypatch.setenv("ROOTS_ESRI_WARDEN_URL", "http://localhost:8001")
        monkeypatch.setenv("ROOTS_ESRI_S3_BUCKET", "test-bucket")

    def _register(self, layers: list[LayerInfo] | None = None):
        from unittest.mock import MagicMock

        from fangorn.roots.geospatial.esri.app import register_dynamic_tool

        manager = ToolRegistrationManager()
        service_info = ServiceInfo(
            name="Test_Service",
            url="https://services.arcgis.com/test/Test_Service/FeatureServer",
            type="FeatureServer",
        )
        service_metadata = ServiceMetadata(
            service_info=service_info,
            layers=layers or [],
            processed_successfully=True,
        )
        tool_metadata = manager.generate_tool_metadata(service_metadata)

        app = MagicMock()
        registered: dict = {}

        def _tool_decorator(**_kwargs):
            def _wrap(fn):
                registered["fn"] = fn
                return fn

            return _wrap

        app.tool.side_effect = _tool_decorator

        register_dynamic_tool(
            app=app,
            tool_metadata=tool_metadata,
            tool_manager=MagicMock(),
            service=MagicMock(),
            storage=MagicMock(),
        )
        return registered["fn"]

    def test_where_clause_field_is_nullable_in_schema(self):
        """The registered tool's where_clause accepts string OR null."""
        from mcp.server.fastmcp import FastMCP

        fn = self._register()

        # Re-register the raw function on a real FastMCP to read its JSON schema
        # (the production app is a FangornMCP wrapping the same FastMCP tooling).
        mcp = FastMCP("schema-probe")
        mcp.add_tool(fn, name="probe")
        schema = mcp._tool_manager.get_tool("probe").parameters
        where = schema["properties"]["where_clause"]

        # anyOf[string, null] — an explicit None now validates. The default
        # still keeps the "match all" behavior when the arg is omitted.
        types = {branch.get("type") for branch in where.get("anyOf", [])}
        assert "null" in types, f"where_clause must accept null, got {where}"
        assert where.get("default") == "1=1"

    def test_a_bare_fetch_lands_on_the_services_first_layer(self):
        """Layer ids are the service's own and a Group Layer cannot be queried,
        so the default is the first queryable layer, and the schema does not
        require one."""
        from mcp.server.fastmcp import FastMCP

        fn = self._register(
            layers=[
                LayerInfo(id=0, name="Zones", type="Group Layer"),
                LayerInfo(id=1, name="Public Forecast Zones", type="Feature Layer"),
                LayerInfo(id=6, name="Events", type="Feature Layer"),
            ]
        )

        mcp = FastMCP("schema-probe")
        mcp.add_tool(fn, name="probe")
        schema = mcp._tool_manager.get_tool("probe").parameters

        assert "layer" not in schema.get("required", [])
        assert schema["properties"]["layer"]["default"] == 1
        assert "location" not in schema.get("required", [])

    @pytest.mark.parametrize(
        "layers",
        [
            [],
            [LayerInfo(id=3, name="Zones", type="Group Layer")],
        ],
        ids=["no-layers", "only-group-layers"],
    )
    def test_a_service_with_no_queryable_layer_defaults_to_layer_zero(self, layers):
        from mcp.server.fastmcp import FastMCP

        fn = self._register(layers=layers)

        mcp = FastMCP("schema-probe")
        mcp.add_tool(fn, name="probe")
        schema = mcp._tool_manager.get_tool("probe").parameters

        assert schema["properties"]["layer"]["default"] == 0
