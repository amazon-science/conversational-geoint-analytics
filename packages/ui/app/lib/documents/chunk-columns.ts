/**
 * The names an extracted-text ("chunk") dataset uses, and the transformation
 * that marks a document extraction.
 *
 * Mirrors `fangorn.heartwood.models.document` (CHUNK_* and TEXT_EXTRACTION_TRANSFORMATION),
 * which Xylem's `ResolveCitations` reads. They are declared once here so no UI
 * code spells a column as a string literal; `packages/tests/architecture/
 * test_ui_chunk_columns.py` fails when this file and heartwood disagree, and a
 * Roots test pins heartwood's names to the persisted record, so a rename fails
 * a test instead of silently hiding the "Open Artifact" action.
 */

/** Column holding a block's id: unique per row. */
export const CHUNK_IDENTITY_COLUMN = "block_id";
export const CHUNK_BLOCK_TYPE_COLUMN = "block_type";
/** Column naming the workspace document a block was extracted from. */
export const CHUNK_DOCUMENT_ID_COLUMN = "document_id";
export const CHUNK_PAGE_COLUMN = "page";
export const CHUNK_TEXT_COLUMN = "text";
/** A block's page-relative region: left, top, width, height (0-1 ratios). */
export const CHUNK_BBOX_COLUMNS = [
  "bbox_left",
  "bbox_top",
  "bbox_width",
  "bbox_height",
] as const;

/** `provenance.transformation` of a dataset a document-extraction tool wrote. */
export const TEXT_EXTRACTION_TRANSFORMATION = "textract_analysis";

/**
 * How many derivation steps `ResolveCitations` follows from a dataset to find
 * the extraction behind it (`max_citation_lineage_depth`, default 4 in
 * `fangorn.heartwood.models.xylem`). The count stops AT the extraction.
 */
export const CITATION_LINEAGE_DEPTH = 4;

/**
 * The lineage depth to ask for when looking for an extraction AND its document.
 *
 * One lineage depth unit is one derivation step (dataset -> invocation ->
 * dataset). The extraction can be `CITATION_LINEAGE_DEPTH` steps away and still
 * be cited, but the document is the BLOB its producing invocation read: one more
 * step. Asking for only `CITATION_LINEAGE_DEPTH` would find a table's extraction
 * at the limit yet not its document, so a table Xylem accepts for citation would
 * get no "Open Artifact".
 */
export const EXTRACTION_LINEAGE_DEPTH = 5;

