"""Tests for the citable-block rules: no DuckDB, no catalogue, just a row."""

import pytest

from fangorn.heartwood.models import CHUNK_COLUMNS, ResolvedCitation
from fangorn.xylem.domain.services.citation import citation_for_block

MAX_TEXT = 100


def _row(**overrides) -> dict:
    row = {
        "block_id": "b1",
        "block_type": "LAYOUT_TEXT",
        "document_id": "doc-1",
        "page": 4,
        "text": "Berth 7 shows corrosion",
        "bbox_left": 0.1,
        "bbox_top": 0.2,
        "bbox_width": 0.5,
        "bbox_height": 0.1,
    }
    row.update(overrides)
    return row


def _cite(row: dict, titles: dict | None = None, max_text_chars: int = MAX_TEXT):
    return citation_for_block(
        "chunks",
        row,
        {"doc-1": "Report.pdf"} if titles is None else titles,
        max_text_chars=max_text_chars,
    )


class TestCitable:
    def test_row_becomes_a_citation_with_its_own_geometry(self):
        citation = _cite(_row())

        assert isinstance(citation, ResolvedCitation)
        assert citation.dataset_id == "chunks"
        assert citation.block_id == "b1"
        assert citation.document_id == "doc-1"
        assert citation.document_title == "Report.pdf"
        assert citation.block_type == "LAYOUT_TEXT"
        assert citation.page == 4
        assert citation.bbox.model_dump() == pytest.approx({
            "left": 0.1,
            "top": 0.2,
            "width": 0.5,
            "height": 0.1,
        })
        assert citation.text == "Berth 7 shows corrosion"

    def test_the_fixture_row_has_exactly_the_citation_columns(self):
        assert set(_row()) == set(CHUNK_COLUMNS)

    def test_unavailable_source_keeps_the_citation_untitled(self):
        assert _cite(_row(), titles={}).document_title is None
        assert _cite(_row(), titles={"doc-1": None}).document_title is None

    def test_a_row_without_optional_columns_is_still_citable(self):
        row = _row()
        del row["block_type"], row["text"]

        citation = _cite(row)

        assert citation.block_type is None
        assert citation.text is None

    def test_a_decimal_box_is_coerced_to_float(self):
        from decimal import Decimal

        citation = _cite(_row(bbox_left=Decimal("0.25")))

        assert citation.bbox.left == pytest.approx(0.25)


class TestNotCitable:
    @pytest.mark.parametrize(
        ("overrides", "reason"),
        [
            ({"document_id": None}, "no source document"),
            ({"document_id": ""}, "no source document"),
            ({"page": None}, "no page number"),
            ({"page": 0}, "no page number"),
            ({"bbox_left": None}, "no bounding box"),
            ({"bbox_height": None}, "no bounding box"),
            ({"bbox_width": 0.0}, "bounding box is empty"),
            ({"bbox_height": 0.0}, "bounding box is empty"),
            ({"bbox_width": -0.2}, "bounding box is empty"),
            ({"bbox_left": 1.0}, "bounding box is empty"),
            ({"bbox_top": 1.5}, "bounding box is empty"),
        ],
    )
    def test_reason_is_returned_not_raised(self, overrides, reason):
        outcome = _cite(_row(**overrides))

        assert isinstance(outcome, str)
        assert reason in outcome


class TestClamp:
    def test_box_overshooting_the_page_edge_is_clamped(self):
        bbox = _cite(
            _row(bbox_left=0.9, bbox_top=0.9, bbox_width=0.3, bbox_height=0.3)
        ).bbox

        assert bbox.left + bbox.width == pytest.approx(1.0)
        assert bbox.top + bbox.height == pytest.approx(1.0)
        assert bbox.width == pytest.approx(0.1)

    def test_negative_origin_is_pulled_to_the_edge(self):
        bbox = _cite(_row(bbox_left=-0.02, bbox_top=-0.01)).bbox

        assert bbox.left == 0.0
        assert bbox.top == 0.0

    def test_a_box_inside_the_page_is_untouched(self):
        bbox = _cite(
            _row(bbox_left=0.0, bbox_top=0.0, bbox_width=1.0, bbox_height=1.0)
        ).bbox

        assert bbox.model_dump() == {
            "left": 0.0,
            "top": 0.0,
            "width": 1.0,
            "height": 1.0,
        }


class TestTextCap:
    def test_text_at_the_cap_is_kept_whole(self):
        assert _cite(_row(text="x" * MAX_TEXT)).text == "x" * MAX_TEXT

    def test_text_over_the_cap_is_truncated_to_the_cap_with_an_ellipsis(self):
        text = _cite(_row(text="x" * (MAX_TEXT + 1))).text

        assert len(text) == MAX_TEXT
        assert text.endswith("…")

    def test_cap_is_the_callers(self):
        assert len(_cite(_row(text="x" * 50), max_text_chars=10).text) == 10
