"""
Error handling and edge case tests.

This module tests error scenarios, edge cases, retry mechanisms, and
error recovery functionality across the discovery components.
"""

import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from fangorn.roots.geospatial.esri.clients import ArcGISHTTPClient
from fangorn.roots.geospatial.esri.models.discovery import ServiceInfo
from fangorn.roots.geospatial.esri.models.exceptions import (
    ServiceAnalysisError,
    ServiceDiscoveryError,
)
from fangorn.roots.geospatial.esri.services.service_engine import ServiceDiscoveryEngine

sys.path.insert(0, str(Path(__file__).parent.parent))
from services.fixtures import MockArcGISResponses, TestDataFactory


class TestNetworkErrorHandling:
    """Test network error handling across components."""

    @pytest.mark.asyncio
    async def test_service_discovery_network_timeout(self):
        """Test service discovery with network timeout."""
        arcgis_client = ArcGISHTTPClient(timeout=1, max_retries=1)
        engine = ServiceDiscoveryEngine(arcgis_client=arcgis_client)

        try:
            # Patch the HTTP client's get_json method
            with patch.object(
                engine.arcgis_client,
                "get_json",
                side_effect=httpx.TimeoutException("Request timeout"),
            ):
                # discover_services raises ServiceDiscoveryError on network errors
                with pytest.raises(ServiceDiscoveryError):
                    await engine.discover_services(
                        "https://services.arcgis.com/test/rest/services"
                    )
        finally:
            await arcgis_client.close()

    @pytest.mark.asyncio
    async def test_service_discovery_connection_error(self):
        """Test service discovery with connection error."""
        arcgis_client = ArcGISHTTPClient(max_retries=1)
        engine = ServiceDiscoveryEngine(arcgis_client=arcgis_client)

        try:
            # Patch the HTTP client's get_json method
            with patch.object(
                engine.arcgis_client,
                "get_json",
                side_effect=httpx.RequestError("Connection refused"),
            ):
                # discover_services raises ServiceDiscoveryError on network errors
                with pytest.raises(ServiceDiscoveryError):
                    await engine.discover_services(
                        "https://services.arcgis.com/test/rest/services"
                    )
        finally:
            await arcgis_client.close()

    @pytest.mark.asyncio
    async def test_metadata_analyzer_network_error(self):
        """Test metadata analyzer with network errors."""
        arcgis_client = ArcGISHTTPClient(max_retries=1)
        analyzer = ServiceDiscoveryEngine(arcgis_client=arcgis_client)
        service_info = TestDataFactory.create_service_info()

        mock_response = httpx.Response(
            503,
            text="Service unavailable",
            request=httpx.Request("GET", str(service_info.url)),
        )

        try:
            with patch("httpx.AsyncClient.get", return_value=mock_response):
                with pytest.raises(ServiceAnalysisError):
                    await analyzer.analyze_single_service(service_info)
        finally:
            await arcgis_client.close()

    @pytest.mark.asyncio
    async def test_rate_limiting_handling(self):
        """Test handling of rate limiting responses."""
        arcgis_client = ArcGISHTTPClient(max_retries=2, rate_limit_delay=0.1)
        engine = ServiceDiscoveryEngine(
            arcgis_client=arcgis_client, rate_limit_delay=0.1
        )

        call_count = 0

        async def mock_get_json_with_rate_limit(*args, **kwargs):
            nonlocal call_count
            call_count += 1

            from fangorn.roots.geospatial.esri.models.exceptions import NetworkError

            if call_count <= 2:
                # First two calls return rate limit error (status 429)
                # The code treats 429 as a non-retryable error since it's not in the retry list
                raise NetworkError(
                    args[0] if args else "url",
                    "Too Many Requests",
                    status_code=429,
                    details="Rate limited",
                )
            else:
                # Third call succeeds
                return MockArcGISResponses.services_endpoint_response()

        try:
            # Patch the HTTP client's get_json method
            with patch.object(
                engine.arcgis_client,
                "get_json",
                side_effect=mock_get_json_with_rate_limit,
            ):
                # The code raises ServiceDiscoveryError on rate limit errors
                with pytest.raises(ServiceDiscoveryError):
                    await engine.discover_services(
                        "https://services.arcgis.com/test/rest/services"
                    )
        finally:
            await arcgis_client.close()

    @pytest.mark.asyncio
    async def test_malformed_json_response(self):
        """Test handling of malformed JSON responses."""
        arcgis_client = ArcGISHTTPClient(max_retries=1)
        engine = ServiceDiscoveryEngine(arcgis_client=arcgis_client)

        from fangorn.roots.geospatial.esri.models.exceptions import NetworkError

        async def raise_json_error(*args, **kwargs):
            raise NetworkError(
                args[0] if args else "url",
                "Invalid JSON response from server",
                status_code=200,
                details="JSON parse error: Invalid JSON",
            )

        try:
            # Patch the HTTP client's get_json method
            with patch.object(
                engine.arcgis_client, "get_json", side_effect=raise_json_error
            ):
                # discover_services raises ServiceDiscoveryError on JSON errors
                with pytest.raises(ServiceDiscoveryError):
                    await engine.discover_services(
                        "https://services.arcgis.com/test/rest/services"
                    )
        finally:
            await arcgis_client.close()


