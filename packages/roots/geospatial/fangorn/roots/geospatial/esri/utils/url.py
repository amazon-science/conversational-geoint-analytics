"""
Utility functions for the ArcGIS Configuration Generator.

This module provides common utility functions used across different components
of the configuration generator.
"""

from urllib.parse import urljoin, urlparse


def build_service_url(
    base_url: str, service_name: str, service_type: str = "FeatureServer"
) -> str:
    """
    Build a complete service URL from base URL and service name.

    Args:
        base_url: The base services URL
        service_name: The name of the service
        service_type: The type of service (default: FeatureServer)

    Returns:
        Complete service URL
    """
    if not base_url.rstrip("/").endswith("/rest/services"):
        if "/rest/services" not in base_url:
            base_url = urljoin(base_url.rstrip("/") + "/", "rest/services")
        else:
            services_index = base_url.find("/rest/services")
            base_url = base_url[: services_index + len("/rest/services")]

    service_url = f"{base_url.rstrip('/')}/{service_name}/{service_type}"
    return service_url


def extract_service_name_from_url(service_url: str) -> str | None:
    """
    Extract service name from a service URL.

    Args:
        service_url: The complete service URL

    Returns:
        The service name or None if extraction fails
    """
    try:
        parsed = urlparse(service_url)

        if not parsed.scheme or not parsed.netloc:
            return None

        path_parts = [part for part in parsed.path.split("/") if part]

        # Look for the service name (usually before FeatureServer/MapServer)
        for i, part in enumerate(path_parts):
            if part.lower() in ["featureserver", "mapserver"]:
                if i > 0:
                    return path_parts[i - 1]

        if path_parts:
            return path_parts[-1]

    except Exception:
        pass

    return None
