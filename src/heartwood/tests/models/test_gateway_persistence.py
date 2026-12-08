"""Tests for gateway model persistence behavior (Phase 2)."""

import json

from fangorn.heartwood.models import ToolContent, ToolInvocationResult


class TestToSerializableWithPersistence:
    def test_persisted_with_artifact_returns_artifact(self):
        """When persisted=True and artifact is set, return artifact directly."""
        artifact = {"id": "ds-123", "title": "Test", "size": 100}
        result = ToolInvocationResult(
            content=[ToolContent.from_text('{"raw": "data"}')],
            persisted=True,
            artifact=artifact,
        )
        assert result.to_serializable() == artifact

    def test_persisted_without_artifact_falls_through(self):
        """When persisted=True but no artifact, fall through to content."""
        result = ToolInvocationResult(
            content=[ToolContent.from_text("plain text")],
            persisted=True,
        )
        assert result.to_serializable() == "plain text"

    def test_not_persisted_with_artifact_returns_artifact(self):
        """Non-persisted with artifact still returns artifact (priority)."""
        artifact = {"id": "ds-456", "location": "s3://bucket/ds.parquet"}
        result = ToolInvocationResult(
            content=[ToolContent.from_text("some text")],
            persisted=False,
            artifact=artifact,
        )
        assert result.to_serializable() == artifact

    def test_artifact_with_schema_fields(self):
        """Artifact with columns and geometry_column returned as flat dict."""
        artifact = {
            "id": "ds-789",
            "location": "s3://bucket/ds-789.parquet",
            "size": 50,
            "columns": [
                {"name": "city", "type": "object"},
                {"name": "pop", "type": "int64"},
            ],
            "geometry_column": "geometry",
        }
        result = ToolInvocationResult(
            persisted=True,
            artifact=artifact,
        )
        serialized = result.to_serializable()
        assert serialized["columns"][0]["name"] == "city"
        assert serialized["geometry_column"] == "geometry"

    def test_structured_json_without_persistence(self):
        """Non-persisted JSON content is parsed normally."""
        data = {"lat": 47.6, "lon": -122.3}
        result = ToolInvocationResult(
            content=[ToolContent.from_text(json.dumps(data))],
        )
        assert result.to_serializable() == data
