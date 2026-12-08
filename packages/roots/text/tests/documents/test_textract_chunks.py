"""Tests for assembling readable text onto Textract's structural blocks."""

from fangorn.roots.text.documents.clients.textract_blocks import blocks_to_records
from fangorn.roots.text.documents.clients.textract_chunks import assemble_text


def _line(block_id: str, text: str, **extra) -> dict:
    return {"Id": block_id, "BlockType": "LINE", "Text": text, **extra}


def _word(block_id: str, text: str) -> dict:
    return {"Id": block_id, "BlockType": "WORD", "Text": text}


def _parent(block_id: str, block_type: str, children: list[str], **extra) -> dict:
    return {
        "Id": block_id,
        "BlockType": block_type,
        "Relationships": [{"Type": "CHILD", "Ids": children}],
        **extra,
    }


def _box(left: float, top: float, width: float, height: float) -> dict:
    return {"BoundingBox": {"Left": left, "Top": top, "Width": width, "Height": height}}


class TestLayoutText:
    def test_paragraph_joins_its_lines_in_child_order(self):
        blocks = [
            _line("l-2", "second line"),
            _line("l-1", "first line"),
            _parent("p-1", "LAYOUT_TEXT", ["l-1", "l-2"]),
        ]
        assert assemble_text(blocks) == {"p-1": "first line second line"}

    def test_list_puts_one_item_per_line(self):
        blocks = [
            _line("l-1", "- apples"),
            _line("l-2", "- pears"),
            _parent("t-1", "LAYOUT_TEXT", ["l-1"]),
            _parent("t-2", "LAYOUT_TEXT", ["l-2"]),
            _parent("list-1", "LAYOUT_LIST", ["t-1", "t-2"]),
        ]
        assembled = assemble_text(blocks)
        assert assembled["list-1"] == "- apples\n- pears"
        assert assembled["t-1"] == "- apples"

    def test_every_layout_type_is_assembled(self):
        blocks = [
            _line("l-1", "Heading"),
            _parent("a", "LAYOUT_TITLE", ["l-1"]),
            _parent("b", "LAYOUT_SECTION_HEADER", ["l-1"]),
            _parent("c", "LAYOUT_HEADER", ["l-1"]),
            _parent("d", "LAYOUT_FOOTER", ["l-1"]),
            _parent("e", "LAYOUT_FIGURE", ["l-1"]),
            _parent("f", "LAYOUT_PAGE_NUMBER", ["l-1"]),
            _parent("g", "LAYOUT_KEY_VALUE", ["l-1"]),
        ]
        assembled = assemble_text(blocks)
        assert {k: assembled[k] for k in "abcdefg"} == dict.fromkeys(
            "abcdefg", "Heading"
        )

    def test_layout_block_without_text_is_left_out(self):
        """A figure with no text inside it has nothing to show."""
        blocks = [_parent("fig", "LAYOUT_FIGURE", [])]
        assert assemble_text(blocks) == {}


class TestOwnTextWins:
    def test_line_and_word_are_not_reassembled(self):
        blocks = [_word("w-1", "hi"), _parent("l-1", "LINE", ["w-1"], Text="hi")]
        assert assemble_text(blocks) == {}

    def test_page_block_is_not_assembled(self):
        """A PAGE is the whole page, too large to be a chunk."""
        blocks = [_line("l-1", "hi"), _parent("pg", "PAGE", ["l-1"])]
        assert assemble_text(blocks) == {}


