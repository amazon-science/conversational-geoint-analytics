"""Tests for heartwood content labels."""

from mcp.types import Annotations, TextContent

from fangorn.heartwood.enums.content_labels import ContentLabels


def _block(label: str | None) -> TextContent:
    annotations = Annotations(audience=["assistant"])
    if label is not None:
        annotations = Annotations(audience=["assistant"], label=label)
    return TextContent(type="text", text="{}", annotations=annotations)


class TestContentLabels:
    def test_dataset_value(self):
        assert ContentLabels.DATASET == "dataset"

    def test_status_value(self):
        assert ContentLabels.STATUS == "status"

    def test_error_value(self):
        assert ContentLabels.ERROR == "error"

    def test_is_string(self):
        assert isinstance(ContentLabels.DATASET.value, str)


class TestOf:
    """``of`` is how both gateway consumers dispatch on a block's label."""

    def test_reads_a_labeled_block(self):
        assert ContentLabels.of(_block("data")) is ContentLabels.DATA

    def test_a_block_with_no_label_is_unlabeled(self):
        assert ContentLabels.of(_block(None)) is None

    def test_a_block_with_no_annotations_is_unlabeled(self):
        assert ContentLabels.of(TextContent(type="text", text="{}")) is None

    def test_an_unknown_label_is_unlabeled(self):
        assert ContentLabels.of(_block("something-else")) is None
