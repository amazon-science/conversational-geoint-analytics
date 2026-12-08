"""Assemble readable text for Textract's structural blocks.

Textract puts text only on LINE and WORD blocks. Everything above them (the
LAYOUT_* paragraphs, TABLE, CELL, KEY_VALUE_SET) is a tree of ``CHILD`` ids
with no text of its own, so a row for one of them is empty until the tree is
walked. Those blocks are the *chunks*: a paragraph, a table, or a form field,
each with one bounding box. This module walks the trees so that each chunk row
carries the text a person or an agent would read.

Pure functions over the raw ``Blocks`` list; nothing here touches Textract or
the persist path.
"""

from __future__ import annotations

# Layout blocks whose children are items, not lines: a list is read one item per
# line, where a paragraph's lines run together.
_ITEM_SEPARATED = frozenset({"LAYOUT_LIST"})

# A LAYOUT_TABLE only carries the table's LINEs, which flatten the grid into a
# run of cells. The TABLES feature produces a TABLE block over the same region
# that keeps the grid. It is used only when the two regions are close to the
# same box (intersection over union), so a table that is merely inside the layout
# block, or one that spills well outside it, cannot drop the rest of its content.
_TABLE_MATCH_IOU = 0.5

_SELECTED = "[x]"
_NOT_SELECTED = "[ ]"


def assemble_text(blocks: list[dict]) -> dict[str, str]:
    """Return assembled text by block id for the blocks that need it.

    Blocks that already carry ``Text`` (LINE, WORD) are not in the result: the
    caller keeps their own text. A block whose tree holds no text is left out
    too, so the column stays NULL rather than an empty string.

    Args:
        blocks: Raw ``Blocks`` entries from a Textract response.

    Returns:
        ``{block_id: text}`` for LAYOUT_*, TABLE, CELL, MERGED_CELL,
        KEY_VALUE_SET, and SELECTION_ELEMENT blocks that have any text.
    """
    return _Assembler(blocks).assemble()


class _Assembler:
    """One pass over a response's blocks, memoising each block's text."""

    def __init__(self, blocks: list[dict]) -> None:
        self._blocks = blocks
        self._by_id = {b["Id"]: b for b in blocks if b.get("Id")}
        self._memo: dict[str, str] = {}

    def assemble(self) -> dict[str, str]:
        tables = [b for b in self._blocks if b.get("BlockType") == "TABLE"]
        out: dict[str, str] = {}
        for block in self._blocks:
            block_id = block.get("Id")
            block_type = block.get("BlockType") or ""
            if not block_id or block.get("Text") is not None:
                continue
            if block_type == "LAYOUT_TABLE":
                match = _matching_table(block, tables)
                text = self._text(match["Id"]) if match else self._text(block_id)
            elif block_type == "SELECTION_ELEMENT" or _is_chunk_type(block_type):
                text = self._text(block_id)
            else:
                continue
            if text:
                out[block_id] = text
        return out

    def _text(self, block_id: str, _seen: frozenset[str] = frozenset()) -> str:
        """Text of one block, from its own ``Text`` or by walking its tree."""
        if block_id in self._memo:
            return self._memo[block_id]
        block = self._by_id.get(block_id)
        # A block id repeated down its own subtree would recurse forever;
        # Textract's trees are acyclic, so this only guards malformed input.
        if block is None or block_id in _seen:
            return ""
        seen = _seen | {block_id}

        block_type = block.get("BlockType")
        if block.get("Text") is not None:
            text = block["Text"]
        elif block_type == "SELECTION_ELEMENT":
            selected = block.get("SelectionStatus") == "SELECTED"
            text = _SELECTED if selected else _NOT_SELECTED
        elif block_type == "TABLE":
            text = self._table_text(block, seen)
        elif block_type == "KEY_VALUE_SET":
            text = self._key_value_text(block, seen)
        else:
            separator = "\n" if block_type in _ITEM_SEPARATED else " "
            text = self._join(_related_ids(block, "CHILD"), separator, seen)

        self._memo[block_id] = text
        return text

    def _join(self, ids: list[str], separator: str, seen: frozenset[str]) -> str:
        parts = (self._text(i, seen) for i in ids)
        return separator.join(p for p in parts if p)

    def _table_text(self, table: dict, seen: frozenset[str]) -> str:
        """Render a TABLE as one line per row, cells separated by `` | ``.

        Cells land by their ``RowIndex`` / ``ColumnIndex``, so a gap in the grid
        stays an empty cell. A merged cell is written at its top-left position.
        """
        grid: dict[tuple[int, int], str] = {}
        for cell_id in _related_ids(table, "CHILD"):
            cell = self._by_id.get(cell_id)
            if cell is None or cell.get("BlockType") != "CELL":
                continue
            row, col = cell.get("RowIndex"), cell.get("ColumnIndex")
            if row is None or col is None:
                continue
            grid[(row, col)] = self._text(cell_id, seen)
        if not grid:
            return ""

        columns = max(col for _, col in grid)
        rows = [
            " | ".join(grid.get((row, col), "") for col in range(1, columns + 1))
            for row in range(1, max(row for row, _ in grid) + 1)
        ]
        title = self._join(_related_ids(table, "TABLE_TITLE"), " ", seen)
        footer = self._join(_related_ids(table, "TABLE_FOOTER"), " ", seen)
        return "\n".join(part for part in [title, *rows, footer] if part)

    def _key_value_text(self, block: dict, seen: frozenset[str]) -> str:
        """Render a form field: ``key: value`` for a KEY, the words for a VALUE."""
        text = self._join(_related_ids(block, "CHILD"), " ", seen)
        if "KEY" not in (block.get("EntityTypes") or []):
            return text
        value = self._join(_related_ids(block, "VALUE"), " ", seen)
        # Form labels usually carry their own colon ("Name:").
        key = text.rstrip(": ")
        return f"{key}: {value}" if value else text


