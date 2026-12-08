"""Temporal dimensional capability."""

from __future__ import annotations

from typing import Annotated

from pydantic import field_validator

from fangorn.heartwood.models.dimensions.base import (
    ColumnBound,
    DimensionInfo,
    Hint,
    Mutable,
)


class TemporalInfo(DimensionInfo):
    """Temporal dimensional capability.

    Reference frame: timezone.  Coverage: time range.
    Column bindings are populated for STRUCTURED data (None for BLOB/UNSTRUCTURED).
    Producers declare temporal capability explicitly — no column-type sniffing.
    ``timestamp_column`` is also ``Mutable`` so a user can declare it on an
    existing dataset (PATCH dimensions) when the producer didn't.
    Query context (query_time_window) records the temporal bounds of the
    originating query.
    """

    timezone: str = "UTC"
    time_range: list[str] | None = None
    resolution: str | None = None
    timestamp_column: Annotated[str | None, Hint, ColumnBound, Mutable] = None
    event_time_column: Annotated[str | None, Hint, ColumnBound] = None

    # --- Query context ---
    query_time_window: list[str] | None = None
    """[start_iso, end_iso] time bounds of the originating query."""

    @field_validator("time_range", "query_time_window")
    @classmethod
    def validate_time_range(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return v
        if len(v) != 2:
            raise ValueError(
                f"Time range must have exactly 2 values [start, end], got {len(v)}"
            )
        if v[0] > v[1]:
            raise ValueError(f"Time range start ({v[0]}) must be <= end ({v[1]})")
        return v

    def overlaps(self, other: DimensionInfo) -> bool:
        if not isinstance(other, TemporalInfo):
            return False
        if not self.time_range or not other.time_range:
            return True  # Unknown range — assume possible overlap
        return not (
            self.time_range[1] < other.time_range[0]
            or self.time_range[0] > other.time_range[1]
        )

    @property
    def summary(self) -> str:
        parts = [f"temporal({self.timezone}"]
        if self.time_range:
            parts.append(f", {self.time_range[0]}..{self.time_range[1]}")
        return "".join(parts) + ")"
