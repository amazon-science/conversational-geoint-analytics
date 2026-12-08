"""The platform's own record shape for an extracted-text block.

The extraction backend's wire format is parsed inside the client adapter
(``fangorn.roots.text.documents.clients``), which returns this model. Nothing past that
seam sees a backend dict: the persist helper counts on these fields and
declares the identity column, and only at the frame boundary does a record
become a dict again via ``model_dump()``. Same path ``GeocodeResult`` takes in
``fangorn.roots.geospatial.location``.

The point is that a renamed field breaks at import rather than at persist
time, and that another backend (Bedrock, self-hosted OCR) only has to produce
these records. The 15 columns of the persisted dataset are defined here, once. The few that
a citation reads are also named in ``fangorn.heartwood.models.document``
(``CHUNK_COLUMNS``), because Xylem cannot import Roots; a test pins them to this
class.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from fangorn.heartwood.models import CHUNK_IDENTITY_COLUMN


class ExtractedTextBlockRecord(BaseModel):
    """One flat row per extracted-text block, as persisted.

    Field names are the persisted column names, so this class *is* the
    dataset schema documented in
    ``docs/architecture/components/roots.md``.
    """

    block_id: str | None = Field(
        default=None,
        description=(
            "Per-block id from the extraction backend — unique per row by the "
            "upstream contract, which is why it is the declared identity column."
        ),
    )
    block_type: str | None = Field(
        default=None,
        description="PAGE / LINE / WORD / TABLE / CELL / KEY_VALUE_SET / ...",
    )
    document_id: str | None = Field(
        default=None,
        description=(
            "Id of the workspace document this block was extracted from. On "
            "every row so a query over several chunk datasets can group and "
            "filter by document without joining lineage. NULL when the "
            "extraction did not start from a workspace document."
        ),
    )
    page: int | None = Field(default=None, description="1-based page number")
    text: str | None = Field(
        default=None,
        description=(
            "Readable text. LINE and WORD carry the extracted text. "
            "LAYOUT_*, TABLE, CELL and KEY_VALUE_SET rows carry text assembled "
            "from their children: paragraphs joined, tables one row per line "
            "with ' | ' between cells, form fields as 'key: value'. PAGE and "
            "blocks with no text are NULL."
        ),
    )
    confidence: float | None = Field(
        default=None, description="Extraction confidence, 0-100"
    )
    entity_types: str | None = Field(
        default=None,
        description=(
            "KEY_VALUE_SET roles (KEY/VALUE), comma-joined so the column stays scalar."
        ),
    )
    row_index: int | None = Field(
        default=None, description="Table row index (CELL blocks only)"
    )
    column_index: int | None = Field(
        default=None, description="Table column index (CELL blocks only)"
    )
    selection_status: str | None = Field(
        default=None,
        description="SELECTED / NOT_SELECTED (SELECTION_ELEMENT blocks)",
    )
    bbox_left: float | None = Field(
        default=None, description="Page-relative left edge, 0-1 ratio"
    )
    bbox_top: float | None = Field(
        default=None, description="Page-relative top edge, 0-1 ratio"
    )
    bbox_width: float | None = Field(
        default=None, description="Page-relative width, 0-1 ratio"
    )
    bbox_height: float | None = Field(
        default=None, description="Page-relative height, 0-1 ratio"
    )
    child_ids: str | None = Field(
        default=None,
        description=(
            "Ids of CHILD relationships, comma-joined, so table and form "
            "structure can be reassembled in SQL without the raw JSON."
        ),
    )


# The identity column, named once. Referenced by the persist helper instead of
# a bare "block_id" string literal at the call site; a test asserts it is a
# real field of the model, so a rename cannot leave it dangling.
BLOCK_IDENTITY_COLUMN = CHUNK_IDENTITY_COLUMN
