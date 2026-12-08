"""Roots STAC - SpatioTemporal Asset Catalog MCP server.

Provides dataset discovery against STAC-compliant catalogs.
Dynamically generates per-collection query tools at startup based on
catalog metadata. Also provides static discovery tools (ListCollections,
GetCollection, ListItems, GetItem).
"""

__all__ = [
    "StacCatalogDiscovery",
    "StacConfig",
    "StacToolRegistrationManager",
]

from fangorn.roots.geospatial.stac.config import StacConfig
from fangorn.roots.geospatial.stac.services.discovery import StacCatalogDiscovery
from fangorn.roots.geospatial.stac.services.tool_registration import (
    StacToolRegistrationManager,
)
