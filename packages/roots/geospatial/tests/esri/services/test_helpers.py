"""
Test helper functions and utilities.

This module provides helper functions for common testing operations,
mock setup, and test data validation across all test modules.
"""

import json
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
import yaml

from fangorn.roots.geospatial.esri.models.discovery import ServiceInfo, ServiceMetadata
from fangorn.roots.geospatial.esri.models.exceptions import (
    NetworkError,
    ServiceDiscoveryError,
)


class MockSetupHelper:
    """Helper class for setting up mocks consistently across tests."""

    @staticmethod
    def setup_mock_http_client(responses: dict[str, Any]) -> Mock:
        """
        Set up a mock HTTP client with predefined responses.

        Args:
            responses: Dictionary mapping URLs to response data

        Returns:
            Mock HTTP client
        """
        mock_client = Mock()

        def mock_get(url, **kwargs):
            if url in responses:
                response_data = responses[url]
                if isinstance(response_data, Exception):
                    raise response_data

                mock_response = Mock()
                mock_response.status_code = 200
                mock_response.json.return_value = response_data
                mock_response.text = json.dumps(response_data)
                return mock_response
            else:
                # Return 404 for unknown URLs
                mock_response = Mock()
                mock_response.status_code = 404
                mock_response.raise_for_status.side_effect = Exception("Not found")
                return mock_response

        mock_client.get = mock_get
        return mock_client

    @staticmethod
    def setup_mock_async_http_client(responses: dict[str, Any]) -> AsyncMock:
        """
        Set up a mock async HTTP client with predefined responses.

        Args:
            responses: Dictionary mapping URLs to response data

        Returns:
            AsyncMock HTTP client
        """
        mock_client = AsyncMock()

        async def mock_get(url, **kwargs):
            if url in responses:
                response_data = responses[url]
                if isinstance(response_data, Exception):
                    raise response_data

                mock_response = Mock()
                mock_response.status_code = 200
                mock_response.json = AsyncMock(return_value=response_data)
                mock_response.text = json.dumps(response_data)
                return mock_response
            else:
                # Return 404 for unknown URLs
                mock_response = Mock()
                mock_response.status_code = 404
                mock_response.raise_for_status.side_effect = Exception("Not found")
                return mock_response

        mock_client.get = mock_get
        return mock_client

    @staticmethod
    def create_mock_service_discovery_engine(
        services: list[ServiceInfo],
    ) -> Mock:
        """Create a mock service discovery engine."""
        mock_engine = Mock()
        mock_engine.discover_services = AsyncMock(return_value=services)
        return mock_engine

    @staticmethod
    def create_mock_metadata_analyzer(
        metadata_list: list[ServiceMetadata],
    ) -> Mock:
        """Create a mock metadata analyzer."""
        mock_analyzer = Mock()
        mock_analyzer.analyze_multiple_services = AsyncMock(return_value=metadata_list)
        return mock_analyzer

    @staticmethod
    def create_mock_config_generator(output_paths: list[str]) -> Mock:
        """Create a mock configuration generator."""
        mock_generator = Mock()

        def mock_generate_config(metadata):
            # Return different paths for different services
            index = len(mock_generator.generate_configuration.call_args_list)
            if index < len(output_paths):
                return Path(output_paths[index])
            else:
                return Path(f"/path/to/config_{index}.yaml")

        mock_generator.generate_configuration = Mock(side_effect=mock_generate_config)
        return mock_generator


class ValidationHelper:
    """Helper class for validating test results."""

    @staticmethod
    def validate_service_info(
        service_info: ServiceInfo,
        expected_name: str,
        expected_type: str = "FeatureServer",
    ) -> bool:
        """Validate a ServiceInfo object."""
        return (
            service_info.name == expected_name
            and service_info.type == expected_type
            and service_info.url is not None
        )

    @staticmethod
    def validate_service_metadata(
        metadata: ServiceMetadata, should_be_successful: bool = True
    ) -> bool:
        """Validate a ServiceMetadata object."""
        if should_be_successful:
            return (
                metadata.processed_successfully is True
                and metadata.service_info is not None
                and metadata.error is None
            )
        else:
            return (
                metadata.processed_successfully is False and metadata.error is not None
            )

    @staticmethod
    def validate_yaml_config(config_dict: dict[str, Any]) -> list[str]:
        """
        Validate a YAML configuration dictionary.

        Returns:
            List of validation errors (empty if valid)
        """
        errors = []

        # Check required fields
        required_fields = ["server_name", "transport", "name", "url", "tools"]
        for field in required_fields:
            if field not in config_dict:
                errors.append(f"Missing required field: {field}")

        # Validate server_name format
        if "server_name" in config_dict:
            server_name = config_dict["server_name"]
            if (
                not isinstance(server_name, str)
                or not server_name.replace("_", "").replace("-", "").isalnum()
            ):
                errors.append("Invalid server_name format")

        # Validate transport
        if "transport" in config_dict:
            if config_dict["transport"] not in ["stdio", "http", "https"]:
                errors.append("Invalid transport value")

        # Validate tools section
        if "tools" in config_dict:
            tools = config_dict["tools"]
            if not isinstance(tools, dict):
                errors.append("Tools must be a dictionary")
            elif len(tools) == 0:
                errors.append("Tools section cannot be empty")
            else:
                for tool_name, tool_config in tools.items():
                    if not isinstance(tool_config, dict):
                        errors.append(f"Tool '{tool_name}' must be a dictionary")
                    elif "description" not in tool_config:
                        errors.append(f"Tool '{tool_name}' missing description")

        return errors

    @staticmethod
    def validate_file_exists_and_readable(file_path: Path) -> bool:
        """Validate that a file exists and is readable."""
        return (
            file_path.exists() and file_path.is_file() and file_path.stat().st_size > 0
        )


