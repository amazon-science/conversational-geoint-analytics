"""Tests for parsing Textract Block dicts into the platform's block records."""

from fangorn.roots.text.documents.clients.textract_blocks import (
    block_to_record,
    blocks_to_records,
)
from fangorn.roots.text.documents.models import ExtractedTextBlockRecord

# ============================================================================
# blocks_to_records
# ============================================================================


class TestBlocksToRecords:
    """Tests for flattening Textract Block dicts."""

    def test_flattens_scalar_fields(self):
        blocks = [
            {
                "Id": "b-1",
                "BlockType": "LINE",
                "Page": 2,
                "Text": "Total: $42",
                "Confidence": 98.5,
                "Geometry": {
                    "BoundingBox": {
                        "Left": 0.1,
                        "Top": 0.2,
                        "Width": 0.3,
                        "Height": 0.05,
                    }
                },
            }
        ]

        records = blocks_to_records(blocks)

        assert len(records) == 1
        rec = records[0]
        assert rec.block_id == "b-1"
        assert rec.block_type == "LINE"
        assert rec.page == 2
        assert rec.text == "Total: $42"
        assert rec.confidence == 98.5
        assert rec.bbox_left == 0.1
        assert rec.bbox_top == 0.2
        assert rec.bbox_width == 0.3
        assert rec.bbox_height == 0.05

    def test_entity_types_joined(self):
        blocks = [{"Id": "b-1", "BlockType": "KEY_VALUE_SET", "EntityTypes": ["KEY"]}]
        assert blocks_to_records(blocks)[0].entity_types == "KEY"

    def test_table_cell_indices(self):
        blocks = [{"Id": "b-1", "BlockType": "CELL", "RowIndex": 3, "ColumnIndex": 2}]
        rec = blocks_to_records(blocks)[0]
        assert rec.row_index == 3
        assert rec.column_index == 2

    def test_child_relationships_joined(self):
        blocks = [
            {
                "Id": "b-1",
                "BlockType": "TABLE",
                "Relationships": [
                    {"Type": "CHILD", "Ids": ["c-1", "c-2"]},
                    {"Type": "MERGED_CELL", "Ids": ["m-1"]},
                ],
            }
        ]
        assert blocks_to_records(blocks)[0].child_ids == "c-1,c-2"

    def test_missing_fields_are_none(self):
        records = blocks_to_records([{"Id": "b-1", "BlockType": "PAGE"}])
        rec = records[0]
        assert rec.text is None
        assert rec.confidence is None
        assert rec.entity_types is None
        assert rec.child_ids is None
        assert rec.bbox_left is None

    def test_block_ids_unique_per_record(self):
        """block_id is the declared identity column — one record per block."""
        blocks = [
            {"Id": f"b-{i}", "BlockType": "WORD", "Text": str(i)} for i in range(5)
        ]
        records = blocks_to_records(blocks)
        ids = [r.block_id for r in records]
        assert len(ids) == len(set(ids)) == 5


# ============================================================================
# block_to_record
# ============================================================================


class TestBlockToRecord:
    """One raw Block dict becomes one flat record."""

    def test_model_dump_keys_are_the_frame_columns(self):
        """model_dump() is what reaches the DataFrame, so it must be flat."""
        record = block_to_record({
            "Id": "b-1",
            "BlockType": "LINE",
            "Text": "hi",
        })
        dumped = record.model_dump()
        assert set(dumped) == set(ExtractedTextBlockRecord.model_fields)
        assert all(not isinstance(v, (dict, list)) for v in dumped.values())

    def test_block_to_record_tolerates_a_null_geometry(self):
        """Textract omits Geometry on some block types; None must not raise."""
        record = block_to_record({
            "Id": "b-1",
            "BlockType": "PAGE",
            "Geometry": None,
        })
        assert record.bbox_left is None
        assert record.bbox_height is None

    def test_block_to_record_on_an_empty_dict_yields_all_none(self):
        record = block_to_record({})
        assert record.model_dump() == dict.fromkeys(
            ExtractedTextBlockRecord.model_fields, None
        )