def _is_chunk_type(block_type: str) -> bool:
    return block_type.startswith("LAYOUT_") or block_type in {
        "TABLE",
        "CELL",
        "MERGED_CELL",
        "KEY_VALUE_SET",
    }


def _related_ids(block: dict, relation_type: str) -> list[str]:
    """Ids of every relationship of ``relation_type``, in Textract's order."""
    return [
        i
        for rel in block.get("Relationships") or []
        if rel.get("Type") == relation_type
        for i in rel.get("Ids") or []
    ]


def _matching_table(layout_table: dict, tables: list[dict]) -> dict | None:
    """The TABLE block whose region matches a LAYOUT_TABLE's, if any.

    "Matches" is intersection over union above ``_TABLE_MATCH_IOU``. Measuring
    against only the smaller box would score any table lying wholly inside the
    layout block as a perfect match, however little of it the table covers.
    """
    page = layout_table.get("Page")
    region = _box(layout_table)
    best, best_iou = None, _TABLE_MATCH_IOU
    for table in tables:
        if table.get("Page") != page:
            continue
        iou = _iou(region, _box(table))
        if iou > best_iou:
            best, best_iou = table, iou
    return best


def _box(block: dict) -> tuple[float, float, float, float] | None:
    """``(left, top, right, bottom)`` of a block's bounding box."""
    bbox = (block.get("Geometry") or {}).get("BoundingBox")
    if not bbox:
        return None
    left, top = bbox.get("Left", 0.0), bbox.get("Top", 0.0)
    return (left, top, left + bbox.get("Width", 0.0), top + bbox.get("Height", 0.0))


def _iou(
    a: tuple[float, float, float, float] | None,
    b: tuple[float, float, float, float] | None,
) -> float:
    """Intersection area over union area of two boxes."""
    if a is None or b is None:
        return 0.0
    width = min(a[2], b[2]) - max(a[0], b[0])
    height = min(a[3], b[3]) - max(a[1], b[1])
    if width <= 0 or height <= 0:
        return 0.0
    intersection = width * height
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - intersection
    return intersection / union if union > 0 else 0.0