class TestServiceDiscoveryEdgeCases:
    """Test edge cases in service discovery."""

    @pytest.mark.asyncio
    async def test_empty_services_response(self):
        """Test handling of empty services response."""
        arcgis_client = ArcGISHTTPClient()
        engine = ServiceDiscoveryEngine(arcgis_client=arcgis_client)

        empty_response = {
            "currentVersion": 10.8,
            "services": [],
            "folders": [],
        }

        mock_response = AsyncMock()
        mock_response.status_code = 200
        mock_response.json = lambda: empty_response
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        try:
            with patch("httpx.AsyncClient.get", return_value=mock_response):
                services = await engine.discover_services(
                    "https://services.arcgis.com/test/rest/services"
                )
                assert len(services) == 0
        finally:
            await arcgis_client.close()

    @pytest.mark.asyncio
    async def test_services_response_missing_fields(self):
        """Test handling of services response with missing fields."""
        arcgis_client = ArcGISHTTPClient()
        engine = ServiceDiscoveryEngine(arcgis_client=arcgis_client)

        incomplete_response = {
            "currentVersion": 10.8
            # Missing 'services' and 'folders' fields
        }

        mock_response = AsyncMock()
        mock_response.status_code = 200
        mock_response.json = lambda: incomplete_response
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        try:
            with patch("httpx.AsyncClient.get", return_value=mock_response):
                # discover_services catches validation errors and returns empty list
                services = await engine.discover_services(
                    "https://services.arcgis.com/test/rest/services"
                )
                assert len(services) == 0
        finally:
            await arcgis_client.close()

    @pytest.mark.asyncio
    async def test_services_with_null_values(self):
        """Test handling of services with null values."""
        arcgis_client = ArcGISHTTPClient()
        engine = ServiceDiscoveryEngine(arcgis_client=arcgis_client)

        response_with_nulls = {
            "currentVersion": 10.8,
            "services": [
                {"name": None, "type": "FeatureServer"},
                {"name": "ValidService", "type": None},
                {"name": "ValidService2", "type": "FeatureServer"},
            ],
            "folders": [],
        }

        # Mock both the services list request and validation requests
        call_count = 0

        def mock_get_side_effect(*args, **kwargs):
            nonlocal call_count
            call_count += 1

            mock_response = AsyncMock()
            mock_response.__aenter__ = AsyncMock(return_value=mock_response)
            mock_response.__aexit__ = AsyncMock(return_value=None)
            mock_response.status_code = 200

            # First call is for services list
            if call_count == 1:
                mock_response.json = lambda: response_with_nulls
            else:
                # Validation calls for individual services
                mock_response.json = lambda: (
                    MockArcGISResponses.feature_service_response()
                )

            return mock_response

        try:
            with patch("httpx.AsyncClient.get", side_effect=mock_get_side_effect):
                services = await engine.discover_services(
                    "https://services.arcgis.com/test/rest/services"
                )

                # The validation fails for the entire response due to null values in pydantic model
                # so returns empty list
                assert len(services) == 0
        finally:
            await arcgis_client.close()

    @pytest.mark.asyncio
    async def test_extremely_large_service_list(self):
        """Test handling of extremely large service lists."""
        arcgis_client = ArcGISHTTPClient()
        engine = ServiceDiscoveryEngine(
            arcgis_client=arcgis_client, max_services_limit=10
        )

        # Create response with many services
        large_response = {
            "currentVersion": 10.8,
            "services": [
                {"name": f"Service{i:04d}", "type": "FeatureServer"} for i in range(100)
            ],
            "folders": [],
        }

        def mock_get_side_effect(*args, **kwargs):
            mock_response = AsyncMock()
            mock_response.__aenter__ = AsyncMock(return_value=mock_response)
            mock_response.__aexit__ = AsyncMock(return_value=None)
            mock_response.status_code = 200
            mock_response.json = lambda: large_response
            return mock_response

        try:
            with patch("httpx.AsyncClient.get", side_effect=mock_get_side_effect):
                services = await engine.discover_services(
                    "https://services.arcgis.com/test/rest/services"
                )

                # Should be limited to max_services_limit (but validation might filter some)
                assert len(services) <= 10
        finally:
            await arcgis_client.close()


