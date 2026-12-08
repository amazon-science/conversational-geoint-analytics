"""Storage backends for Roots MCP servers.

Dual-format storage layer: Parquet (S3) and Iceberg (PyIceberg).
Use ``StorageFactory.create()`` to get the appropriate backend
based on available configuration.

Two persist APIs on the dataset backends:
- ``persist_and_respond()`` — legacy, infers WorkspaceObject from GeoDataFrame
- ``persist()`` — new, caller builds WorkspaceObject, storage writes + responds

``DocumentStorage`` is the third, orthogonal backend: UTF-8 text (markdown,
HTML, SVG) written as an UNSTRUCTURED workspace object. It lives here rather
than inside one server because more than one server produces documents —
roots-platform-artifacts saves agent-authored reports, roots-geospatial-geoprocessing saves rendered
rendered SVGs — and a server importing another server's services would invert
the ports-and-adapters layout.
"""

from fangorn.roots.core.storage.base import (
    BaseStorage,
    BlobTooLargeError,
    build_dimensions,
    finalize_dimensions,
)
from fangorn.roots.core.storage.continuation import ContinuationState
from fangorn.roots.core.storage.document import DocumentStorage
from fangorn.roots.core.storage.factory import StorageFactory
from fangorn.roots.core.storage.iceberg import IcebergStorage
from fangorn.roots.core.storage.parquet import DatasetStorage
from fangorn.roots.core.storage.paths import (
    format_workspace_data_prefix,
    is_under_prefix,
)

__all__ = [
    "BaseStorage",
    "BlobTooLargeError",
    "ContinuationState",
    "DatasetStorage",
    "DocumentStorage",
    "IcebergStorage",
    "StorageFactory",
    "build_dimensions",
    "finalize_dimensions",
    "format_workspace_data_prefix",
    "is_under_prefix",
]
