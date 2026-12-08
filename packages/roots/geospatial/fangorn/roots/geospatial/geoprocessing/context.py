"""Per-server tool context for geospatial.

Handlers receive a :class:`GeospatialToolContext` as their first argument via
the ``tool_scope`` async context manager. It bundles the authenticated
worker context with the dataset and document storage services, the compute
engine, and server config so handlers see one typed object instead of reaching
into ``app.state`` with ``Any``.

Two storage seams, because this server emits two shapes of output: ``storage``
writes STRUCTURED parquet datasets (buffer, intersect, distance), ``documents``
writes UNSTRUCTURED text objects (the rendered SVG).
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, SkipValidation

from fangorn.heartwood.mcp import BaseToolContext
from fangorn.heartwood.models import WorkspaceObject
from fangorn.roots.core import BaseStorage, DocumentStorage
from fangorn.roots.geospatial.geoprocessing.config import GeospatialWorkerConfig
from fangorn.roots.geospatial.geoprocessing.services.compute import GeospatialCompute


class GeospatialToolContext(BaseToolContext):
    """Typed context passed to every geospatial tool handler."""

    storage: Annotated[BaseStorage, SkipValidation] = Field(repr=False)
    documents: Annotated[DocumentStorage, SkipValidation] = Field(repr=False)
    compute: Annotated[GeospatialCompute, SkipValidation] = Field(repr=False)
    config: Annotated[GeospatialWorkerConfig, SkipValidation] = Field(repr=False)

    def require_crs(self, dataset: WorkspaceObject) -> str:
        """Validate that a dataset has CRS metadata and return it.

        Raises:
            ValueError: If the dataset has no CRS metadata.
        """
        crs = dataset.dimensions.spatial.crs if dataset.is_spatial else None
        if not crs:
            raise ValueError(
                f"Dataset '{dataset.id}' has no CRS metadata. "
                "Geospatial operations require a known coordinate reference system."
            )
        return crs
