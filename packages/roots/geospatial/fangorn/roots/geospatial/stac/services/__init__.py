"""STAC services — discovery, tool registration, and formatting."""

from fangorn.roots.geospatial.stac.services.discovery import StacCatalogDiscovery
from fangorn.roots.geospatial.stac.services.formatting import (
    format_collection_detail,
    format_collections,
    format_item_detail,
    format_items,
)
from fangorn.roots.geospatial.stac.services.tool_registration import (
    StacToolRegistrationManager,
)

__all__ = [
    "StacCatalogDiscovery",
    "StacToolRegistrationManager",
    "format_collection_detail",
    "format_collections",
    "format_item_detail",
    "format_items",
]