class FileTestHelper:
    """Helper class for file system operations in tests."""

    @staticmethod
    @contextmanager
    def temporary_directory():
        """Context manager for temporary directory."""
        with tempfile.TemporaryDirectory() as temp_dir:
            yield Path(temp_dir)

    @staticmethod
    def create_test_yaml_file(
        directory: Path, filename: str, content: dict[str, Any]
    ) -> Path:
        """Create a test YAML file."""
        file_path = directory / filename
        with open(file_path, "w", encoding="utf-8") as f:
            yaml.dump(content, f, default_flow_style=False, allow_unicode=True)
        return file_path

    @staticmethod
    def read_yaml_file(file_path: Path) -> dict[str, Any]:
        """Read and parse a YAML file."""
        with open(file_path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)

    @staticmethod
    def create_test_directory_structure(
        base_dir: Path, structure: dict[str, Any]
    ) -> None:
        """
        Create a directory structure from a nested dictionary.

        Args:
            base_dir: Base directory to create structure in
            structure: Dictionary where keys are names and values are either
                      None (for files) or dict (for subdirectories)
        """
        for name, content in structure.items():
            path = base_dir / name
            if content is None:
                # Create file
                path.touch()
            elif isinstance(content, dict):
                # Create directory and recurse
                path.mkdir(exist_ok=True)
                FileTestHelper.create_test_directory_structure(path, content)
            elif isinstance(content, str):
                # Create file with content
                path.write_text(content, encoding="utf-8")

    @staticmethod
    def count_files_with_extension(directory: Path, extension: str) -> int:
        """Count files with a specific extension in a directory."""
        return len(list(directory.glob(f"*.{extension.lstrip('.')}")))


class AsyncTestHelper:
    """Helper class for async testing operations."""

    @staticmethod
    async def run_with_timeout(coro, timeout: float = 5.0):
        """Run a coroutine with a timeout."""
        import asyncio

        return await asyncio.wait_for(coro, timeout=timeout)

    @staticmethod
    def create_async_mock_with_side_effect(
        side_effect_list: list[Any],
    ) -> AsyncMock:
        """Create an AsyncMock with a side effect list."""
        mock = AsyncMock()
        mock.side_effect = side_effect_list
        return mock

    @staticmethod
    def create_async_mock_with_return_values(
        return_values: list[Any],
    ) -> AsyncMock:
        """Create an AsyncMock that returns different values on each call."""
        mock = AsyncMock()
        call_count = 0

        async def side_effect(*args, **kwargs):
            nonlocal call_count
            if call_count < len(return_values):
                result = return_values[call_count]
                call_count += 1
                return result
            else:
                return return_values[-1] if return_values else None

        mock.side_effect = side_effect
        return mock


class ErrorTestHelper:
    """Helper class for testing error scenarios."""

    @staticmethod
    def create_network_error(
        url: str,
        message: str = "Network error",
        status_code: int | None = None,
    ) -> NetworkError:
        """Create a NetworkError for testing."""
        return NetworkError(url, message, status_code=status_code)

    @staticmethod
    def create_service_discovery_error(
        url: str, message: str = "Discovery failed"
    ) -> ServiceDiscoveryError:
        """Create a ServiceDiscoveryError for testing."""
        return ServiceDiscoveryError(url, message)

    @staticmethod
    def create_mock_that_raises(exception: Exception) -> Mock:
        """Create a mock that raises an exception when called."""
        mock = Mock()
        mock.side_effect = exception
        return mock

    @staticmethod
    def create_async_mock_that_raises(exception: Exception) -> AsyncMock:
        """Create an async mock that raises an exception when called."""
        mock = AsyncMock()
        mock.side_effect = exception
        return mock


