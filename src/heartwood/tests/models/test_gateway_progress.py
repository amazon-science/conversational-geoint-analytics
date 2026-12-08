"""Tests for ToolProgressEvent model."""

from fangorn.heartwood.models import ToolProgressEvent


class TestToolProgressEvent:
    def test_basic_serialization(self):
        event = ToolProgressEvent(
            progress=0.5,
            message="Processing page 3",
            current_count=300,
            expected_count=600,
        )
        data = event.model_dump()
        assert data["progress"] == 0.5
        assert data["message"] == "Processing page 3"
        assert data["current_count"] == 300
        assert data["expected_count"] == 600

    def test_minimal_fields(self):
        event = ToolProgressEvent(progress=0.0)
        data = event.model_dump()
        assert data["progress"] == 0.0
        assert data["message"] is None
        assert data["current_count"] is None
        assert data["expected_count"] is None

    def test_json_round_trip(self):
        event = ToolProgressEvent(
            progress=0.75,
            message="Fetching features",
            current_count=150,
            expected_count=200,
        )
        json_str = event.model_dump_json()
        restored = ToolProgressEvent.model_validate_json(json_str)
        assert restored == event

    def test_progress_boundary_values(self):
        zero = ToolProgressEvent(progress=0.0)
        assert zero.progress == 0.0

        one = ToolProgressEvent(progress=1.0)
        assert one.progress == 1.0
