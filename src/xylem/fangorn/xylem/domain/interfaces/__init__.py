"""Domain interfaces (protocols) for Xylem.

Defines contracts that infrastructure implementations must fulfill.
"""

from fangorn.xylem.domain.interfaces.catalog_reader import CatalogReader
from fangorn.xylem.domain.interfaces.embedding_provider import EmbeddingProvider
from fangorn.xylem.domain.interfaces.grant_check import (
    DatasetGrantCheck,
    OverwriteCheck,
)
from fangorn.xylem.domain.interfaces.lineage_store import LineageStore
from fangorn.xylem.domain.interfaces.metadata_store import WorkspaceMetadataStore
from fangorn.xylem.domain.interfaces.object_handler import ObjectHandler
from fangorn.xylem.domain.interfaces.server_registry import (
    NOT_UPDATABLE_SERVER_FIELDS,
    UPDATABLE_SERVER_FIELDS,
    ServerRegistry,
)
from fangorn.xylem.domain.interfaces.tool_connector import (
    ProgressCallback,
    ToolConnector,
)

__all__ = [
    "NOT_UPDATABLE_SERVER_FIELDS",
    "UPDATABLE_SERVER_FIELDS",
    "CatalogReader",
    "DatasetGrantCheck",
    "EmbeddingProvider",
    "LineageStore",
    "ObjectHandler",
    "OverwriteCheck",
    "ProgressCallback",
    "ServerRegistry",
    "ToolConnector",
    "WorkspaceMetadataStore",
]