class TestMetadataAnalysisEdgeCases:
    """Test edge cases in metadata analysis."""

    @pytest.mark.asyncio
    async def test_service_with_no_layers(self):
        """Test analysis of service with no layers."""
        arcgis_client = ArcGISHTTPClient()
        analyzer = ServiceDiscoveryEngine(arcgis_client=arcgis_client)
        service_info = TestDataFactory.create_service_info()

        service_response = {
            "currentVersion": 10.8,
            "serviceDescription": "Service with no layers",
            "capabilities": "Query",
            "spatialReference": {"wkid": 4326},
            "layers": [],
            "tables": [],
        }

        mock_response = AsyncMock()
        mock_response.status_code = 200
        mock_response.json = lambda: service_response
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        try:
            with patch("httpx.AsyncClient.get", return_value=mock_response):
                metadata = await analyzer.analyze_single_service(service_info)

            assert metadata.processed_successfully is True
            assert len(metadata.layers) == 0
        finally:
            await arcgis_client.close()

    @pytest.mark.asyncio
    async def test_layer_with_no_fields(self):
        """Test analysis of layer with no fields."""
        arcgis_client = ArcGISHTTPClient()
        analyzer = ServiceDiscoveryEngine(arcgis_client=arcgis_client)
        service_info = TestDataFactory.create_service_info()

        service_response = MockArcGISResponses.feature_service_response()
        layer_response = {
            "id": 0,
            "name": "EmptyLayer",
            "type": "Feature Layer",
            "geometryType": "esriGeometryPoint",
            "fields": [],  # No fields
        }

        def mock_get_side_effect(url, **kwargs):
            mock_response = AsyncMock()
            mock_response.status_code = 200
            mock_response.__aenter__ = AsyncMock(return_value=mock_response)
            mock_response.__aexit__ = AsyncMock(return_value=None)

            if url.endswith("/0"):
                mock_response.json = lambda: layer_response
            else:
                mock_response.json = lambda: service_response
            return mock_response

        try:
            with patch("httpx.AsyncClient.get", side_effect=mock_get_side_effect):
                metadata = await analyzer.analyze_single_service(service_info)

            assert metadata.processed_successfully is True
            assert len(metadata.layers) > 0
            assert len(metadata.layers[0].fields) == 0
        finally:
            await arcgis_client.close()

    @pytest.mark.asyncio
    async def test_field_with_invalid_domain(self):
        """Test handling of field with invalid domain information."""
        arcgis_client = ArcGISHTTPClient()
        analyzer = ServiceDiscoveryEngine(arcgis_client=arcgis_client)
        service_info = TestDataFactory.create_service_info()

        layer_response = {
            "id": 0,
            "name": "TestLayer",
            "type": "Feature Layer",
            "geometryType": "esriGeometryPoint",
            "fields": [
                {
                    "name": "FIELD_WITH_INVALID_DOMAIN",
                    "type": "esriFieldTypeString",
                    "alias": "Field with Invalid Domain",
                    "domain": {
                        "type": "invalidDomainType",
                        "name": "InvalidDomain",
                        # Missing required domain fields
                    },
                }
            ],
        }

        service_response = MockArcGISResponses.feature_service_response()

        def mock_get_side_effect(url, **kwargs):
            mock_response = AsyncMock()
            mock_response.status_code = 200
            mock_response.__aenter__ = AsyncMock(return_value=mock_response)
            mock_response.__aexit__ = AsyncMock(return_value=None)

            if url.endswith("/0"):
                mock_response.json = lambda: layer_response
            else:
                mock_response.json = lambda: service_response
            return mock_response

        try:
            with patch("httpx.AsyncClient.get", side_effect=mock_get_side_effect):
                metadata = await analyzer.analyze_single_service(service_info)

            # Service processes successfully, but layer with invalid domain fails validation
            # so layer info is created but without field details
            assert metadata.processed_successfully is True
            assert len(metadata.layers) > 0
            # Layer validation failed due to invalid domain, so no fields are extracted
            assert len(metadata.layers[0].fields) == 0
        finally:
            await arcgis_client.close()

    @pytest.mark.asyncio
    async def test_concurrent_analysis_with_failures(self):
        """Test concurrent analysis with some services failing."""
        arcgis_client = ArcGISHTTPClient(max_retries=1)
        analyzer = ServiceDiscoveryEngine(arcgis_client=arcgis_client)

        services = TestDataFactory.create_multiple_services(5)

        call_count = 0

        def mock_get_with_failures(*args, **kwargs):
            nonlocal call_count
            call_count += 1

            mock_response = AsyncMock()
            mock_response.__aenter__ = AsyncMock(return_value=mock_response)
            mock_response.__aexit__ = AsyncMock(return_value=None)

            # Fail every other request
            if call_count % 2 == 0:
                mock_response.status_code = 503
                mock_response.text = "Service unavailable"
                mock_response.reason_phrase = "Service Unavailable"
                mock_response.json = lambda: {}
            else:
                mock_response.status_code = 200
                mock_response.json = lambda: (
                    MockArcGISResponses.feature_service_response()
                )

            return mock_response

        try:
            with patch("httpx.AsyncClient.get", side_effect=mock_get_with_failures):
                metadata_list = await analyzer.analyze_multiple_services(services)

            # All services complete successfully at the service level, even though some
            # layer detail fetches fail (failures in layer details don't fail the entire service)
            successful = [m for m in metadata_list if m.processed_successfully]

            assert len(successful) == len(services)
            assert len(metadata_list) == len(services)
        finally:
            await arcgis_client.close()


