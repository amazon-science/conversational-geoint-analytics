"""Validation of the ``open_document`` UI action.

The agent asks to show an uploaded file with extracted-text blocks outlined. The
rules about what counts as a viewable document, and what a table must carry to
place blocks on a page, are domain rules, so they live here and the MCP handler
stays a thin transport: it parses the batch and reports what this returns.

Block ids are never read here: the browser looks each block's page and bounding
box up in the table's rows, so the agent supplies a handle and ids from a query
it ran, never geometry.
"""

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import (
    CHUNK_BBOX_COLUMNS,
    CHUNK_IDENTITY_COLUMN,
    CHUNK_PAGE_COLUMN,
    TEXT_EXTRACTION_TRANSFORMATION,
    VIEWABLE_DOCUMENT_MIME_TYPES,
)
from fangorn.heartwood.utils.context import RequestContext
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.domain.services import ObjectCatalogueService

OPEN_DOCUMENT_ACTION = "open_document"


async def validate_open_document(
    datastore: ObjectCatalogueService,
    request_context: RequestContext,
    item: dict,
) -> str | None:
    """Validate an ``open_document`` action against workspace metadata.

    The document must be a BLOB the viewer can render (PDF, PNG or JPEG). Any
    table named must exist, be tabular, and carry ``block_id``, ``page`` and the
    ``bbox_*`` columns, so a spatial layer or a summary table is refused; an
    extraction that records a different document as its parent is refused too.
    Block ids are not read here: the browser looks up each block's page and
    bounding box from the table's rows, so the model never supplies geometry.

    Args:
        datastore: Catalogue service used for the metadata lookups
        request_context: Authenticated request context (workspace scoping)
        item: The raw action object from the request

    Returns:
        None when the action is acceptable, otherwise a rejection reason the
        agent can use to correct its response.
    """
    document_id = item.get("document_id")
    if not isinstance(document_id, str) or not document_id:
        return (
            "'open_document' requires a 'document_id' parameter (the id of an "
            "uploaded PDF/PNG/JPEG workspace object)."
        )

    page = item.get("page")
    if page is not None and (
        isinstance(page, bool) or not isinstance(page, int) or page < 1
    ):
        return f"'page' must be a positive integer (1-based), got {page!r}."

    dataset_id = item.get("dataset_id")
    block_ids = item.get("block_ids")
    if dataset_id is not None and (not isinstance(dataset_id, str) or not dataset_id):
        return "'dataset_id' must be the id of an extracted-text table."
    if block_ids is not None:
        if dataset_id is None:
            return (
                "'block_ids' needs 'dataset_id': the extracted-text table the "
                "blocks belong to."
            )
        if not isinstance(block_ids, list) or not all(
            isinstance(b, str) and b for b in block_ids
        ):
            return "'block_ids' must be a list of block_id strings."

    workspace_id = request_context.workspace_id

    async def lookup(object_id: str):
        try:
            meta = await datastore.get_meta_hydrated(workspace_id, object_id)
        except Exception as e:
            logger.warning(f"UIAction metadata lookup failed for {object_id}: {e}")
            return None, (
                f"failed to verify '{object_id}': {e}. The action was not requested."
            )
        return meta, None

    document, failure = await lookup(document_id)
    if failure:
        return failure
    if document is None:
        return (
            f"document '{document_id}' was not found in the workspace. Use "
            "ListWorkspaceDatasets to find the uploaded file."
        )
    title = document.title or document_id
    if document.structure != DataStructure.BLOB:
        return (
            f"'{document_id}' ({title}) is not an uploaded file, so it cannot "
            "be shown as a document. Pass the original PDF/PNG/JPEG, not the "
            "extracted-text table."
        )
    if document.mime_type not in VIEWABLE_DOCUMENT_MIME_TYPES:
        return (
            f"'{document_id}' ({title}) is {document.mime_type or 'of unknown type'}"
            ", which the viewer cannot render. Only PDF, PNG and JPEG can be "
            "shown."
        )

    if dataset_id is not None:
        table, failure = await lookup(dataset_id)
        if failure:
            return failure
        if table is None:
            return (
                f"extracted-text table '{dataset_id}' was not found in the workspace."
            )
        return _table_cannot_outline_blocks(table, dataset_id, document_id)
    return None


# What a table needs for the viewer to outline its blocks: an id to name them by,
# the page, and the page-relative region. The browser applies the same test
# (``hasBlockGeometry`` in the UI). ``document_id`` is deliberately not required:
# a query that dropped it is still drawable.
_OUTLINE_COLUMNS = (CHUNK_IDENTITY_COLUMN, CHUNK_PAGE_COLUMN, *CHUNK_BBOX_COLUMNS)


def _table_cannot_outline_blocks(
    table: WorkspaceObjectMeta, dataset_id: str, document_id: str
) -> str | None:
    """Why ``table`` cannot supply boxes for ``document_id``, or None if it can.

    Everything here reads metadata already in hand, so it costs no query. A
    table that passes may still not contain the block ids the caller names; the
    browser ignores unknown ids, which is the expensive case to catch. The wrong
    table is the cheap one, and accepting it would outline nothing while telling
    the agent the document was shown.

    Args:
        table: The hydrated metadata of the table the caller named
        dataset_id: Its id, for the message
        document_id: The document the boxes are to be drawn on

    Returns:
        A rejection reason the agent can act on, or None when the table fits.
    """
    title = table.title or dataset_id
    if table.structure != DataStructure.STRUCTURED:
        return (
            f"'{dataset_id}' ({title}) is not a table, so it has no blocks to "
            "outline. Pass the extracted-text table that AnalyzeDocument wrote "
            f"for this document, or a query over it that kept {_columns_hint()}."
        )
    tabular = table.dimensions.tabular if table.dimensions else None
    if tabular is None:
        # Tables the platform produces (extractions, query results, saved
        # datasets) record their column schema when they are persisted. One
        # registered without it cannot be checked, so it is refused rather than
        # guessed at; the reason says so instead of calling it "not a table".
        return (
            f"table '{dataset_id}' ({title}) has no recorded column schema, so "
            f"Xylem cannot tell that it holds {_columns_hint()}. Pass the "
            "extracted-text table that AnalyzeDocument wrote for this document, "
            "or a query over it."
        )
    present = {column["name"] for column in tabular.columns}
    missing = [name for name in _OUTLINE_COLUMNS if name not in present]
    if missing:
        return (
            f"table '{dataset_id}' ({title}) has no {', '.join(missing)} column, "
            "so it cannot place blocks on a page. Pass the extracted-text table "
            "that AnalyzeDocument wrote (or a query over it that kept "
            f"{_columns_hint()}), not a summary, a spatial layer or another "
            "kind of table."
        )
    # An extraction records the document it read as its parent. When that is
    # known and is a different document, the boxes belong to another page.
    if (
        table.transformation == TEXT_EXTRACTION_TRANSFORMATION
        and table.parent_dataset_ids
        and document_id not in table.parent_dataset_ids
    ):
        return (
            f"table '{dataset_id}' ({title}) is the extraction of a different "
            f"document, not '{document_id}', so its blocks would not be on this "
            "document. Pass the extraction made from this document."
        )
    return None


def _columns_hint() -> str:
    """The column names a usable table must keep, for a rejection message."""
    return ", ".join(_OUTLINE_COLUMNS)
