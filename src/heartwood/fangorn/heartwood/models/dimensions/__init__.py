"""Dimensional capabilities for workspace objects.

Each dimension follows the same pattern: reference frame, coverage,
resolution, and column bindings.  New dimensions are added by subclassing
:class:`DimensionInfo` and adding a field to :class:`Dimensions`.

Public API:
    Dimensions, TabularInfo, SpatialInfo, TemporalInfo, ImageryInfo,
    ImageryRepresentation, ModelInfo, CapabilityInfo, propagate_dimensions
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel, model_validator

from fangorn.heartwood.models.dimensions.base import (
    ColumnBound,
    DimensionInfo,
    Hint,
    Mutable,
)
from fangorn.heartwood.models.dimensions.capability import CapabilityInfo
from fangorn.heartwood.models.dimensions.imagery import (
    ImageryInfo,
    ImageryRepresentation,
)
from fangorn.heartwood.models.dimensions.model import ModelInfo
from fangorn.heartwood.models.dimensions.spatial import SpatialInfo
from fangorn.heartwood.models.dimensions.tabular import TabularInfo
from fangorn.heartwood.models.dimensions.temporal import TemporalInfo


class Dimensions(BaseModel):
    """Dimensional capabilities — closed set, for correlation.

    Each dimension has a reference frame, coverage, resolution, and
    column bindings.  New dimensions are added here when a new
    correlation axis is needed: subclass DimensionInfo, add a field.
    The generic methods (axes, overlaps, summary) work automatically.
    """

    tabular: TabularInfo | None = None
    spatial: SpatialInfo | None = None
    temporal: TemporalInfo | None = None
    imagery: ImageryInfo | None = None
    model: ModelInfo | None = None
    capability: CapabilityInfo | None = None

    @model_validator(mode="before")
    @classmethod
    def _strip_degenerate_tabular(cls, data: dict) -> dict:
        """Drop a tabular axis with no schema (pre-migration rows)."""
        if isinstance(data, dict):
            tab = data.get("tabular")
            if isinstance(tab, dict) and not tab.get("columns"):
                data = {**data, "tabular": None}
        return data

    def _iter_populated(self) -> list[tuple[str, DimensionInfo]]:
        return [
            (name, getattr(self, name))
            for name in type(self).model_fields
            if getattr(self, name) is not None
        ]

    @property
    def axes(self) -> list[str]:
        """Which dimensions are present."""
        return [name for name, _ in self._iter_populated()]

    def overlaps(self, other: Dimensions) -> dict[str, bool]:
        """Can two objects be correlated along each populated axis?"""
        result = {}
        for name, dim in self._iter_populated():
            other_dim = getattr(other, name, None)
            if other_dim is not None:
                result[name] = dim.overlaps(other_dim)
        return result

    @property
    def summary(self) -> str:
        """Human-readable summary of all populated dimensions."""
        return ", ".join(dim.summary for _, dim in self._iter_populated())

    def to_hints(self) -> Dimensions:
        """Return a lightweight copy with only ``Hint``-annotated fields.

        Strips data-derived fields so only structural column bindings
        remain.  Used by Xylem to persist dimension *shape* in JSONB
        while dense metadata lives in Iceberg table properties.

        Dimensions with no Hint-annotated fields at all are excluded
        entirely — there's nothing for the hint to carry.
        """
        hints = {}
        for name, dim in self._iter_populated():
            if dim.has_hint_fields():
                hints[name] = dim.to_hint()
            # else: dimension has no Hint fields, skip it
        return Dimensions(**hints)


def propagate_dimensions(
    input_dims: Dimensions | None,
    output_columns: Sequence[str],
) -> Dimensions | None:
    """Carry input dimension declarations onto a transform output.

    Delegates to each populated dimension's :meth:`DimensionInfo.propagate`
    — every axis checks for itself whether its declared property held
    through the transformation (did the identity column flow through on
    tabular, did the geometry binding survive on spatial).  Dense fields
    (extent, time_range, columns) never propagate; the persisting storage
    backend recomputes them from the output data.

    Args:
        input_dims: Dimensions of the input dataset (None passes through).
        output_columns: Column names present in the transform output.

    Returns:
        A Dimensions holding each axis that survived, or None when none did.
    """
    if input_dims is None:
        return None

    available = set(output_columns)
    surviving = {
        name: propagated
        for name, dim in input_dims._iter_populated()
        if (propagated := dim.propagate(available)) is not None
    }
    if not surviving:
        return None
    return Dimensions(**surviving)


__all__ = [
    "CapabilityInfo",
    "ColumnBound",
    "DimensionInfo",
    "Dimensions",
    "Hint",
    "ImageryInfo",
    "ImageryRepresentation",
    "ModelInfo",
    "Mutable",
    "SpatialInfo",
    "TabularInfo",
    "TemporalInfo",
    "propagate_dimensions",
]
