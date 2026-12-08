"""
Unit tests for utility functions.

Tests the various utility functions used across the ArcGIS Configuration Generator
including filename sanitization, URL validation, and directory management.
"""

import pytest

from fangorn.roots.geospatial.esri.utils.url import (
    build_service_url,
    extract_service_name_from_url,
)


class TestBuildServiceURL:
    """Test cases for build_service_url function."""

    def test_build_service_url_basic(self):
        """Test building basic service URL."""
        base_url = "https://services.arcgis.com/rest/services"
        service_name = "TestService"

        result = build_service_url(base_url, service_name)
        expected = "https://services.arcgis.com/rest/services/TestService/FeatureServer"

        assert result == expected

    def test_build_service_url_with_trailing_slash(self):
        """Test building service URL with trailing slash in base URL."""
        base_url = "https://services.arcgis.com/rest/services/"
        service_name = "TestService"

        result = build_service_url(base_url, service_name)
        expected = "https://services.arcgis.com/rest/services/TestService/FeatureServer"

        assert result == expected

    def test_build_service_url_without_rest_services(self):
        """Test building service URL when base URL doesn't end with /rest/services."""
        base_url = "https://services.arcgis.com"
        service_name = "TestService"

        result = build_service_url(base_url, service_name)
        expected = "https://services.arcgis.com/rest/services/TestService/FeatureServer"

        assert result == expected

    def test_build_service_url_with_custom_service_type(self):
        """Test building service URL with custom service type."""
        base_url = "https://services.arcgis.com/rest/services"
        service_name = "TestService"
        service_type = "MapServer"

        result = build_service_url(base_url, service_name, service_type)
        expected = "https://services.arcgis.com/rest/services/TestService/MapServer"

        assert result == expected

    def test_build_service_url_with_folder_in_base(self):
        """Test building service URL when base URL contains folder path."""
        base_url = "https://services.arcgis.com/folder/rest/services"
        service_name = "TestService"

        result = build_service_url(base_url, service_name)
        expected = (
            "https://services.arcgis.com/folder/rest/services/TestService/FeatureServer"
        )

        assert result == expected

    def test_build_service_url_with_rest_services_in_middle(self):
        """Test building service URL when /rest/services appears in middle of URL."""
        base_url = "https://services.arcgis.com/rest/services/folder/subfolder"
        service_name = "TestService"

        result = build_service_url(base_url, service_name)
        expected = "https://services.arcgis.com/rest/services/TestService/FeatureServer"

        assert result == expected


class TestExtractServiceNameFromURL:
    """Test cases for extract_service_name_from_url function."""

    def test_extract_service_name_featureserver(self):
        """Test extracting service name from FeatureServer URL."""
        url = "https://services.arcgis.com/rest/services/TestService/FeatureServer"
        result = extract_service_name_from_url(url)
        assert result == "TestService"

    def test_extract_service_name_mapserver(self):
        """Test extracting service name from MapServer URL."""
        url = "https://services.arcgis.com/rest/services/TestService/MapServer"
        result = extract_service_name_from_url(url)
        assert result == "TestService"

    def test_extract_service_name_with_folder(self):
        """Test extracting service name from URL with folder."""
        url = (
            "https://services.arcgis.com/rest/services/folder/TestService/FeatureServer"
        )
        result = extract_service_name_from_url(url)
        assert result == "TestService"

    def test_extract_service_name_no_server_type(self):
        """Test extracting service name from URL without server type."""
        url = "https://services.arcgis.com/rest/services/TestService"
        result = extract_service_name_from_url(url)
        assert result == "TestService"

    def test_extract_service_name_complex_path(self):
        """Test extracting service name from complex URL path."""
        url = "https://services.arcgis.com/P3ePLMYs2RVChkJx/arcgis/rest/services/folder/TestService/FeatureServer/0"
        result = extract_service_name_from_url(url)
        assert result == "TestService"

    def test_extract_service_name_invalid_url(self):
        """Test extracting service name from invalid URL."""
        url = "not-a-valid-url"
        result = extract_service_name_from_url(url)
        assert result is None

    def test_extract_service_name_empty_url(self):
        """Test extracting service name from empty URL."""
        url = ""
        result = extract_service_name_from_url(url)
        assert result is None

    def test_extract_service_name_url_without_path(self):
        """Test extracting service name from URL without path."""
        url = "https://services.arcgis.com"
        result = extract_service_name_from_url(url)
        assert result is None

    def test_extract_service_name_case_insensitive(self):
        """Test that server type matching is case insensitive."""
        url = "https://services.arcgis.com/rest/services/TestService/FEATURESERVER"
        result = extract_service_name_from_url(url)
        assert result == "TestService"


class TestUtilityFunctionsIntegration:
    """Integration tests for utility functions working together."""

    def test_url_building_and_extraction_roundtrip(self):
        """Test that building and extracting URLs work together."""
        base_url = "https://services.arcgis.com/rest/services"
        service_name = "TestService"

        # Build URL
        built_url = build_service_url(base_url, service_name)

        # Extract service name
        extracted_name = extract_service_name_from_url(built_url)

        # Should get back the original service name
        assert extracted_name == service_name


if __name__ == "__main__":
    pytest.main([__file__])
