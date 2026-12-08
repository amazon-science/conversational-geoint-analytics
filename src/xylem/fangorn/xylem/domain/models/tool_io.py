"""Tool invocation boundary contracts.

Typed DTOs for the two edges of a gateway tool call:

- ``ResolvedDatasetReference`` — the *input* edge. A dataset ID in the
  caller's arguments is resolved to the full reference a roots tool needs
  (location, table, dimensions, columns) before invocation. Roots tools
  never call back to xylem for metadata; the gateway provides everything
  upfront.
- ``ToolResultPersistence`` — the *output* edge. When a tool result is
  persisted to the catalogue, this captures what was stored: the datastore
  reference, the artifact projection for entmoot, the compact summary that
  replaces the raw payload, and the lineage parents.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.models import cap_note
from fangorn.xylem.domain.models.dataset import WorkspaceObjectMeta

_DEFAULT_MIME_TYPE = "application/vnd.apache.parquet"


class ResolvedDatasetReference(BaseModel):
    """A dataset reference resolved to everything a roots tool needs.

    Built from catalogue metadata and injected into tool arguments in place
    of a bare dataset ID. Serialize with :meth:`as_tool_input` to get the
    wire dict a roots tool deserializes into a ``WorkspaceObject``.
    """

    id: str = Field(description="Dataset ID")
    workspace_id: str = Field(description="Owning workspace")
    location: str = Field(description="Storage location (S3 URI)")
    table_name: str = Field(description="Query-safe table name")
    title: str = Field(description="Human-readable title")
    structure: str = Field(
        default=DataStructure.STRUCTURED.value,
        description="Data structure (structured/unstructured/blob)",
    )
    mime_type: str = Field(
        default=_DEFAULT_MIME_TYPE,
        description="Content mime type",
    )
    table_format: str | None = Field(
        default=None, description="Table format (parquet/iceberg)"
    )
    dimensions: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Serialized dimensional capabilities — the column schema and "
            "identity travel inside dimensions.tabular"
        ),
    )

    @classmethod
    def from_meta(
        cls,
        meta: WorkspaceObjectMeta,
        workspace_id: str,
    ) -> ResolvedDatasetReference:
        """Build a reference from catalogue metadata.

        The caller is responsible for ensuring ``meta.location`` is set;
        a reference without a location cannot be used by a roots tool.
        """
        dimensions = meta.dimensions.model_dump() if meta.dimensions else None
        return cls(
            id=meta.id,
            workspace_id=workspace_id,
            location=meta.location,
            table_name=meta.table_name or meta.title or meta.id,
            title=meta.title or meta.id,
            structure=(meta.structure or DataStructure.STRUCTURED).value,
            mime_type=meta.mime_type or _DEFAULT_MIME_TYPE,
            table_format=meta.table_format.value if meta.table_format else None,
            dimensions=dimensions,
        )

    def as_tool_input(self) -> dict[str, Any]:
        """Serialize to the wire dict injected into tool arguments.

        Optional fields are omitted when unset so the shape matches what
        roots tools expect (no null padding).
        """
        return self.model_dump(mode="json", exclude_none=True)


class ToolResultPersistence(BaseModel):
    """The outcome of persisting a tool result to the catalogue.

    Returned when a result contains dataset or document content worth
    storing. The invocation flow uses it to enrich the tool response
    (``datastore_ref``, ``artifact``, compact ``result_summary``) and to
    record lineage (``declared_parents``).
    """

    datastore_ref: str = Field(description="ID of the persisted object")
    declared_parents: list[str] = Field(
        default_factory=list,
        description="Parent dataset IDs for lineage (declared by the output "
        "or inferred from arguments)",
    )
    artifact: dict[str, Any] | None = Field(
        default=None,
        description="Typed projection emitted to entmoot for UI rendering",
    )
    result_summary: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Compact MCP content replacing the raw payload sent to the LLM",
    )
    preview: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Bounded preview blocks from the tool's own output (e.g. a "
        "few sample rows) kept alongside the summary so the LLM can act on the "
        "result without a follow-up read. Never the full payload.",
    )


# How the agent gets rows out of a persisted dataset. Named in the receipt so it
# has a concrete next action rather than inferring one. This is a QUERY, not a
# read-back: RunSQLQuery returns its result rows inline (the code-native SDK
# frames them into a DataFrame), so pointing at a separate row-fetch verb would
# teach the extra round-trip the inline path exists to remove.
_DATASET_READ_TOOL = "RunSQLQuery"


class DatasetReceipt(BaseModel):
    """Typed projection of a persisted object into receipt fields.

    The receipt the LLM sees is built from these fields alone — never from
    the raw tool payload. Both persistence paths (structured dataset,
    document) project their canonical typed object into this single shape,
    so the receipt is uniform across tools instead of reflecting whichever
    keys a particular tool's output happened to carry.
    """

    dataset_id: str = Field(description="Persisted object ID")
    title: str | None = Field(default=None, description="Human-readable title")
    type_label: str | None = Field(
        default=None, description="What was stored, e.g. 'structured' or a mime type"
    )
    size: int | None = Field(
        default=None, description="Row count (structured) or byte size (document)"
    )
    extent: list[float] | None = Field(
        default=None, description="Spatial bbox [minLon, minLat, maxLon, maxLat]"
    )
    fields: list[str] | None = Field(
        default=None, description="Column names, for a structured dataset"
    )
    is_binary: bool = Field(
        default=False,
        description=(
            "Whether the persisted object is an opaque BLOB. Binary objects have "
            "no rows to read, so ``size`` is a byte count and the receipt must not "
            "advertise a tabular read as the next action."
        ),
    )
    is_document: bool = Field(
        default=False,
        description=(
            "Whether the persisted object is UNSTRUCTURED text (a report, an SVG "
            "map). Like a BLOB its ``size`` is a byte count and it has no rows, "
            "but unlike a BLOB its content is directly readable — so the receipt "
            "advertises reading the content rather than a processor tool."
        ),
    )
    location: str | None = Field(
        default=None,
        description="Storage location (S3 URI), surfaced for binary objects so a "
        "processor tool has something concrete to consume",
    )
    truncated: bool = Field(
        default=False,
        description="The result stopped at its per-query row cap, so it is a "
        "slice of a larger answer",
    )
    row_cap: int | None = Field(
        default=None, description="The row cap the result stopped at, when truncated"
    )

    @classmethod
    def from_workspace_object(cls, obj: Any) -> DatasetReceipt:
        """Project a canonical ``WorkspaceObject`` into receipt fields.

        Reads only typed attributes; no dict access. Spatial extent and
        column names are pulled from the typed dimension/schema containers
        when present.
        """
        spatial = obj.dimensions.spatial if obj.dimensions else None
        tabular = obj.dimensions.tabular if obj.dimensions else None
        is_binary = obj.structure == DataStructure.BLOB
        is_document = obj.structure == DataStructure.UNSTRUCTURED
        return cls(
            dataset_id=obj.id,
            title=obj.title,
            # Neither a BLOB's nor a document's structure enum says what the
            # bytes are; the mime type is what tells the agent whether it can
            # use the content, so lead with that for both.
            type_label=(
                f"binary ({obj.mime_type})"
                if is_binary and obj.mime_type
                else f"document ({obj.mime_type})"
                if is_document and obj.mime_type
                else obj.structure.value
            ),
            size=obj.size,
            extent=spatial.extent if spatial else None,
            fields=(
                [c["name"] for c in tabular.columns]
                if tabular and tabular.columns
                else None
            ),
            is_binary=is_binary,
            is_document=is_document,
            location=obj.location if is_binary else None,
            truncated=obj.truncated,
            row_cap=obj.row_cap,
        )


def build_dataset_summary(receipt: DatasetReceipt) -> list[dict[str, Any]]:
    """Render the compact, self-describing dataset receipt sent to the LLM.

    Returns a single MCP text-content block. Kept well under the context
    budget — never the raw payload, only the shape of what was stored plus
    the concrete next action to read it. The wording is deliberate: it tells
    the agent the result was computed and persisted (so it is real, not
    pending) and how to read the rows, so the agent treats the id as a handle
    rather than mistaking the receipt for the answer.

    Only a STRUCTURED result gets the tabular wording, because ``is_queryable``
    is False for anything else — advertising a row count and a SQL read for a
    non-table sends the agent to run a query that cannot work:

    - **BLOB** — ``size`` is a byte count and the bytes are opaque (the REST
      content routes refuse it with a 415). Reports bytes, names its storage
      location, and states that a processor tool is the next action.
    - **UNSTRUCTURED** — ``size`` is also a byte count, but the content IS
      directly readable, so it reports bytes and points at reading the content.
      Without this branch a saved report or a rendered SVG map came back as
      "records: 373 … query this id with RunSQLQuery", which is wrong twice
      over: 373 is bytes, and there is no table to query.
    """
    parts = [
        f"Result persisted as dataset '{receipt.title or receipt.dataset_id}'.",
        f"  id: {receipt.dataset_id}",
    ]
    if receipt.type_label:
        parts.append(f"  type: {receipt.type_label}")
    if receipt.size is not None:
        label = "bytes" if receipt.is_binary or receipt.is_document else "records"
        parts.append(f"  {label}: {receipt.size}")
    if receipt.truncated:
        parts.append(f"  {cap_note(receipt.row_cap)}")
    if receipt.extent:
        e = receipt.extent
        parts.append(f"  extent: [{e[0]:.4f}, {e[1]:.4f}, {e[2]:.4f}, {e[3]:.4f}]")
    if receipt.fields:
        parts.append(f"  fields: {', '.join(receipt.fields)}")
    if receipt.is_binary:
        if receipt.location:
            parts.append(f"  location: {receipt.location}")
        parts.append(
            "  This is opaque binary content, not a table: it has no rows and "
            f"cannot be queried with {_DATASET_READ_TOOL}. Pass this id to a "
            "processing tool that accepts this content type to turn it into "
            "analyzable data."
        )
    elif receipt.is_document:
        parts.append(
            "  This is a document, not a table: it has no rows and cannot be "
            f"queried with {_DATASET_READ_TOOL}. Read its content by id if you "
            "need the text."
        )
    else:
        parts.append(
            f"  To work with the rows, query this id with {_DATASET_READ_TOOL} "
            "(a preview of the result may already be shown above)."
        )

    return [{"type": "text", "text": "\n".join(parts)}]


__all__ = [
    "DatasetReceipt",
    "ResolvedDatasetReference",
    "ToolResultPersistence",
    "build_dataset_summary",
]
