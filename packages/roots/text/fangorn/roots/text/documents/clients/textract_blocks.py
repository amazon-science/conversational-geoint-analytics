"""Parse Textract Block trees into the platform's flat block records.

Textract returns a list of ``Block`` dicts (PAGE, LINE, WORD, TABLE, CELL,
KEY_VALUE_SET, ...) with nested geometry and relationship structures. The
persisted dataset needs one flat row per block, so downstream SQL can filter
by ``block_type`` / ``page`` and join on ``block_id``.

This module and ``textract_chunks`` are the only places that read Textract's
wire format. What leaves them is :class:`ExtractedTextBlockRecord`, with the
text of structural blocks (layout paragraphs, tables, form fields) already
assembled from their children — a row cannot see the rest of the list, so that
pass happens here. Another extraction backend only has to produce the same
records.
"""

from __future__ import annotations

from fangorn.roots.text.documents.clients.textract_chunks import assemble_text
from fangorn.roots.text.documents.models import ExtractedTextBlockRecord

__all__ = ["block_to_record", "blocks_to_records"]


def blocks_to_records(
    blocks: list[dict], *, document_id: str | None = None
) -> list[ExtractedTextBlockRecord]:
    """Flatten Textract ``Block`` dicts into one record per block.

    Args:
        blocks: Raw ``Blocks`` entries from a Textract response.
        document_id: Id of the workspace document the blocks were extracted
            from, written on every row. ``None`` when the caller has no
            workspace document (a job started elsewhere).

    Returns:
        One :class:`ExtractedTextBlockRecord` per block, in input order.
        Callers that need dicts (the DataFrame boundary) call
        ``model_dump()``; callers that need a field read it as an attribute,
        so a renamed column fails at import rather than at persist time.
    """
    assembled = assemble_text(blocks)
    return [
        block_to_record(
            block,
            document_id=document_id,
            text=assembled.get(block.get("Id") or ""),
        )
        for block in blocks
    ]


def block_to_record(
    block: dict,
    *,
    document_id: str | None = None,
    text: str | None = None,
) -> ExtractedTextBlockRecord:
    """Parse one raw Textract ``Block`` dict into a flat record.

    Every field is optional because Textract populates them per block
    type — a WORD has no RowIndex, a PAGE has no Text — and a missing
    value must land as NULL in the column rather than fail the row.

    Args:
        block: One entry from a Textract response's ``Blocks`` list.
        document_id: Workspace document the block was extracted from.
        text: Text assembled from the block's children. Used only when the
            block has no ``Text`` of its own.

    Returns:
        The flattened record.
    """
    bbox = (block.get("Geometry") or {}).get("BoundingBox") or {}
    entity_types = block.get("EntityTypes") or []
    return ExtractedTextBlockRecord(
        block_id=block.get("Id"),
        block_type=block.get("BlockType"),
        document_id=document_id,
        page=block.get("Page"),
        text=block.get("Text") if block.get("Text") is not None else text,
        confidence=block.get("Confidence"),
        entity_types=",".join(entity_types) if entity_types else None,
        row_index=block.get("RowIndex"),
        column_index=block.get("ColumnIndex"),
        selection_status=block.get("SelectionStatus"),
        # Page-relative ratios, not geographic coordinates — deliberately
        # NOT a geometry column.
        bbox_left=bbox.get("Left"),
        bbox_top=bbox.get("Top"),
        bbox_width=bbox.get("Width"),
        bbox_height=bbox.get("Height"),
        child_ids=_child_ids(block),
    )


def _child_ids(block: dict) -> str | None:
    """Comma-joined ids of the block's CHILD relationships, if any."""
    for rel in block.get("Relationships") or []:
        if rel.get("Type") == "CHILD":
            ids = rel.get("Ids") or []
            return ",".join(ids) if ids else None
    return None
