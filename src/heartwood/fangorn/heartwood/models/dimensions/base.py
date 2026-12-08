"""Base types for dimensional capabilities.

Internal module — consumers should import from
:mod:`fangorn.heartwood.models.dimensions` directly.
"""

from __future__ import annotations

from pydantic import BaseModel


class _Hint:
    """Marker for persisted structural-hint fields.

    Fields annotated with ``Hint`` survive :meth:`DimensionInfo.to_hint`
    and are persisted to Xylem's JSONB.  All other fields are considered
    dense data-derived metadata and are stripped (sourced from Iceberg).
    """


Hint = _Hint()
"""Annotate a DimensionInfo field to mark it as a structural hint."""


class _ColumnBound:
    """Marker for fields whose string value names a column in the data.

    Only ``ColumnBound`` fields participate in the base
    :meth:`DimensionInfo.propagate` — a binding survives a transform
    when its column appears in the output.  A ``Hint`` that is merely a
    persisted identifier (a framework name, an MLflow run id) is NOT a
    column binding and must not be matched against output columns.
    Fields that are both persisted and column-bound carry both markers.
    """


ColumnBound = _ColumnBound()
"""Annotate a DimensionInfo field whose value is a column name in the data."""


class _MutableField:
    """Marker for dimension fields that can be updated via PATCH.

    Fields annotated with ``Mutable`` can be changed after creation
    through the dimension PATCH endpoint.  Unmarked fields are immutable
    — set by the producer at creation time and protected from mutation.
    """


Mutable = _MutableField()
"""Annotate a DimensionInfo field to mark it as mutable via PATCH."""


class DimensionInfo(BaseModel):
    """Base for dimensional capabilities.

    Every dimension implements overlaps() and summary().  The Dimensions
    container iterates over populated fields generically — adding a new
    dimension means: subclass this, add a field to Dimensions, done.

    Fields annotated with ``Hint`` are structural hints that persist to
    JSONB.  Fields annotated with ``ColumnBound`` name a column in the
    data and participate in propagation.  All other fields are dense
    metadata sourced from Iceberg on demand.
    """

    def overlaps(self, other: DimensionInfo) -> bool:
        """Do two instances of this dimension overlap?"""
        raise NotImplementedError

    @property
    def summary(self) -> str:
        """Human-readable one-liner for agent context."""
        raise NotImplementedError

    def has_hint_fields(self) -> bool:
        """Whether this dimension declares any Hint-annotated fields."""
        return any(
            any(isinstance(m, _Hint) for m in fi.metadata)
            for fi in type(self).model_fields.values()
        )

    def column_bindings(self) -> dict[str, str]:
        """ColumnBound-annotated fields currently bound to a column name."""
        bindings: dict[str, str] = {}
        for name, field_info in type(self).model_fields.items():
            is_bound = any(isinstance(m, _ColumnBound) for m in field_info.metadata)
            value = getattr(self, name)
            if is_bound and isinstance(value, str):
                bindings[name] = value
        return bindings

    def propagate(self, output_columns: set[str]) -> DimensionInfo | None:
        """Carry this dimension's declaration onto a transform output.

        Each dimension owns its propagation semantics — a per-axis check
        that the declared property held through the transformation.  The
        base implementation keeps each ``ColumnBound`` binding whose
        column exists in the output and drops the axis when none
        survived.  Dimensions with no ``ColumnBound`` fields (model,
        capability — their hints are identifiers, not columns) therefore
        never propagate through the base implementation.

        Subclasses override when their semantics differ: spatial
        enforces the lat/lon pairing and tabular never propagates
        (the axis re-forms whole at the persist boundary).

        Args:
            output_columns: Column names present in the transform output.

        Returns:
            A hints-only instance carrying the surviving bindings, or
            None when the axis does not survive the transformation.
        """
        surviving = {
            field: column
            for field, column in self.column_bindings().items()
            if column in output_columns
        }
        if not surviving:
            return None
        return type(self)(**surviving)

    def to_hint(self) -> DimensionInfo:
        """Return a copy with only ``Hint``-annotated fields populated."""
        hint_values = {}
        for name, field_info in type(self).model_fields.items():
            if any(isinstance(m, _Hint) for m in field_info.metadata):
                hint_values[name] = getattr(self, name)
        return type(self)(**hint_values)

    def mutable_fields(self) -> set[str]:
        """Field names that can be updated via PATCH."""
        return {
            name
            for name, fi in type(self).model_fields.items()
            if any(isinstance(m, _MutableField) for m in fi.metadata)
        }

    def apply_mutable_patch(self, patch: DimensionInfo) -> DimensionInfo:
        """Merge mutable fields from *patch* onto this instance.

        Uses ``model_fields_set`` to distinguish explicitly provided
        fields from defaulted ones.  Only fields the caller explicitly
        set are considered — this allows resetting a mutable field to
        its default (e.g., ``schedule_enabled=False``).

        Immutable fields that were explicitly set to a value differing
        from ``self`` cause a ``ValueError`` listing the field names.

        Returns:
            A new instance with mutable fields from *patch* and
            immutable fields from ``self``.
        """
        mutable = self.mutable_fields()
        cls = type(self)
        explicitly_set = patch.model_fields_set
        immutable_violations = []

        for name in explicitly_set:
            if name in mutable:
                continue
            current = getattr(self, name)
            patched = getattr(patch, name)
            if current != patched:
                immutable_violations.append(name)

        if immutable_violations:
            fields = ", ".join(sorted(immutable_violations))
            raise ValueError(
                f"Cannot modify immutable fields on {cls.__name__}: {fields}"
            )

        merged = self.model_dump()
        for name in mutable:
            if name in explicitly_set:
                merged[name] = getattr(patch, name)
        return cls(**merged)
