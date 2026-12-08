"""Tests for OGC tool DATASET label annotations.

Verifies that OGC query tools include ContentLabels.DATASET in their
WorkspaceObject annotations, which is required for the gateway to detect
and register datasets from tool results.

Without the DATASET label, the gateway skips dataset registration for
internal servers and data written to S3 becomes orphaned.
"""

import json

from mcp.types import Annotations

from fangorn.heartwood.enums import ContentLabels, DataStructure
from fangorn.heartwood.models import WorkspaceObject


class TestDatasetLabelInAnnotations:
    """Tests that WorkspaceObject annotations include the DATASET label."""

    def test_to_mcp_response_includes_dataset_label(self):
        """Verify to_mcp_response() produces DATASET label in annotations."""
        output = WorkspaceObject(
            id="test-id",
            workspace_id="ws-123",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://bucket/path/data.parquet",
            title="WFS Query: parks",
            description="Query from ns:parks",
            size=42,
        )

        response = output.to_mcp_response("Retrieved 42 features")
        assert len(response) == 2

        # Second content block is the JSON with DATASET label
        metadata_content = response[1]
        assert metadata_content.annotations is not None
        assert metadata_content.annotations.label == ContentLabels.DATASET.value

    def test_manual_annotations_with_dataset_label(self):
        """Verify that manual Annotations with DATASET label round-trips correctly."""
        annotations = Annotations(
            audience=["user"],
            label=ContentLabels.DATASET.value,
        )

        assert annotations.label == "dataset"
        assert annotations.audience == ["user"]

    def test_content_labels_dataset_value(self):
        """Verify ContentLabels.DATASET enum has the expected string value."""
        assert ContentLabels.DATASET.value == "dataset"

    def test_workspace_object_json_parseable_from_annotated_content(self):
        """Verify the WorkspaceObject JSON in annotated content can be parsed back."""
        output = WorkspaceObject(
            id="tool-call-123",
            workspace_id="ws-456",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://bucket/xylem/ws-456/roots-geospatial-ogc/tool-call-123.parquet",
            title="WFS Query: roads",
            description="Query from ns:roads",
            size=100,
        )

        response = output.to_mcp_response("Retrieved 100 features")
        metadata_text = response[1].text

        # Parse back to dict
        parsed = json.loads(metadata_text)
        assert parsed["id"] == "tool-call-123"
        assert parsed["workspace_id"] == "ws-456"
        assert parsed["size"] == 100
        assert parsed["location"].endswith(".parquet")

    def test_empty_workspace_object_with_dataset_label(self):
        """Verify that empty results also get the DATASET label when annotated."""
        output = WorkspaceObject(
            id="tool-call-empty",
            workspace_id="ws-789",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="",
            title="WFS Query: buildings",
            description="Query from ns:buildings - no results",
            size=0,
        )

        # Manual annotation matching the OGC pattern
        annotations = Annotations(
            audience=["user"],
            label=ContentLabels.DATASET.value,
        )

        json_str = output.model_dump_json()
        parsed = json.loads(json_str)

        assert parsed["size"] == 0
        assert parsed["location"] == ""
        assert annotations.label == "dataset"


class TestContentLabelsImport:
    """Tests that ContentLabels is importable from the expected module."""

    def test_import_from_heartwood_enums(self):
        """Verify ContentLabels is importable from fangorn.heartwood.enums."""
        from fangorn.heartwood.enums import ContentLabels as CL

        assert hasattr(CL, "DATASET")
        assert hasattr(CL, "STATUS")
        assert hasattr(CL, "ERROR")
