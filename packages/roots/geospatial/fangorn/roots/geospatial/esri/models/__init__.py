"""
Data models for the esri-mcp-server package.

This module exports commonly used data models for ArcGIS services,
exceptions, and server configuration.
"""

from .discovery import (
    DomainInfo,
    DomainType,
    FeatureServiceResponse,
    FieldDefinition,
    FieldType,
    GeometryType,
    LayerInfo,
    LayerReference,
    ProcessingResult,
    ServiceInfo,
    ServiceMetadata,
    ServiceReference,
    ServicesResponse,
    SpatialReference,
)
from .exceptions import (
    NetworkError,
    ServiceAnalysisError,
    ServiceDiscoveryError,
)
from .server_settings import (
    EsriMCPServerConfig,
)

__all__ = [
    "ServiceInfo",
    "ServiceMetadata",
    "FeatureServiceResponse",
    "LayerInfo",
    "LayerReference",
    "FieldDefinition",
    "FieldType",
    "GeometryType",
    "DomainInfo",
    "DomainType",
    "ProcessingResult",
    "ServicesResponse",
    "ServiceReference",
    "SpatialReference",
    "NetworkError",
    "ServiceDiscoveryError",
    "ServiceAnalysisError",
    "EsriMCPServerConfig",
]
