"""Tests for the pure text-analysis service logic (no MCP plumbing)."""

from fangorn.heartwood.models import CHUNK_COLUMNS, CHUNK_REQUIRED_COLUMNS
from fangorn.roots.text.documents.models import (
    BLOCK_IDENTITY_COLUMN,
    ExtractedTextBlockRecord,
)
from fangorn.roots.text.documents.services import SUPPORTED_MIME_TYPES

# ============================================================================
# Supported document types
# ============================================================================


class TestSupportedMimeTypes:
    """Textract's async API accepts exactly these S3 document formats."""

    def test_supported_set(self):
        assert SUPPORTED_MIME_TYPES == {
            "application/pdf",
            "image/jpeg",
            "image/png",
            "image/tiff",
        }


# ============================================================================
# The record model — the single definition of the persisted schema
# ============================================================================


class TestExtractedTextBlockRecord:
    """The model is the schema, so these guard the column contract."""

    def test_identity_column_is_a_real_field(self):
        """BLOCK_IDENTITY_COLUMN must name a field that exists.

        This is the check that makes the constant worth having. Renaming
        `block_id` on the model without updating the constant used to be a
        silent break at persist time — Xylem would reject an identity column
        the frame does not contain. Now it fails here.
        """
        assert BLOCK_IDENTITY_COLUMN in ExtractedTextBlockRecord.model_fields

    def test_citation_columns_are_real_fields(self):
        """Xylem's ResolveCitations reads these columns by name.

        Xylem cannot import Roots, so the names live in heartwood
        (`CHUNK_COLUMNS`). Renaming one on the record without updating that
        tuple would otherwise surface only when a citation is attempted, as a
        refusal that blames the dataset. Now it fails here.
        """
        assert set(CHUNK_COLUMNS) <= set(ExtractedTextBlockRecord.model_fields)
        assert CHUNK_REQUIRED_COLUMNS <= set(CHUNK_COLUMNS)
        assert BLOCK_IDENTITY_COLUMN == CHUNK_COLUMNS[0]

    def test_schema_is_the_documented_fifteen_columns(self):
        """The persisted column set, pinned.

        docs/architecture/components/roots.md describes these columns to
        analysts, and downstream SQL joins on them. Adding or renaming one is
        a schema change for every consumer, so it should not pass unnoticed.
        """
        assert set(ExtractedTextBlockRecord.model_fields) == {
            "block_id",
            "block_type",
            "document_id",
            "page",
            "text",
            "confidence",
            "entity_types",
            "row_index",
            "column_index",
            "selection_status",
            "bbox_left",
            "bbox_top",
            "bbox_width",
            "bbox_height",
            "child_ids",
        }
