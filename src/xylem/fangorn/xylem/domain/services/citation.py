"""What makes an extracted block citable, and the citation built from it.

Pure rules over one chunk-dataset row, with no I/O: the use case reads rows and
titles, this decides whether a row can be drawn on a page and what the citation
looks like. Geometry here is the only geometry a citation ever carries.
"""

from __future__ import annotations

from fangorn.heartwood.models import (
    CHUNK_BBOX_COLUMNS,
    CHUNK_BLOCK_TYPE_COLUMN,
    CHUNK_DOCUMENT_ID_COLUMN,
    CHUNK_IDENTITY_COLUMN,
    CHUNK_PAGE_COLUMN,
    CHUNK_TEXT_COLUMN,
    BoundingBox,
    ResolvedCitation,
)


def citation_for_block(
    dataset_id: str,
    row: dict,
    titles: dict[str, str | None],
    *,
    max_text_chars: int,
) -> ResolvedCitation | str:
    """Build the citation for one chunk row, or say why it cannot be cited.

    Args:
        dataset_id: The extraction dataset the row was read from
        row: A chunk row keyed by column name (``fangorn.heartwood.models.CHUNK_COLUMNS``)
        titles: Source-document titles by document id; an id mapping to ``None``
            or absent from the mapping is a source that is unavailable
        max_text_chars: Longest block text kept on the citation

    Returns:
        The resolved citation, or the agent-facing reason the block is not
        citable (it is reported back as a rejection, not raised).
    """
    document_id = row.get(CHUNK_DOCUMENT_ID_COLUMN)
    if not document_id:
        return "the block records no source document, so there is nothing to open."
    page = row.get(CHUNK_PAGE_COLUMN)
    if page is None or page < 1:
        return "the block has no page number."
    edges = [row.get(c) for c in CHUNK_BBOX_COLUMNS]
    if any(v is None for v in edges):
        return "the block has no bounding box (not a region of a page)."

    # Extraction can overshoot the page edge by a hair; the overlay is a 0-1
    # ratio of the page, so clamp rather than draw outside it.
    left = min(max(float(edges[0]), 0.0), 1.0)
    top = min(max(float(edges[1]), 0.0), 1.0)
    width = min(max(float(edges[2]), 0.0), 1.0 - left)
    height = min(max(float(edges[3]), 0.0), 1.0 - top)
    if width <= 0 or height <= 0:
        return "the block's bounding box is empty."

    text = row.get(CHUNK_TEXT_COLUMN)
    if text and len(text) > max_text_chars:
        text = text[: max_text_chars - 1] + "…"
    return ResolvedCitation(
        dataset_id=dataset_id,
        block_id=row[CHUNK_IDENTITY_COLUMN],
        document_id=document_id,
        document_title=titles.get(document_id),
        block_type=row.get(CHUNK_BLOCK_TYPE_COLUMN),
        page=int(page),
        bbox=BoundingBox(left=left, top=top, width=width, height=height),
        text=text,
    )
