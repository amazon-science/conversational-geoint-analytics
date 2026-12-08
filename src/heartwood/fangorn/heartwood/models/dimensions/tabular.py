"""Tabular dimensional capability."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, model_validator

from fangorn.heartwood.models.dimensions.base import (
    ColumnBound,
    DimensionInfo,
    Hint,
    Mutable,
)


class TabularInfo(DimensionInfo):
    """Tabular structural capability.

    Owns the structural metadata intrinsic to any table of rows: the
    column schema and (optionally) the per-row identity column.  Spatial
    and temporal are dimensional axes that compose alongside tabular —
    they *reference* columns (geometry_column, timestamp_column) but the
    schema and row identity belong to the table itself.

    Producers declare row identity explicitly — no column-name sniffing.
    Connectors know their identity at ingestion (ESRI's OID field, OGC's
    feature id, STAC's item id); transformers carry it forward when the
    column survives the transformation.

    The columns field is mandatory: if an object is tabular it MUST
    declare its schema. Identity is optional — aggregations, unions, and
    multi-dataset joins are tabular (they have a schema) but lack a
    stable per-row key.

    Every construction site loads the schema from a real source: the
    written Arrow schema at persist time, the Iceberg table schema at
    hydration, a DuckDB DESCRIBE at schema time, or the whole persisted
    form in Postgres JSONB.
    """

    columns: Annotated[list[dict[str, str]], Hint] = Field(min_length=1)
    identity_column: Annotated[str | None, Hint, ColumnBound, Mutable] = None

    @model_validator(mode="after")
    def validate_identity_in_columns(self) -> TabularInfo:
        """When declared, the identity column must exist in the schema."""
        if self.identity_column is not None:
            names = {c["name"] for c in self.columns}
            if self.identity_column not in names:
                raise ValueError(
                    f"identity_column '{self.identity_column}' is not in columns"
                )
        return self

    def propagate(self, output_columns: set[str]) -> TabularInfo | None:
        """Tabular never propagates as an instance.

        The axis re-forms whole at the persist boundary — the storage
        backend has the written schema and combines it with
        :meth:`surviving_identity`. Mid-transform there is no complete
        column schema to construct from, and a partial tabular is not a
        thing.
        """
        return None

    def surviving_identity(self, output_columns: set[str]) -> str | None:
        """The identity column, when it flowed through to the output."""
        if self.identity_column in output_columns:
            return self.identity_column
        return None

    def overlaps(self, other: DimensionInfo) -> bool:
        """Two tables overlap when they share column names (joinable)."""
        if not isinstance(other, TabularInfo):
            return False
        mine = {c["name"] for c in self.columns}
        theirs = {c["name"] for c in other.columns}
        return bool(mine & theirs)

    @property
    def summary(self) -> str:
        id_part = f", id={self.identity_column}" if self.identity_column else ""
        return f"tabular({len(self.columns)} cols{id_part})"
