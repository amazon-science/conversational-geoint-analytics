"""Contract tests binding the taxonomy enums to the live event registry."""

from fangorn.heartwood.streaming.registry import get_event_registry
from fangorn.heartwood.streaming.taxonomy import (
    ContentSegmentingEventType,
    StreamingEventType,
)


class TestStreamingEventTypeTaxonomy:
    def test_taxonomy_covers_every_registered_event_type(self):
        """Every auto-discovered event class has a taxonomy entry.

        A new BaseEvent subclass without a StreamingEventType member would
        ship a wire type the OpenAPI contract doesn't know about.
        """
        registered = set(get_event_registry().get_all().keys())
        taxonomy = {member.value for member in StreamingEventType}
        assert registered <= taxonomy, (
            f"Event types missing from StreamingEventType taxonomy: "
            f"{sorted(registered - taxonomy)}"
        )

    def test_taxonomy_has_no_phantom_event_types(self):
        """No taxonomy entry without a real event class behind it."""
        registered = set(get_event_registry().get_all().keys())
        taxonomy = {member.value for member in StreamingEventType}
        assert taxonomy <= registered, (
            f"StreamingEventType members with no registered event class: "
            f"{sorted(taxonomy - registered)}"
        )


class TestContentSegmentingTaxonomy:
    def test_segmenting_types_are_a_subset_of_the_taxonomy(self):
        all_types = {member.value for member in StreamingEventType}
        segmenting = {member.value for member in ContentSegmentingEventType}
        assert segmenting <= all_types

    def test_content_itself_never_segments(self):
        assert "content" not in {m.value for m in ContentSegmentingEventType}

    def test_mid_text_annotation_events_do_not_segment(self):
        """Citations/documents arrive mid-sentence; splitting a markdown
        document on them breaks constructs spanning the boundary."""
        segmenting = {member.value for member in ContentSegmentingEventType}
        for ambient in ("citation", "document", "status", "reasoning", "metadata"):
            assert ambient not in segmenting
