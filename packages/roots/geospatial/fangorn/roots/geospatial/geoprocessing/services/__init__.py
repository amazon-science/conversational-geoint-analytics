"""Services for geospatial operations."""

from fangorn.roots.core import BaseStorage, StorageFactory
from fangorn.roots.geospatial.geoprocessing.services.compute import GeospatialCompute

__all__ = [
    "BaseStorage",
    "GeospatialCompute",
    "StorageFactory",
]