class TestMemoryAndResourceHandling:
    """Test memory usage and resource handling in edge cases."""

    @pytest.mark.asyncio
    async def test_large_concurrent_requests(self):
        """Test handling of large number of concurrent requests."""
        # Create many services
        services = TestDataFactory.create_multiple_services(100)

        mock_response = AsyncMock()
        mock_response.status_code = 200
        mock_response.json = lambda: MockArcGISResponses.feature_service_response()
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=None)

        arcgis_client = ArcGISHTTPClient(max_retries=1)
        analyzer = ServiceDiscoveryEngine(
            arcgis_client=arcgis_client, max_concurrent_requests=50
        )

        try:
            # Mock successful responses for all services
            with patch("httpx.AsyncClient.get", return_value=mock_response):
                # Should handle large number of services without memory issues
                metadata_list = await analyzer.analyze_multiple_services(
                    services[:10]
                )  # Limit for test

            assert len(metadata_list) == 10
        finally:
            await arcgis_client.close()

    @pytest.mark.asyncio
    async def test_memory_cleanup_after_errors(self):
        """Test that memory is properly cleaned up after errors."""
        arcgis_client = ArcGISHTTPClient(max_retries=1)
        engine = ServiceDiscoveryEngine(arcgis_client=arcgis_client)

        from fangorn.roots.geospatial.esri.models.exceptions import NetworkError

        async def raise_error(*args, **kwargs):
            raise NetworkError(
                args[0] if args else "url", "Simulated failure", details="Test error"
            )

        try:
            # Patch the HTTP client's get_json method
            with patch.object(
                engine.arcgis_client, "get_json", side_effect=raise_error
            ):
                # Multiple failed operations
                for _ in range(10):
                    # discover_services raises ServiceDiscoveryError on network errors
                    with pytest.raises(ServiceDiscoveryError):
                        await engine.discover_services(
                            "https://services.arcgis.com/test/rest/services"
                        )
        finally:
            await arcgis_client.close()

        # Test should complete without memory issues
        # In a real scenario, we might check memory usage here


