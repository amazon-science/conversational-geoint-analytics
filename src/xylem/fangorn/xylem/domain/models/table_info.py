"""Iceberg table metadata — domain value object.

Immutable representation of metadata hydrated from an Iceberg table
snapshot: row count, column schema, dimensional capabilities, and
provenance (source server, dataset type).
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from fangorn.heartwood.models.dimensions import Dimensions


class IcebergTableInfo(BaseModel, frozen=True):
    """Data metadata hydrated from an Iceberg table."""

    location: str = Field(description="S3 location of the table root")
    row_count: int | None = Field(
        default=None, description="Row count from current snapshot summary"
    )
    columns: list[dict[str, str]] | None = Field(
        default=None, description="Column schema [{name, type}]"
    )
    dimensions: Dimensions | None = Field(
        default=None,
        description="Dimensional capabilities deserialized from fangorn.dimensions",
    )
    source: str | None = Field(
        default=None, description="Origin server from fangorn.source"
    )
    dataset_type: str | None = Field(
        default=None, description="Dataset type from fangorn.type"
    )
