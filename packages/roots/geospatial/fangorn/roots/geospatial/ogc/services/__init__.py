"""OGC services.

This module provides services for OGC operations including
WFS discovery, query, and tool registration.
"""

from fangorn.roots.geospatial.ogc.services.tool_manager import ToolRegistrationManager
from fangorn.roots.geospatial.ogc.services.wfs.discovery import (
    WFSServiceDiscoveryEngine,
)
from fangorn.roots.geospatial.ogc.services.wfs.query import WFSQueryService

__all__ = [
    "ToolRegistrationManager",
    "WFSServiceDiscoveryEngine",
    "WFSQueryService",
]
