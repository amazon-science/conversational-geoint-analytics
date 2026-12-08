"""Tests for xylem domain dataset models."""

import pytest

from fangorn.heartwood.enums import DatasetStatus, DataStructure
from fangorn.xylem.domain.models import WorkspaceObjectMeta

# ============================================================================
# WorkspaceObjectMeta Tests
# ============================================================================


class TestDatasetMeta:
    def test_basic_creation(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
            title="Test Dataset",
        )
        assert meta.id == "ds-1"
        assert meta.workspace_id == "ws-test"
        assert meta.structure == DataStructure.STRUCTURED

    def test_info_generated_on_creation(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
            title="Test Dataset",
        )
        assert meta.info is not None
        assert "ds-1" in meta.info

    def test_info_includes_title(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
            title="My Dataset",
        )
        assert "My Dataset" in meta.info

    def test_info_includes_status(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
        )
        assert "pending" in meta.info

    def test_info_includes_description(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
            description="A test dataset",
        )
        assert "A test dataset" in meta.info

    def test_info_includes_error_when_failed(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
            status=DatasetStatus.FAILED,
            error_message="Connection timeout",
        )
        assert "Connection timeout" in meta.info

    def test_info_includes_mime_type_and_language(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.UNSTRUCTURED,
            mime_type="text/markdown",
            language="python",
        )
        assert "text/markdown" in meta.info
        assert "python" in meta.info

    def test_is_queryable_for_structured(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
        )
        assert meta.is_queryable is True

    def test_is_queryable_for_blob(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.BLOB,
        )
        assert meta.is_queryable is False

    def test_id_and_workspace_required(self):
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            WorkspaceObjectMeta(workspace_id="ws-test")
        with pytest.raises(ValidationError):
            WorkspaceObjectMeta(id="ds-1")

    def test_from_json_roundtrip(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
        )
        json_str = meta.model_dump_json()
        restored = WorkspaceObjectMeta.model_validate_json(json_str)
        assert isinstance(restored, WorkspaceObjectMeta)
        assert restored.id == "ds-1"

    def test_parent_dataset_ids_default(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
        )
        assert meta.parent_dataset_ids == []

    def test_parent_dataset_ids_with_lineage(self):
        meta = WorkspaceObjectMeta(
            id="ds-derived",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
            parent_dataset_ids=["ds-1", "ds-2"],
        )
        assert len(meta.parent_dataset_ids) == 2


# ============================================================================
# table_name Tests
# ============================================================================


class TestTableName:
    def test_table_name_from_title(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
            title="My Test Table",
        )
        assert "My" in meta.table_name
        assert "Test" in meta.table_name
        assert "Table" in meta.table_name

    def test_table_name_from_id(self):
        meta = WorkspaceObjectMeta(
            id="test-id",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
        )
        assert meta.table_name is not None
        assert len(meta.table_name) > 0

    def test_table_name_handles_special_chars(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
            title="my-data-set",
        )
        assert meta.table_name is not None
        assert len(meta.table_name) > 0

    def test_table_name_strips_parentheses(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
            title="SQL Query Result (42 rows)",
        )
        assert meta.table_name == "SQLQueryResult42Rows"

    def test_table_name_strips_brackets(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
            title="Dataset [v2.1]",
        )
        assert meta.table_name == "DatasetV21"

    def test_table_name_strips_all_special(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
            title="@#$%",
        )
        assert meta.table_name == "Dataset"

    def test_table_name_preserves_valid_chars(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
            title="My-Data Set_123",
        )
        assert meta.table_name == "MyDataSet123"

    def test_table_name_works_for_spatial(self):
        meta = WorkspaceObjectMeta(
            id="ds-1",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
            title="Spatial Data",
        )
        assert meta.table_name is not None
