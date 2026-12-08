"""Tests for dataset models."""

import pytest

from fangorn.heartwood.enums import DatasetStatus
from fangorn.heartwood.models import DatasetMetadata, DatasetStatusUpdate
from fangorn.heartwood.models.dimensions import (
    CapabilityInfo,
    Dimensions,
    ModelInfo,
    SpatialInfo,
    TabularInfo,
    TemporalInfo,
)


class TestDatasetStatus:
    """Tests for DatasetStatus enum."""

    def test_status_values(self):
        """Test all status values exist."""
        assert DatasetStatus.PENDING == "pending"
        assert DatasetStatus.COLLECTING == "collecting"
        assert DatasetStatus.PROCESSING == "processing"
        assert DatasetStatus.COMPLETE == "complete"
        assert DatasetStatus.FAILED == "failed"
        assert DatasetStatus.EXPIRED == "expired"

    def test_is_terminal(self):
        """Test is_terminal property."""
        assert DatasetStatus.COMPLETE.is_terminal is True
        assert DatasetStatus.FAILED.is_terminal is True
        assert DatasetStatus.EXPIRED.is_terminal is True
        assert DatasetStatus.PENDING.is_terminal is False
        assert DatasetStatus.COLLECTING.is_terminal is False
        assert DatasetStatus.PROCESSING.is_terminal is False

    def test_is_active(self):
        """Test is_active property."""
        assert DatasetStatus.PENDING.is_active is True
        assert DatasetStatus.COLLECTING.is_active is True
        assert DatasetStatus.PROCESSING.is_active is True
        assert DatasetStatus.COMPLETE.is_active is False
        assert DatasetStatus.FAILED.is_active is False
        assert DatasetStatus.EXPIRED.is_active is False


class TestDatasetMetadata:
    """Tests for DatasetMetadata model."""

    def test_default_status_is_pending(self):
        """Test that default status is PENDING."""
        meta = DatasetMetadata(
            id="test-id",
            workspace_id="ws-1",
        )
        assert meta.status == DatasetStatus.PENDING

    def test_default_progress_is_zero(self):
        """Test that default progress is 0.0."""
        meta = DatasetMetadata(
            id="test-id",
            workspace_id="ws-1",
        )
        assert meta.progress == 0.0

    def test_status_tracking_fields(self):
        """Test status tracking fields are present."""
        meta = DatasetMetadata(
            id="test-id",
            workspace_id="ws-1",
            status=DatasetStatus.COLLECTING,
            progress=0.5,
            progress_message="Fetching page 2 of 4",
            expected_count=1000,
            current_count=500,
        )
        assert meta.status == DatasetStatus.COLLECTING
        assert meta.progress == 0.5
        assert meta.progress_message == "Fetching page 2 of 4"
        assert meta.expected_count == 1000
        assert meta.current_count == 500

    def test_error_message_field(self):
        """Test error_message field for failed status."""
        meta = DatasetMetadata(
            id="test-id",
            workspace_id="ws-1",
            status=DatasetStatus.FAILED,
            error_message="Connection timeout",
        )
        assert meta.status == DatasetStatus.FAILED
        assert meta.error_message == "Connection timeout"

    def test_axis_accessors_absent_without_dimensions(self):
        """All five axis accessors report False when dimensions is None."""
        meta = DatasetMetadata(id="test-id", workspace_id="ws-1")
        assert meta.is_tabular is False
        assert meta.is_spatial is False
        assert meta.is_temporal is False
        assert meta.is_model is False
        assert meta.is_capability is False

    def test_axis_accessors_reflect_populated_dimensions(self):
        """Each accessor mirrors the presence of its axis."""
        meta = DatasetMetadata(
            id="test-id",
            workspace_id="ws-1",
            dimensions=Dimensions(
                tabular=TabularInfo(
                    columns=[{"name": "objectid", "type": "int64"}],
                    identity_column="objectid",
                ),
                spatial=SpatialInfo(geometry_column="geometry"),
                temporal=TemporalInfo(timestamp_column="ts"),
                model=ModelInfo(registered_model_name="m", run_id="r-1"),
                capability=CapabilityInfo(
                    name="predict",
                    endpoint_name="mlops-serve-predict",
                    model_name="predict",
                ),
            ),
        )
        assert meta.is_tabular is True
        assert meta.is_spatial is True
        assert meta.is_temporal is True
        assert meta.is_model is True
        assert meta.is_capability is True

    def test_blob_carries_a_schema_version(self):
        """The persisted document names its own shape, so a later reader can
        migrate it rather than guess."""
        dumped = DatasetMetadata(id="test-id", workspace_id="ws-1").model_dump()
        assert dumped["schema_version"] == 1

    def test_legacy_blob_without_schema_version_loads_as_version_1(self):
        meta = DatasetMetadata.model_validate({"id": "a", "workspace_id": "ws-1"})
        assert meta.schema_version == 1

    def test_unknown_keys_are_not_carried(self):
        """The blob schema is closed: a stray key on a legacy row still loads,
        but is dropped rather than round-tripped back into storage."""
        meta = DatasetMetadata.model_validate({
            "id": "a",
            "workspace_id": "ws-1",
            "stray_key": "x",
        })
        assert "stray_key" not in meta.model_dump()
        assert meta.model_extra is None

    def test_free_form_metadata_is_the_designated_open_field(self):
        meta = DatasetMetadata(id="a", workspace_id="ws-1", metadata={"k": "v"})
        assert meta.model_dump()["metadata"] == {"k": "v"}


