"""Workspace object model — unified persistence types.

Two models, two capability layers:

* **WorkspaceObject** — the single canonical descriptor.  Producers write
  it, the catalogue stores it, consumers project WorkspaceRef from it.
* **WorkspaceRef** — a consumer projection that carries enough metadata
  for agents and machine clients to act without extra lookups.

Capabilities are described via two layers:

* **Dimensions** (closed set) — axes along which objects can be correlated:
  spatial overlap, temporal overlap.  Each dimension has a reference frame,
  coverage, resolution, and column bindings.
* **Annotations** (open set) — object-level key-value metadata for
  filtering and faceting: entity mentions, classification labels, modality,
  topic.  New keys require no code changes.

Both WorkspaceObject and WorkspaceRef satisfy the
:class:`~fangorn.heartwood.duckdb.queries.DatasetLike` protocol so they can be
used directly with ``CTEQueryService``.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, computed_field

if TYPE_CHECKING:
    from mcp.types import TextContent

from fangorn.heartwood.enums import (
    ContentLabels,
    DatasetStatus,
    DataStructure,
    FillPattern,
    TableFormat,
)

from .annotation import Annotation
from .dimensions import DimensionInfo, Dimensions, SpatialInfo, TemporalInfo
from .provenance import ObjectProvenance


def _title_to_table_name(title: str) -> str:
    """Derive a SQL-safe snake_case table name from a human-readable title.

    Examples:
        "Buffer Result" -> "buffer_result"
        "WFS Query: buildings" -> "wfs_query_buildings"
        "Vessel Positions (AIS)" -> "vessel_positions_ais"
        "01-geojson-polygons" -> "t_01_geojson_polygons"

    An unquoted SQL identifier cannot start with a digit, so such names get a
    ``t_`` prefix (mirrored by ``DatasetMetadata.table_name``'s ``T``, so the
    case/underscore-insensitive reference normalization still pairs them).
    """
    name = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")
    if name[:1].isdigit():
        name = f"t_{name}"
    return name or "data"


class WorkspaceObject(BaseModel):
    """Canonical workspace object descriptor.

    Every piece of data in a workspace — whether produced by a roots
    server, uploaded by a user, written by an external pipeline, or
    synthesized by an agent — is described by this single model.

    Domain capabilities (``is_spatial``, ``is_temporal``) delegate to
    typed dimension objects inside the ``dimensions`` container.
    Producers declare capabilities explicitly — no column-type sniffing.
    """

    id: str = Field(description="Object ID (typically tool_call_id)")
    workspace_id: str = Field(description="Workspace the object belongs to")
    title: str = Field(description="Human-readable title")
    description: str = Field(default="", description="Description of the data")

    structure: DataStructure = Field(
        description="Primary structural type: STRUCTURED, UNSTRUCTURED, BLOB",
    )
    mime_type: str = Field(
        description="Content MIME type (always present)",
    )
    table_format: TableFormat | None = Field(
        default=None,
        description="PARQUET or ICEBERG (STRUCTURED only)",
    )
    fill_pattern: FillPattern = Field(
        default=FillPattern.SNAPSHOT,
        description="How data arrives: snapshot, streaming, or static",
    )

    location: str = Field(description="S3 URI of the data")
    table_name: str | None = Field(
        default=None,
        description="SQL-safe name (derived from title if not set)",
    )

    dimensions: Dimensions | None = Field(
        default=None,
        description=(
            "Dimensional capabilities: tabular, spatial, temporal, "
            "imagery, model, capability (closed set)"
        ),
    )

    annotations: list[Annotation] | None = Field(
        default=None,
        description="Object-level metadata for filtering/faceting (open set)",
    )

    # Rendering hint for UNSTRUCTURED objects
    language: str | None = Field(
        default=None,
        description="Code syntax language: python, sql, etc.",
    )

    status: DatasetStatus = Field(
        default=DatasetStatus.PENDING,
        description="Lifecycle status",
    )
    size: int = Field(
        default=0,
        description="Row count (STRUCTURED) or byte size (BLOB/UNSTRUCTURED)",
    )

    truncated: bool = Field(
        default=False,
        description="True when the result stopped at its per-query row cap, so "
        "it is a slice of a larger answer rather than the whole. Carried on the "
        "result a tool returns; not stored in the catalogue",
    )
    row_cap: int | None = Field(
        default=None,
        description="The per-query row cap the result stopped at; set only "
        "when truncated",
    )

    provenance: ObjectProvenance = Field(
        default_factory=ObjectProvenance,
        description="Creation context, lineage, and query provenance",
    )

    @computed_field  # type: ignore[prop-decorator]
    @property
    def resolved_table_name(self) -> str:
        """SQL-safe table name — explicit value or derived from title."""
        if self.table_name:
            return self.table_name
        return _title_to_table_name(self.title)

    @property
    def is_tabular(self) -> bool:
        """Has tabular dimensional capability (declared schema and identity)."""
        return self.dimensions is not None and self.dimensions.tabular is not None

    @property
    def is_spatial(self) -> bool:
        """Has spatial dimensional capability."""
        return self.dimensions is not None and self.dimensions.spatial is not None

    @property
    def is_temporal(self) -> bool:
        """Has temporal dimensional capability."""
        return self.dimensions is not None and self.dimensions.temporal is not None

    @property
    def is_model(self) -> bool:
        """Has model dimensional capability (is a trained ML artifact)."""
        return self.dimensions is not None and self.dimensions.model is not None

    @property
    def is_capability(self) -> bool:
        """Has capability dimensional capability (is a registered MCP tool)."""
        return self.dimensions is not None and self.dimensions.capability is not None

    @property
    def is_queryable(self) -> bool:
        """Can be queried via DuckDB SQL."""
        return self.structure == DataStructure.STRUCTURED

    @property
    def is_managed(self) -> bool:
        """Has a catalog layer (Iceberg) managing snapshots and compaction."""
        return self.table_format == TableFormat.ICEBERG

    @property
    def is_streaming(self) -> bool:
        """Continuously receiving data (never reaches COMPLETE status)."""
        return self.fill_pattern == FillPattern.STREAMING

    @property
    def is_processable(self) -> bool:
        """Binary content that needs a processor agent to extract/convert."""
        return self.structure == DataStructure.BLOB

    @property
    def ref(self) -> WorkspaceRef:
        """Project a WorkspaceRef for downstream consumption.

        Deliberate field-by-field projection — makes explicit what
        crosses the boundary from canonical object to consumer view.
        """
        return WorkspaceRef(
            id=self.id,
            title=self.title,
            table_name=self.resolved_table_name,
            structure=self.structure,
            mime_type=self.mime_type,
            table_format=self.table_format,
            dimensions=self.dimensions,
            annotations=self.annotations,
            size=self.size,
            truncated=self.truncated,
            row_cap=self.row_cap,
            parent_dataset_ids=self.provenance.parent_ids,
        )

    def to_mcp_response(self, summary: str) -> list[TextContent]:
        """Build MCP response with DATASET label for gateway registration.

        The ``summary`` block is labeled PREVIEW: it is the bounded,
        assistant-facing view of the result (e.g. sample rows). When the
        gateway persists this dataset it replaces the raw payload with a
        compact receipt but keeps PREVIEW-labeled blocks, so the agent still
        sees the values it produced. The JSON block is labeled DATASET so the
        gateway registers it and strips it from the LLM context.

        Args:
            summary: Human-readable preview/summary for the assistant.

        Returns:
            Two-part MCP response (PREVIEW summary + DATASET metadata).
        """
        from mcp.types import Annotations, TextContent  # noqa: PLC0415

        return [
            TextContent(
                type="text",
                text=summary,
                annotations=Annotations(
                    audience=["assistant"],
                    label=ContentLabels.PREVIEW.value,
                ),
            ),
            TextContent(
                type="text",
                text=self.model_dump_json(),
                annotations=Annotations(
                    audience=["user"],
                    label=ContentLabels.DATASET.value,
                ),
            ),
        ]

    @staticmethod
    def schema_from_dataframe(df: Any) -> tuple[list[dict[str, str]], str | None]:
        """Extract column schema and geometry column from a DataFrame.

        Args:
            df: A pandas DataFrame or geopandas GeoDataFrame.

        Returns:
            Tuple of (columns list, geometry_column name or None).
        """
        columns = [
            {"name": col, "type": str(df[col].dtype)}
            for col in df.columns
            if col != "geometry"
        ]
        geometry_column = "geometry" if "geometry" in df.columns else None
        return columns, geometry_column

    @classmethod
    def error_response(cls, error: str) -> list[TextContent]:
        """Build response for failed operations.

        Args:
            error: Error message describing the failure.

        Returns:
            List with single TextContent for assistant.
        """
        from mcp.types import Annotations, TextContent  # noqa: PLC0415

        return [
            TextContent(
                type="text",
                text=f"Error: {error}",
                annotations=Annotations(audience=["assistant"]),
            )
        ]

    @classmethod
    def empty_response(cls, message: str) -> list[TextContent]:
        """Build response for empty/no-result operations.

        Args:
            message: Message explaining why no results were returned.

        Returns:
            List with single TextContent for assistant.
        """
        from mcp.types import Annotations, TextContent  # noqa: PLC0415

        return [
            TextContent(
                type="text",
                text=message,
                annotations=Annotations(audience=["assistant"]),
            )
        ]

    @staticmethod
    def is_output_dict(data: Any) -> bool:
        """Check if data is a serialized WorkspaceObject dict.

        Checks for the ``id`` and ``location`` fields that are always
        present in ``model_dump()`` output.

        Args:
            data: The value to check.

        Returns:
            True if data looks like a serialized WorkspaceObject.
        """
        return isinstance(data, dict) and "id" in data and "location" in data

    @classmethod
    def empty_result(
        cls,
        *,
        id: str,
        workspace_id: str,
        source: str,
        title: str,
        description: str = "Query returned no results",
        query_extent: str | None = None,
        query_time_window: list[str] | None = None,
        query_timestamp: str | None = None,
    ) -> WorkspaceObject:
        """Build a STRUCTURED empty-result object with query context.

        Args:
            id: Object ID (typically tool_call_id).
            workspace_id: Workspace the object belongs to.
            source: Origin identifier.
            title: Human-readable title.
            description: Description (defaults to "Query returned no results").
            query_extent: WKT of the query geometry.
            query_time_window: [start_iso, end_iso] time bounds.
            query_timestamp: ISO 8601 UTC query execution time.

        Returns:
            A WorkspaceObject with EMPTY status and STRUCTURED type.
        """
        spatial = SpatialInfo(query_extent=query_extent) if query_extent else None
        temporal = (
            TemporalInfo(query_time_window=query_time_window)
            if query_time_window
            else None
        )
        dimensions = (
            Dimensions(spatial=spatial, temporal=temporal)
            if spatial or temporal
            else None
        )
        return cls(
            id=id,
            workspace_id=workspace_id,
            title=title,
            description=description,
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            table_format=TableFormat.PARQUET,
            location="",
            status=DatasetStatus.EMPTY,
            size=0,
            dimensions=dimensions,
            provenance=ObjectProvenance(
                source=source,
                query_timestamp=query_timestamp,
            ),
        )


class WorkspaceRef(BaseModel):
    """Reference to a workspace object for downstream consumption.

    Carries enough metadata for agents and machine clients to reason
    about data without extra lookups.  Does NOT carry S3 location —
    that is a transport-layer concern owned by :class:`WorkspaceObject`.
    Computed capability properties mirror :class:`WorkspaceObject`.
    """

    id: str = Field(description="Object identifier")
    title: str | None = Field(default=None, description="Human-readable title")

    structure: DataStructure = Field(
        description="STRUCTURED, UNSTRUCTURED, BLOB",
    )
    mime_type: str = Field(
        description="Content MIME type",
    )

    table_name: str = Field(description="SQL-safe table name for queries")
    table_format: TableFormat | None = Field(
        default=None,
        description="PARQUET or ICEBERG (STRUCTURED only)",
    )
    dimensions: Dimensions | None = Field(
        default=None,
        description=(
            "Dimensional capabilities: tabular, spatial, temporal, "
            "imagery, model, capability (closed set)"
        ),
    )

    annotations: list[Annotation] | None = Field(
        default=None,
        description="Object-level metadata for filtering/faceting",
    )

    size: int | None = Field(
        default=None,
        description="Row count (STRUCTURED) or byte size (BLOB/UNSTRUCTURED)",
    )

    truncated: bool = Field(
        default=False,
        description="True when the result stopped at its per-query row cap, so "
        "it is a slice of a larger answer rather than the whole. Carried on the "
        "result a tool returns; not stored in the catalogue",
    )
    row_cap: int | None = Field(
        default=None,
        description="The per-query row cap the result stopped at; set only "
        "when truncated",
    )

    parent_dataset_ids: list[str] = Field(
        default_factory=list,
        description="IDs of parent datasets",
    )

    # Computed capabilities mirror WorkspaceObject
    @property
    def is_tabular(self) -> bool:
        """Has tabular dimensional capability (declared schema and identity)."""
        return self.dimensions is not None and self.dimensions.tabular is not None

    @property
    def is_spatial(self) -> bool:
        """Has spatial dimensional capability."""
        return self.dimensions is not None and self.dimensions.spatial is not None

    @property
    def is_temporal(self) -> bool:
        """Has temporal dimensional capability."""
        return self.dimensions is not None and self.dimensions.temporal is not None

    @property
    def is_model(self) -> bool:
        """Has model dimensional capability (is a trained ML artifact)."""
        return self.dimensions is not None and self.dimensions.model is not None

    @property
    def is_capability(self) -> bool:
        """Has capability dimensional capability (is a registered MCP tool)."""
        return self.dimensions is not None and self.dimensions.capability is not None

    @property
    def is_queryable(self) -> bool:
        """Can be queried via DuckDB SQL."""
        return self.structure == DataStructure.STRUCTURED

    @property
    def is_managed(self) -> bool:
        """Has Iceberg catalog management."""
        return self.table_format == TableFormat.ICEBERG

    @property
    def is_processable(self) -> bool:
        """Binary content needing a processor."""
        return self.structure == DataStructure.BLOB

    @property
    def context(self) -> str:
        """LLM-readable summary — safe for agent consumption.

        Synthesizes identity, capabilities, schema, dimensions, and
        annotations into a text block.  Excludes internal details
        (S3 location) that belong to the data-transport layer.
        """
        header = f"[{self.id}] {self.title or '(untitled)'}"
        parts: list[str] = []

        if self.is_queryable:
            fmt = f" ({self.table_format.value})" if self.table_format else ""
            parts.append(f"  table: {self.table_name}{fmt}")
        else:
            parts.append(f"  type: {self.structure.value} ({self.mime_type})")

        caps = []
        if self.is_tabular:
            caps.append("tabular")
        if self.is_spatial:
            caps.append("spatial")
        if self.is_temporal:
            caps.append("temporal")
        if self.is_model:
            caps.append("model")
        if self.is_capability:
            caps.append("capability")
        if self.is_queryable:
            caps.append("queryable")
        if self.is_managed:
            caps.append("managed")
        if self.is_processable:
            caps.append("processable")
        if caps:
            parts.append(f"  capabilities: {', '.join(caps)}")

        tabular = self.dimensions.tabular if self.dimensions else None
        if tabular and tabular.columns:
            col_descs = [f"{c['name']}:{c['type']}" for c in tabular.columns]
            parts.append(f"  columns: {', '.join(col_descs)}")
        if tabular and tabular.identity_column:
            parts.append(f"  identity: {tabular.identity_column}")

        if self.dimensions:
            parts.append(f"  dimensions: {self.dimensions.summary}")

        if self.annotations:
            for ann in self.annotations:
                parts.append(f"  {ann.key}: {ann.value}")

        if self.parent_dataset_ids:
            parts.append(f"  derived_from: {', '.join(self.parent_dataset_ids)}")

        return "\n".join([header] + parts)

    @classmethod
    def from_metadata(
        cls,
        *,
        dataset_id: str,
        structure: DataStructure = DataStructure.STRUCTURED,
        mime_type: str = "application/vnd.apache.parquet",
        table_format: TableFormat | None = None,
        title: str | None = None,
        table_name: str | None = None,
        dimensions: Dimensions | None = None,
        annotations: list[Annotation] | None = None,
        parent_dataset_ids: list[str] | None = None,
        size: int | None = None,
    ) -> WorkspaceRef:
        """Create a ref from catalogue metadata.

        Args:
            dataset_id: The object identifier.
            structure: Data structure type.
            mime_type: Content MIME type.
            table_format: Table format (STRUCTURED only).
            title: Human-readable title (used to derive table_name if needed).
            table_name: Explicit table name (derived from title/id if omitted).
            dimensions: Dimensional capabilities (tabular, spatial,
                temporal, imagery, model, capability).
            annotations: Object-level metadata annotations.
            parent_dataset_ids: Parent dataset IDs.
            size: Row count (STRUCTURED) or byte size (BLOB/UNSTRUCTURED).
                Carried for the same reason :attr:`WorkspaceObject.ref` carries
                it — a consumer sizing a download should not need a second
                lookup to learn how big the object is.

        Returns:
            A fully-populated WorkspaceRef.
        """
        resolved_table_name = table_name or (
            _title_to_table_name(title) if title else _title_to_table_name(dataset_id)
        )
        return cls(
            id=dataset_id,
            title=title,
            structure=structure,
            mime_type=mime_type,
            table_format=table_format,
            table_name=resolved_table_name,
            dimensions=dimensions,
            annotations=annotations,
            parent_dataset_ids=parent_dataset_ids or [],
            size=size,
        )


# Re-export supporting models so existing imports from this module still work.
__all__ = [
    "Annotation",
    "DimensionInfo",
    "Dimensions",
    "ObjectProvenance",
    "SpatialInfo",
    "TemporalInfo",
    "WorkspaceObject",
    "WorkspaceRef",
]
