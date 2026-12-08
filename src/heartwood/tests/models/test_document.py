"""The chunk column constants a citation reads are one coherent set."""

from fangorn.heartwood.models import (
    CHUNK_BBOX_COLUMNS,
    CHUNK_BLOCK_TYPE_COLUMN,
    CHUNK_COLUMNS,
    CHUNK_DOCUMENT_ID_COLUMN,
    CHUNK_IDENTITY_COLUMN,
    CHUNK_PAGE_COLUMN,
    CHUNK_REQUIRED_COLUMNS,
    CHUNK_TEXT_COLUMN,
)


class TestChunkColumns:
    def test_columns_are_exactly_the_named_constants(self):
        assert set(CHUNK_COLUMNS) == {
            CHUNK_IDENTITY_COLUMN,
            CHUNK_BLOCK_TYPE_COLUMN,
            CHUNK_DOCUMENT_ID_COLUMN,
            CHUNK_PAGE_COLUMN,
            CHUNK_TEXT_COLUMN,
            *CHUNK_BBOX_COLUMNS,
        }
        assert len(CHUNK_COLUMNS) == len(set(CHUNK_COLUMNS))

    def test_the_box_is_left_top_width_height_in_order(self):
        assert len(CHUNK_BBOX_COLUMNS) == 4
        assert [c.removeprefix("bbox_") for c in CHUNK_BBOX_COLUMNS] == [
            "left",
            "top",
            "width",
            "height",
        ]

    def test_only_type_and_text_are_optional(self):
        assert set(CHUNK_COLUMNS) - CHUNK_REQUIRED_COLUMNS == {
            CHUNK_BLOCK_TYPE_COLUMN,
            CHUNK_TEXT_COLUMN,
        }
