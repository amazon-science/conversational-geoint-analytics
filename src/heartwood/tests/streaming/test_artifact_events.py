"""Tests for ArtifactEvent model and streaming behavior.

Covers the artifact event lifecycle: construction, serialization,
SSE formatting, and the persisted/inline content distinction.
"""

import json

from fangorn.heartwood.streaming.events import ArtifactEvent
from fangorn.heartwood.streaming.serialization import (
    deserialize_event,
    format_event_for_sse,
    serialize_event,
)


class TestArtifactEventConstruction:
    """Test ArtifactEvent creation and defaults."""

    def test_defaults(self):
        event = ArtifactEvent(
            response_id="resp-1",
            artifact_id="art-1",
            title="Report",
        )
        assert event.content == ""
        assert event.artifact_type == "markdown"
        assert event.language is None
        assert event.persisted is False

    def test_persisted_flag(self):
        event = ArtifactEvent(
            response_id="resp-1",
            artifact_id="art-1",
            title="Report",
            persisted=True,
        )
        assert event.persisted is True
        assert event.content == ""

    def test_inline_content(self):
        event = ArtifactEvent(
            response_id="resp-1",
            artifact_id="art-1",
            title="Code",
            content="print('hello')",
            artifact_type="code",
            language="python",
        )
        assert event.content == "print('hello')"
        assert event.artifact_type == "code"
        assert event.language == "python"

    def test_all_artifact_types(self):
        for atype in ("markdown", "html", "code", "svg"):
            event = ArtifactEvent(
                response_id="r1",
                artifact_id="a1",
                title="Test",
                artifact_type=atype,
            )
            assert event.artifact_type == atype

    def test_event_type_name(self):
        event = ArtifactEvent(
            response_id="r1",
            artifact_id="a1",
            title="Report",
        )
        assert event.get_event_type_name() == "artifact"

    def test_does_not_create_message_part(self):
        evt = ArtifactEvent(response_id="t", artifact_id="a", title="t")
        assert evt.message_part is False

    def test_is_persisted_by_default(self):
        evt = ArtifactEvent(response_id="t", artifact_id="a", title="t")
        assert evt.persist is True

    def test_is_emitted_by_default(self):
        evt = ArtifactEvent(response_id="t", artifact_id="a", title="t")
        assert evt.emit is True


class TestArtifactEventSerialization:
    """Test serialization roundtrip preserves all fields including persisted."""

    def test_roundtrip_inline(self):
        original = ArtifactEvent(
            response_id="r1",
            sequence=3,
            artifact_id="art-123",
            title="Analysis Report",
            content="# Results\nAll clear.",
            artifact_type="markdown",
            persisted=False,
        )
        json_str = serialize_event(original)
        restored = deserialize_event(json_str)
        assert isinstance(restored, ArtifactEvent)
        assert restored.artifact_id == "art-123"
        assert restored.title == "Analysis Report"
        assert restored.content == "# Results\nAll clear."
        assert restored.persisted is False

    def test_roundtrip_persisted(self):
        original = ArtifactEvent(
            response_id="r1",
            sequence=5,
            artifact_id="art-456",
            title="HTML Dashboard",
            content="",
            artifact_type="html",
            persisted=True,
        )
        json_str = serialize_event(original)
        restored = deserialize_event(json_str)
        assert isinstance(restored, ArtifactEvent)
        assert restored.persisted is True
        assert restored.content == ""

    def test_roundtrip_with_language(self):
        original = ArtifactEvent(
            response_id="r1",
            artifact_id="art-789",
            title="Query",
            content="SELECT * FROM events",
            artifact_type="code",
            language="sql",
        )
        json_str = serialize_event(original)
        restored = deserialize_event(json_str)
        assert isinstance(restored, ArtifactEvent)
        assert restored.language == "sql"

    def test_persisted_field_in_serialized_json(self):
        """Verify persisted=True appears in the serialized JSON."""
        event = ArtifactEvent(
            response_id="r1",
            artifact_id="a1",
            title="T",
            persisted=True,
        )
        json_str = serialize_event(event)
        data = json.loads(json_str)
        assert "persisted" in data
        assert data["persisted"] is True

    def test_persisted_false_in_serialized_json(self):
        """Verify persisted=False appears in the serialized JSON."""
        event = ArtifactEvent(
            response_id="r1",
            artifact_id="a1",
            title="T",
            persisted=False,
        )
        json_str = serialize_event(event)
        data = json.loads(json_str)
        assert "persisted" in data
        assert data["persisted"] is False


