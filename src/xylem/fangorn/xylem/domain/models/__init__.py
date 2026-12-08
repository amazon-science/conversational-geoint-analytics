"""Domain models for Xylem.

Core domain entities and value objects.
"""

from fangorn.xylem.domain.models.citation import CitationLimits, ExtractionTrace
from fangorn.xylem.domain.models.dataset import (
    WorkspaceObjectMeta,
)
from fangorn.xylem.domain.models.lineage import (
    InvocationRow,
    LineageEdge,
    LineageEdgeRow,
    LineageGraphResponse,
    LineageNode,
)
from fangorn.xylem.domain.models.references import (
    DatasetReference,
    DatasetReferenceSpec,
    FormatTypes,
    ReferenceAccessor,
    ReferenceAccessorSpec,
    ReferenceCapabilitySpec,
    ReferenceFormat,
)
from fangorn.xylem.domain.models.table_info import IcebergTableInfo
from fangorn.xylem.domain.models.tool_io import (
    DatasetReceipt,
    ResolvedDatasetReference,
    ToolResultPersistence,
    build_dataset_summary,
)
from fangorn.xylem.domain.objects import ALLOWED_OBJECT_TYPES

__all__ = [
    # Citation models
    "CitationLimits",
    "ExtractionTrace",
    # Dataset models
    "ALLOWED_OBJECT_TYPES",
    "IcebergTableInfo",
    "WorkspaceObjectMeta",
    # Tool I/O boundary contracts
    "DatasetReceipt",
    "ResolvedDatasetReference",
    "ToolResultPersistence",
    "build_dataset_summary",
    # Lineage models
    "InvocationRow",
    "LineageEdge",
    "LineageEdgeRow",
    "LineageGraphResponse",
    "LineageNode",
    # Reference models
    "DatasetReference",
    "DatasetReferenceSpec",
    "FormatTypes",
    "ReferenceAccessor",
    "ReferenceAccessorSpec",
    "ReferenceCapabilitySpec",
    "ReferenceFormat",
]
