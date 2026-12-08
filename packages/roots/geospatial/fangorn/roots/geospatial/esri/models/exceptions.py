"""Custom exception classes for the Esri MCP Server.

This module defines specific exception types for different error scenarios
that can occur during service discovery, analysis, and configuration generation.
All exceptions extend FangornError from heartwood for consistent error handling.
"""

from fangorn.heartwood.exceptions import FangornError


class ArcGISConfigGeneratorError(FangornError):
    """Base exception class for ArcGIS Configuration Generator errors."""

    def __init__(self, message: str, details: str | None = None):
        self.message = message
        self.details = details
        super().__init__(self.message)

    def __str__(self) -> str:
        if self.details:
            return f"{self.message}: {self.details}"
        return self.message


class ServiceDiscoveryError(ArcGISConfigGeneratorError):
    """Raised when service discovery fails."""

    def __init__(self, services_url: str, message: str, details: str | None = None):
        self.services_url = services_url
        super().__init__(message, details)


class ServiceAnalysisError(ArcGISConfigGeneratorError):
    """Raised when service metadata analysis fails."""

    def __init__(
        self,
        service_name: str,
        service_url: str,
        message: str,
        details: str | None = None,
    ):
        self.service_name = service_name
        self.service_url = service_url
        super().__init__(message, details)


class ConfigurationGenerationError(ArcGISConfigGeneratorError):
    """Raised when configuration file generation fails."""

    def __init__(self, service_name: str, message: str, details: str | None = None):
        self.service_name = service_name
        super().__init__(message, details)


class EsriConfigValidationError(ArcGISConfigGeneratorError):
    """Raised when configuration validation fails."""

    def __init__(self, config_file: str, message: str, details: str | None = None):
        self.config_file = config_file
        super().__init__(message, details)


class NetworkError(ArcGISConfigGeneratorError):
    """Raised when network requests fail."""

    def __init__(
        self,
        url: str,
        message: str,
        status_code: int | None = None,
        details: str | None = None,
    ):
        self.url = url
        self.status_code = status_code
        super().__init__(message, details)


class AuthenticationError(ArcGISConfigGeneratorError):
    """Raised when authentication fails for secured services."""

    def __init__(
        self,
        service_url: str,
        message: str = "Authentication required",
        details: str | None = None,
    ):
        self.service_url = service_url
        super().__init__(message, details)


class InvalidServiceError(ArcGISConfigGeneratorError):
    """Raised when a service is not a valid Feature Service or is inaccessible."""

    def __init__(
        self,
        service_name: str,
        service_url: str,
        message: str,
        details: str | None = None,
    ):
        self.service_name = service_name
        self.service_url = service_url
        super().__init__(message, details)


class FileSystemError(ArcGISConfigGeneratorError):
    """Raised when file system operations fail."""

    def __init__(
        self,
        file_path: str,
        operation: str,
        message: str,
        details: str | None = None,
    ):
        self.file_path = file_path
        self.operation = operation
        super().__init__(message, details)


class URLValidationError(ArcGISConfigGeneratorError):
    """Raised when URL validation fails."""

    def __init__(
        self,
        url: str,
        message: str = "Invalid URL format",
        details: str | None = None,
    ):
        self.url = url
        super().__init__(message, details)


class EsriMCPError(FangornError):
    """Base exception for ESRI MCP operations."""

    pass
