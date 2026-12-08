"""Object provenance — creation context and lineage.

Groups who created an object, what execution context, which parents,
and what transformation produced it.  The ``transformation`` field
provides edge labels for lineage explainability.

Query context (extent, time window, timestamp) lives in dimensional
capabilities — see :mod:`fangorn.heartwood.models.dimensions`.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ObjectProvenance(BaseModel):
    """Creation context and lineage for a workspace object.

    Groups provenance concerns into a cohesive unit: who created it,
    what execution context, which parents, and what transformation
    produced it.

    The ``transformation`` field captures *how* parent data became this
    object — the missing edge label for lineage explainability.  Every
    object can answer "I was created by applying X to [parents]" without
    querying the audit service.
    """

    source: str = Field(
        default="",
        description="Origin identifier (e.g. roots-geospatial-esri, user-upload, flink-ais)",
    )
    execution_id: str | None = Field(
        default=None,
        description="Warden execution ID for audit trail",
    )
    created_at: str | None = Field(
        default=None,
        description="ISO 8601 UTC creation timestamp",
    )

    query_timestamp: str | None = Field(
        default=None,
        description="ISO 8601 UTC query execution time",
    )

    parent_ids: list[str] = Field(
        default_factory=list,
        description="IDs of parent datasets this was derived from",
    )
    transformation: str | None = Field(
        default=None,
        description=(
            "What operation produced this from parents "
            "(e.g. spatial_join, buffer_500m, filter_by_type)"
        ),
    )


__all__ = ["ObjectProvenance"]
