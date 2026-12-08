"""
Tests for the Esri MCP Server with dynamic tool registration.

Note: The server now uses dynamic tool registration based on service discovery.
Static tool functions no longer exist. See test_discovery_integration.py for
comprehensive tests of the discovery and registration flow.
"""


class TestServerConfiguration:
    """Basic server configuration tests."""

    def test_config_can_be_loaded(self):
        """Test that server configuration can be loaded."""
        from fangorn.roots.geospatial.esri.models.server_settings import (
            EsriMCPServerConfig,
        )

        config = EsriMCPServerConfig(
            server_name="test_server",
            services_endpoint="https://test.com/rest/services",
            warden_url="http://localhost:8001",
            s3_bucket="test-bucket",
            max_output=1000,
            default_spatial_reference=4326,
        )

        assert config.server_name == "test_server"
        assert config.services_endpoint == "https://test.com/rest/services"
        assert config.warden_url == "http://localhost:8001"
        assert config.max_output == 1000
        assert config.default_spatial_reference == 4326

    def test_server_module_components_exist(self):
        """Test that server module has expected components (without importing)."""
        # Note: Can't import esri.server directly in tests because it loads config at module level
        # The actual server functionality is tested through integration tests
        from fangorn.roots.geospatial.esri.clients import ArcGISHTTPClient
        from fangorn.roots.geospatial.esri.services import (
            EsriQueryService,
            ToolRegistrationManager,
        )

        # Verify supporting components can be instantiated
        manager = ToolRegistrationManager()
        arcgis_client = ArcGISHTTPClient()
        service = EsriQueryService(arcgis_client=arcgis_client)

        assert manager is not None
        assert service is not None