class TestTableText:
    def _table(self, **table_extra) -> list[dict]:
        def cell(block_id, row, col, words):
            return {
                **_parent(block_id, "CELL", words),
                "RowIndex": row,
                "ColumnIndex": col,
            }

        return [
            _word("w-1", "Item"),
            _word("w-2", "Cost"),
            _word("w-3", "Bolts"),
            _word("w-4", "$4"),
            cell("c-11", 1, 1, ["w-1"]),
            cell("c-12", 1, 2, ["w-2"]),
            cell("c-21", 2, 1, ["w-3"]),
            cell("c-22", 2, 2, ["w-4"]),
            _parent("tbl", "TABLE", ["c-22", "c-11", "c-21", "c-12"], **table_extra),
        ]

    def test_rows_are_lines_and_cells_are_pipe_separated(self):
        assembled = assemble_text(self._table())
        assert assembled["tbl"] == "Item | Cost\nBolts | $4"

    def test_cell_text_is_assembled_too(self):
        assembled = assemble_text(self._table())
        assert assembled["c-12"] == "Cost"

    def test_missing_cell_stays_an_empty_column(self):
        blocks = [b for b in self._table() if b["Id"] != "c-12"]
        assert assemble_text(blocks)["tbl"] == "Item | \nBolts | $4"

    def test_selection_element_in_a_cell_renders_as_a_checkbox(self):
        blocks = [
            {
                "Id": "s-1",
                "BlockType": "SELECTION_ELEMENT",
                "SelectionStatus": "SELECTED",
            },
            {
                **_parent("c-11", "CELL", ["s-1"]),
                "RowIndex": 1,
                "ColumnIndex": 1,
            },
            _parent("tbl", "TABLE", ["c-11"]),
        ]
        assembled = assemble_text(blocks)
        assert assembled["tbl"] == "[x]"
        assert assembled["s-1"] == "[x]"

    def test_table_title_and_footer_frame_the_rows(self):
        blocks = [
            *self._table(),
            _word("w-t", "Parts"),
            _word("w-f", "Source: ledger"),
            _parent("title", "TABLE_TITLE", ["w-t"]),
            _parent("foot", "TABLE_FOOTER", ["w-f"]),
        ]
        table = next(b for b in blocks if b["Id"] == "tbl")
        table["Relationships"] += [
            {"Type": "TABLE_TITLE", "Ids": ["title"]},
            {"Type": "TABLE_FOOTER", "Ids": ["foot"]},
        ]
        assert assemble_text(blocks)["tbl"] == (
            "Parts\nItem | Cost\nBolts | $4\nSource: ledger"
        )

    def test_layout_table_uses_the_overlapping_table_grid(self):
        blocks = [
            *self._table(Page=1, Geometry=_box(0.1, 0.1, 0.5, 0.3)),
            _line("l-1", "Item Cost Bolts $4"),
            _parent(
                "lt", "LAYOUT_TABLE", ["l-1"], Page=1, Geometry=_box(0.1, 0.1, 0.5, 0.3)
            ),
        ]
        assert assemble_text(blocks)["lt"] == "Item | Cost\nBolts | $4"

    def test_layout_table_falls_back_to_its_lines_without_a_match(self):
        blocks = [
            *self._table(Page=2, Geometry=_box(0.1, 0.1, 0.5, 0.3)),
            _line("l-1", "Item Cost Bolts $4"),
            _parent(
                "lt", "LAYOUT_TABLE", ["l-1"], Page=1, Geometry=_box(0.1, 0.1, 0.5, 0.3)
            ),
        ]
        assert assemble_text(blocks)["lt"] == "Item Cost Bolts $4"

    def test_layout_table_ignores_a_small_table_inside_it(self):
        """A table covering a sliver of the layout block must not stand in for it.

        The layout block spans more than the table (here, a table plus the
        text around it), so taking the table's grid would drop that content.
        """
        blocks = [
            *self._table(Page=1, Geometry=_box(0.2, 0.2, 0.1, 0.05)),
            _line("l-1", "Item Cost Bolts $4 and a trailing note"),
            _parent(
                "lt", "LAYOUT_TABLE", ["l-1"], Page=1, Geometry=_box(0.1, 0.1, 0.8, 0.8)
            ),
        ]
        assert assemble_text(blocks)["lt"] == "Item Cost Bolts $4 and a trailing note"

    def test_layout_table_ignores_a_table_that_spills_far_outside_it(self):
        blocks = [
            *self._table(Page=1, Geometry=_box(0.0, 0.0, 1.0, 1.0)),
            _line("l-1", "Item Cost"),
            _parent(
                "lt", "LAYOUT_TABLE", ["l-1"], Page=1, Geometry=_box(0.1, 0.1, 0.3, 0.1)
            ),
        ]
        assert assemble_text(blocks)["lt"] == "Item Cost"

    def test_layout_table_ignores_a_table_elsewhere_on_the_page(self):
        blocks = [
            *self._table(Page=1, Geometry=_box(0.1, 0.7, 0.5, 0.2)),
            _line("l-1", "Item Cost Bolts $4"),
            _parent(
                "lt", "LAYOUT_TABLE", ["l-1"], Page=1, Geometry=_box(0.1, 0.1, 0.5, 0.3)
            ),
        ]
        assert assemble_text(blocks)["lt"] == "Item Cost Bolts $4"


class TestKeyValueText:
    def _form(self) -> list[dict]:
        return [
            _word("w-k", "Name:"),
            _word("w-v", "Ada"),
            _parent("val", "KEY_VALUE_SET", ["w-v"], EntityTypes=["VALUE"]),
            {
                **_parent("key", "KEY_VALUE_SET", ["w-k"], EntityTypes=["KEY"]),
                "Relationships": [
                    {"Type": "VALUE", "Ids": ["val"]},
                    {"Type": "CHILD", "Ids": ["w-k"]},
                ],
            },
        ]

    def test_key_row_reads_key_colon_value(self):
        assert assemble_text(self._form())["key"] == "Name: Ada"

    def test_value_row_is_just_the_value(self):
        assert assemble_text(self._form())["val"] == "Ada"

    def test_key_without_a_value_is_just_the_key(self):
        blocks = [b for b in self._form() if b["Id"] != "val"]
        assert assemble_text(blocks)["key"] == "Name:"


class TestMalformedInput:
    def test_unknown_child_id_is_skipped(self):
        blocks = [_line("l-1", "real"), _parent("p", "LAYOUT_TEXT", ["gone", "l-1"])]
        assert assemble_text(blocks)["p"] == "real"

    def test_cycle_does_not_recurse_forever(self):
        blocks = [
            _line("l-1", "text"),
            _parent("a", "LAYOUT_TEXT", ["b", "l-1"]),
            _parent("b", "LAYOUT_TEXT", ["a"]),
        ]
        assert assemble_text(blocks)["a"] == "text"

    def test_blocks_without_ids_are_ignored(self):
        assert assemble_text([{"BlockType": "LAYOUT_TEXT"}]) == {}


class TestBlocksToRecordsChunks:
    def test_layout_row_carries_the_assembled_text(self):
        blocks = [
            _line("l-1", "Hello"),
            _line("l-2", "world"),
            _parent("p-1", "LAYOUT_TEXT", ["l-1", "l-2"], Page=1),
        ]
        records = {r.block_id: r for r in blocks_to_records(blocks)}
        assert records["p-1"].text == "Hello world"
        assert records["l-1"].text == "Hello"

    def test_every_row_carries_the_document_id(self):
        blocks = [_line("l-1", "Hello"), _parent("p-1", "LAYOUT_TEXT", ["l-1"])]
        records = blocks_to_records(blocks, document_id="doc-9")
        assert {r.document_id for r in records} == {"doc-9"}

    def test_document_id_defaults_to_null(self):
        records = blocks_to_records([_line("l-1", "Hello")])
        assert records[0].document_id is None