class ParameterizedTestHelper:
    """Helper class for parameterized testing."""

    @staticmethod
    def create_test_cases(
        base_case: dict[str, Any], variations: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """
        Create test cases by applying variations to a base case.

        Args:
            base_case: Base test case dictionary
            variations: List of dictionaries with variations to apply

        Returns:
            List of test case dictionaries
        """
        test_cases = []
        for variation in variations:
            test_case = base_case.copy()
            test_case.update(variation)
            test_cases.append(test_case)
        return test_cases

    @staticmethod
    def generate_field_type_combinations() -> list[tuple]:
        """Generate combinations of field types for testing."""
        from fangorn.roots.geospatial.esri.models.discovery import FieldType

        field_types = [
            FieldType.STRING,
            FieldType.INTEGER,
            FieldType.DOUBLE,
            FieldType.DATE,
            FieldType.OID,
        ]

        combinations = []
        for field_type in field_types:
            combinations.append((field_type, f"TEST_{field_type.value.upper()}_FIELD"))

        return combinations


class LoggingTestHelper:
    """Helper class for testing logging functionality."""

    @staticmethod
    @contextmanager
    def capture_logs(logger_name: str, level: int = None):
        """Context manager to capture log messages."""
        import logging
        from io import StringIO

        logger = logging.getLogger(logger_name)
        original_level = logger.level

        if level is not None:
            logger.setLevel(level)

        # Create string stream to capture logs
        log_stream = StringIO()
        handler = logging.StreamHandler(log_stream)
        handler.setLevel(level or logging.DEBUG)

        # Add handler
        logger.addHandler(handler)

        try:
            yield log_stream
        finally:
            # Clean up
            logger.removeHandler(handler)
            logger.setLevel(original_level)

    @staticmethod
    def parse_log_messages(log_output: str) -> list[str]:
        """Parse log output into individual messages."""
        return [line.strip() for line in log_output.split("\n") if line.strip()]


class ConfigurationTestHelper:
    """Helper class for testing configuration-related functionality."""

    @staticmethod
    def create_minimal_valid_config() -> dict[str, Any]:
        """Create a minimal valid MCP configuration."""
        return {
            "server_name": "test_esri_mcp_server",
            "transport": "stdio",
            "name": "TestService",
            "url": "https://services.arcgis.com/test/FeatureServer",
            "tools": {"QueryTest": {"description": "Test query tool"}},
        }

    @staticmethod
    def create_comprehensive_config() -> dict[str, Any]:
        """Create a comprehensive MCP configuration for testing."""
        return {
            "server_name": "comprehensive_test_esri_mcp_server",
            "transport": "stdio",
            "name": "ComprehensiveTestService",
            "url": "https://services.arcgis.com/test/ComprehensiveService/FeatureServer",
            "max_output": 5000,
            "spatial_reference": 3857,
            "tools": {
                "QueryComprehensiveService": {
                    "description": "Query data from the Comprehensive Test Service with advanced filtering",
                    "parameters": {
                        "where_clause": {
                            "description": "SQL WHERE clause with field examples",
                            "type": "string",
                            "default": "1=1",
                        },
                        "max_records": {
                            "description": "Maximum number of records",
                            "type": "integer",
                            "default": 1000,
                            "minimum": 1,
                            "maximum": 10000,
                        },
                        "output_format": {
                            "description": "Output format",
                            "type": "string",
                            "enum": ["json", "geojson"],
                            "default": "json",
                        },
                    },
                }
            },
        }

    @staticmethod
    def modify_config(
        base_config: dict[str, Any], modifications: dict[str, Any]
    ) -> dict[str, Any]:
        """Apply modifications to a configuration dictionary."""
        import copy

        modified_config = copy.deepcopy(base_config)

        def apply_modifications(target: dict[str, Any], mods: dict[str, Any]):
            for key, value in mods.items():
                if (
                    isinstance(value, dict)
                    and key in target
                    and isinstance(target[key], dict)
                ):
                    apply_modifications(target[key], value)
                else:
                    target[key] = value

        apply_modifications(modified_config, modifications)
        return modified_config


# Pytest fixtures that can be imported by test modules
@pytest.fixture
def temp_directory():
    """Pytest fixture for temporary directory."""
    with FileTestHelper.temporary_directory() as temp_dir:
        yield temp_dir


@pytest.fixture
def mock_http_responses():
    """Pytest fixture for mock HTTP responses."""
    from .fixtures import MockArcGISResponses

    return MockArcGISResponses()


@pytest.fixture
def test_data_factory():
    """Pytest fixture for test data factory."""
    from .fixtures import TestDataFactory

    return TestDataFactory()


@pytest.fixture
def validation_helper():
    """Pytest fixture for validation helper."""
    return ValidationHelper()


# Export commonly used helpers
__all__ = [
    "MockSetupHelper",
    "ValidationHelper",
    "FileTestHelper",
    "AsyncTestHelper",
    "ErrorTestHelper",
    "ParameterizedTestHelper",
    "LoggingTestHelper",
    "ConfigurationTestHelper",
]