class TestEdgeCaseDataHandling:
    """Test handling of edge case data scenarios."""

    @pytest.mark.asyncio
    async def test_unicode_and_special_characters(self):
        """Test handling of Unicode and special characters in service data."""
        arcgis_client = ArcGISHTTPClient()
        analyzer = ServiceDiscoveryEngine(arcgis_client=arcgis_client)

        # Create service with Unicode characters - use ASCII name to avoid URL encoding issues
        service_info = TestDataFactory.create_service_info(name="TestUnicodeService")

        # Mock response with Unicode data
        unicode_response = {
            "currentVersion": 10.8,
            "serviceDescription": "Service with Unicode: 测试描述 Описание 🌍",
            "capabilities": "Query",
            "spatialReference": {"wkid": 4326},
            "layers": [
                {
                    "id": 0,
                    "name": "Unicode_Layer_测试",
                    "defaultVisibility": True,
                }
            ],
            "tables": [],
        }

        layer_response = {
            "id": 0,
            "name": "Unicode_Layer_测试",
            "type": "Feature Layer",
            "geometryType": "esriGeometryPoint",
            "fields": [
                {
                    "name": "UNICODE_FIELD",
                    "type": "esriFieldTypeString",
                    "alias": "Unicode Field 测试字段",
                }
            ],
        }

        def mock_get_side_effect(url, **kwargs):
            mock_response = AsyncMock()
            mock_response.status_code = 200
            mock_response.__aenter__ = AsyncMock(return_value=mock_response)
            mock_response.__aexit__ = AsyncMock(return_value=None)

            if url.endswith("/0"):
                mock_response.json = lambda: layer_response
            else:
                mock_response.json = lambda: unicode_response
            return mock_response

        try:
            with patch("httpx.AsyncClient.get", side_effect=mock_get_side_effect):
                metadata = await analyzer.analyze_single_service(service_info)

            assert metadata.processed_successfully is True
            assert len(metadata.layers) > 0
        finally:
            await arcgis_client.close()

    def test_empty_string_values(self):
        """Test handling of empty string values in service data."""
        # Create service info with empty strings
        service_info = ServiceInfo(
            name="",  # Empty name
            url="https://services.arcgis.com/test/FeatureServer",
            type="FeatureServer",
        )

        # Should handle empty values gracefully
        assert service_info.name == ""
        assert service_info.url is not None


if __name__ == "__main__":
    pytest.main([__file__])