class TestDatasetStatusUpdate:
    """Tests for DatasetStatusUpdate model."""

    def test_minimal_update(self):
        """Test creating a minimal status update."""
        update = DatasetStatusUpdate(status=DatasetStatus.COLLECTING)
        assert update.status == DatasetStatus.COLLECTING
        assert update.progress == 0.0
        assert update.progress_message is None

    def test_progress_update(self):
        """Test creating a progress update."""
        update = DatasetStatusUpdate(
            status=DatasetStatus.COLLECTING,
            progress=0.75,
            progress_message="Processing records",
            current_count=750,
            expected_count=1000,
        )
        assert update.status == DatasetStatus.COLLECTING
        assert update.progress == 0.75
        assert update.progress_message == "Processing records"
        assert update.current_count == 750
        assert update.expected_count == 1000

    def test_complete_update(self):
        """Test creating a complete status update."""
        update = DatasetStatusUpdate(
            status=DatasetStatus.COMPLETE,
            progress=1.0,
            location="s3://bucket/workspace/dataset.parquet",
            size=1000,
            extent=[-122.5, 37.5, -122.0, 38.0],
        )
        assert update.status == DatasetStatus.COMPLETE
        assert update.progress == 1.0
        assert update.location == "s3://bucket/workspace/dataset.parquet"
        assert update.size == 1000
        assert update.extent == [-122.5, 37.5, -122.0, 38.0]

    def test_failed_update(self):
        """Test creating a failed status update."""
        update = DatasetStatusUpdate(
            status=DatasetStatus.FAILED,
            error_message="API rate limit exceeded",
        )
        assert update.status == DatasetStatus.FAILED
        assert update.error_message == "API rate limit exceeded"

    def test_progress_validation(self):
        """Test progress value validation."""
        # Valid progress values
        DatasetStatusUpdate(status=DatasetStatus.COLLECTING, progress=0.0)
        DatasetStatusUpdate(status=DatasetStatus.COLLECTING, progress=0.5)
        DatasetStatusUpdate(status=DatasetStatus.COLLECTING, progress=1.0)

        # Invalid progress values
        with pytest.raises(ValueError):
            DatasetStatusUpdate(status=DatasetStatus.COLLECTING, progress=-0.1)

        with pytest.raises(ValueError):
            DatasetStatusUpdate(status=DatasetStatus.COLLECTING, progress=1.1)


class TestApplyStatusUpdate:
    """Tests for DatasetMetadata.apply_status_update method."""

    def test_apply_status_update(self):
        """Test applying a status update to metadata."""
        meta = DatasetMetadata(
            id="test-id",
            workspace_id="ws-1",
        )

        update = DatasetStatusUpdate(
            status=DatasetStatus.COLLECTING,
            progress=0.5,
            progress_message="Fetching data",
            current_count=500,
            expected_count=1000,
        )

        result = meta.apply_status_update(update)

        assert result is meta  # Returns self
        assert meta.status == DatasetStatus.COLLECTING
        assert meta.progress == 0.5
        assert meta.progress_message == "Fetching data"
        assert meta.current_count == 500
        assert meta.expected_count == 1000

    def test_apply_complete_update(self):
        """Test applying a complete status update."""
        meta = DatasetMetadata(
            id="test-id",
            workspace_id="ws-1",
            status=DatasetStatus.COLLECTING,
        )

        update = DatasetStatusUpdate(
            status=DatasetStatus.COMPLETE,
            progress=1.0,
            location="s3://bucket/data.parquet",
            size=1000,
        )

        meta.apply_status_update(update)

        assert meta.status == DatasetStatus.COMPLETE
        assert meta.progress == 1.0
        assert meta.location == "s3://bucket/data.parquet"
        assert meta.size == 1000

    def test_apply_failed_update(self):
        """Test applying a failed status update."""
        meta = DatasetMetadata(
            id="test-id",
            workspace_id="ws-1",
            status=DatasetStatus.COLLECTING,
        )

        update = DatasetStatusUpdate(
            status=DatasetStatus.FAILED,
            error_message="Connection failed",
        )

        meta.apply_status_update(update)

        assert meta.status == DatasetStatus.FAILED
        assert meta.error_message == "Connection failed"

    def test_apply_update_preserves_none_fields(self):
        """Test that None fields in update don't overwrite existing values."""
        meta = DatasetMetadata(
            id="test-id",
            workspace_id="ws-1",
            progress_message="Initial message",
            expected_count=1000,
        )

        update = DatasetStatusUpdate(
            status=DatasetStatus.COLLECTING,
            progress=0.5,
            # progress_message and expected_count are None
        )

        meta.apply_status_update(update)

        # These should be preserved since update had None
        assert meta.progress_message == "Initial message"
        assert meta.expected_count == 1000
