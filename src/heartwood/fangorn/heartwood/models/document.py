"""Document region models."""

from pydantic import BaseModel, Field

TEXT_EXTRACTION_TRANSFORMATION = "textract_analysis"
"""``provenance.transformation`` of a dataset a document-extraction tool wrote.

Declared by the extraction tool when it persists its output. Xylem's
``ResolveCitations`` trusts a citation only if it traces back to a dataset
carrying it, which relies on only platform-admin-registered servers being able
to declare provenance (see ``fangorn.xylem.application.use_cases.citations``).
"""


VIEWABLE_DOCUMENT_MIME_TYPES = frozenset({"application/pdf", "image/png", "image/jpeg"})
"""MIME types the artifacts viewport can render from the original bytes.

Xylem's ``open_document`` UI action accepts exactly these. TIFF is deliberately
absent: Textract reads it, but browsers cannot display it. The UI keeps a copy
(``DOCUMENT_MIME_TYPES`` in ``packages/ui/app/lib/utils/artifact-mime.ts``) since
it cannot import Python; ``packages/tests/architecture/test_ui_chunk_columns.py``
fails when the two differ, so Xylem cannot accept a file the viewer can't render
or reject one it can.
"""


CHUNK_IDENTITY_COLUMN = "block_id"
"""Column holding a block's id: unique per row, so the dataset's identity column."""

CHUNK_BLOCK_TYPE_COLUMN = "block_type"
CHUNK_DOCUMENT_ID_COLUMN = "document_id"
"""Column naming the workspace document a block was extracted from."""
CHUNK_PAGE_COLUMN = "page"
CHUNK_TEXT_COLUMN = "text"
CHUNK_BBOX_COLUMNS = ("bbox_left", "bbox_top", "bbox_width", "bbox_height")
"""A block's page-relative region: left, top, width, height (0-1 ratios)."""

CHUNK_COLUMNS = (
    CHUNK_IDENTITY_COLUMN,
    CHUNK_BLOCK_TYPE_COLUMN,
    CHUNK_DOCUMENT_ID_COLUMN,
    CHUNK_PAGE_COLUMN,
    CHUNK_TEXT_COLUMN,
    *CHUNK_BBOX_COLUMNS,
)
"""The columns of an extraction dataset that a citation reads.

A subset of the persisted schema, which Roots owns
(``fangorn.roots.text.documents.models.blocks.ExtractedTextBlockRecord``). Xylem cannot
import Roots, so the names are defined here, once, and Xylem refers to them by
constant rather than by string literal. A Roots test asserts every one is a field
of that record, so a rename fails there rather than at citation time.
"""

CHUNK_REQUIRED_COLUMNS = frozenset(CHUNK_COLUMNS) - {
    CHUNK_BLOCK_TYPE_COLUMN,
    CHUNK_TEXT_COLUMN,
}
"""Columns without which a block cannot be cited (id, source, page, and region)."""


class BoundingBox(BaseModel):
    """Page-relative rectangle, as 0-1 ratios of the page.

    Matches Textract's ``Geometry.BoundingBox``, so it scales to any rendered
    page size without a transform.
    """

    left: float = Field(description="Left edge, 0-1 ratio of page width")
    top: float = Field(description="Top edge, 0-1 ratio of page height")
    width: float = Field(description="Width, 0-1 ratio of page width")
    height: float = Field(description="Height, 0-1 ratio of page height")


class ResolvedCitation(BaseModel):
    """One cited block, with the geometry read from its chunk-dataset row."""

    dataset_id: str = Field(description="Chunk dataset holding the block")
    block_id: str = Field(description="Id of the block within the chunk dataset")
    document_id: str = Field(description="Workspace document the block came from")
    document_title: str | None = Field(
        default=None,
        description="Title of the source document; None when it is unavailable",
    )
    block_type: str | None = Field(default=None, description="LAYOUT_TEXT, TABLE, ...")
    page: int = Field(description="1-based page of the original document")
    bbox: BoundingBox = Field(description="Region of `page` the block covers")
    text: str | None = Field(default=None, description="The block's extracted text")


class RejectedCitation(BaseModel):
    """One requested block id that could not be cited, and why."""

    block_id: str
    reason: str


class CitationResolution(BaseModel):
    """Result of validating block ids against a chunk dataset."""

    citations: list[ResolvedCitation] = Field(default_factory=list)
    rejected: list[RejectedCitation] = Field(default_factory=list)