class TestArtifactEventSSE:
    """Test SSE formatting for artifact events."""

    def test_sse_event_type(self):
        event = ArtifactEvent(
            response_id="r1",
            artifact_id="a1",
            title="Report",
        )
        sse = event.to_sse()
        assert sse["event_type"] == "artifact"

    def test_sse_data_includes_artifact_fields(self):
        event = ArtifactEvent(
            response_id="r1",
            artifact_id="art-100",
            title="My Report",
            content="# Hello",
            artifact_type="markdown",
            language=None,
            persisted=False,
        )
        data = event.to_sse()["data"]
        assert data["artifact_id"] == "art-100"
        assert data["title"] == "My Report"
        assert data["content"] == "# Hello"
        assert data["artifact_type"] == "markdown"
        assert data["persisted"] is False

    def test_sse_data_persisted_true(self):
        event = ArtifactEvent(
            response_id="r1",
            artifact_id="art-200",
            title="Dashboard",
            persisted=True,
        )
        data = event.to_sse()["data"]
        assert data["persisted"] is True
        assert data["content"] == ""

    def test_format_event_for_sse_output(self):
        event = ArtifactEvent(
            response_id="r1",
            artifact_id="a1",
            title="Report",
        )
        sse_str = format_event_for_sse(event)
        assert sse_str.startswith("event: artifact\n")
        assert '"artifact_id"' in sse_str
        assert '"persisted"' in sse_str

    def test_internal_fields_stripped_from_sse(self):
        """emit and persist should not appear in SSE output data."""
        event = ArtifactEvent(
            response_id="r1",
            artifact_id="a1",
            title="Report",
        )
        data = event.to_sse()["data"]
        assert "emit" not in data
        assert "persist" not in data


class TestWorkerArtifactEventEmission:
    """Test the single-emission path: worker emits ArtifactEvent(persisted=True).

    After removing the strands adapter dual-emission, only the worker emits
    ArtifactEvent — after the tool completes and S3 write is confirmed.
    """

    def test_create_artifact_event(self):
        """Worker emits persisted event with UUID from a saved artifact."""
        event = ArtifactEvent(
            response_id="resp-1",
            sequence=8,
            artifact_id="550e8400-e29b-41d4-a716-446655440000",
            title="Analysis Report",
            artifact_type="markdown",
            persisted=True,
        )
        assert event.artifact_id == "550e8400-e29b-41d4-a716-446655440000"
        assert event.persisted is True
        assert event.content == ""

    def test_update_artifact_event_reuses_id(self):
        """UpdateArtifact flows through the same gateway→worker path.

        The artifact_id stays the same UUID. The UI's addArtifact dedup
        merges the update, clearing cached content and triggering re-fetch.
        """
        create_event = ArtifactEvent(
            response_id="resp-1",
            sequence=5,
            artifact_id="art-uuid-001",
            title="Report v1",
            artifact_type="markdown",
            persisted=True,
        )
        update_event = ArtifactEvent(
            response_id="resp-1",
            sequence=12,
            artifact_id="art-uuid-001",  # Same ID
            title="Report v2",
            artifact_type="markdown",
            persisted=True,
        )
        # Same artifact ID — UI dedup will merge
        assert create_event.artifact_id == update_event.artifact_id
        # Title can change on update
        assert create_event.title != update_event.title
        # Both persisted, both empty content (UI fetches from Xylem)
        assert create_event.persisted is True
        assert update_event.persisted is True
        assert create_event.content == ""
        assert update_event.content == ""

    def test_all_artifact_types_persisted(self):
        """All artifact types (markdown, html, code, svg) use persisted path."""
        for atype in ("markdown", "html", "code", "svg"):
            event = ArtifactEvent(
                response_id="r1",
                artifact_id=f"art-{atype}",
                title=f"Test {atype}",
                artifact_type=atype,
                persisted=True,
            )
            assert event.persisted is True
            assert event.content == ""
