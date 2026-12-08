"""
HTTP client module for ArcGIS REST API operations.

This module provides a shared HTTP client that handles all communication
with ArcGIS services, including connection pooling, retry logic, rate limiting,
and error handling.
"""

from .arcgis import ArcGISHTTPClient

__all__ = ["ArcGISHTTPClient"]
