"""Characterization tests for the MCP dataset presenter.

`DatasetPresenter` renders LLM-facing text — wording is behaviourally
significant (it steers the agent), and integration tests assert on data flow,
not exact phrasing. These tests pin the exact output so a refactor that changes
wording fails loudly rather than silently shifting agent behaviour. The compact
JSON form (`to_json`) is pinned on its structural keys.
"""

import json

from fangorn.heartwood.enums import (
    SCHEMA_TABLE_NAME_LABEL,
    DatasetStatus,
    DataStructure,
    FillPattern,
    TableFormat,
)
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo
from fangorn.xylem.api.mcp.presenter import DatasetPresenter
from fangorn.xylem.domain.models import WorkspaceObjectMeta


def _meta(**kwargs) -> WorkspaceObjectMeta:
    defaults = dict(
        id="ds-1",
        workspace_id="ws-1",
        source="test",
        structure=DataStructure.STRUCTURED,
        table_format=TableFormat.PARQUET,
        status=DatasetStatus.COMPLETE,
        location="s3://bucket/ds-1.parquet",
        title="My Data",
    )
    defaults.update(kwargs)
    return WorkspaceObjectMeta(**defaults)


def _presenter() -> DatasetPresenter:
    return DatasetPresenter()


class TestToJson:
    def test_compact_summary_keys_and_count(self):
        payload = json.loads(_presenter().to_json([_meta(size=42)]))
        assert payload["showing"] == 1
        assert payload["total"] == 1
        ds = payload["datasets"][0]
        assert ds["id"] == "ds-1"
        assert ds["title"] == "My Data"
        assert ds["structure"] == "structured"
        assert ds["table_format"] == "parquet"
        assert ds["size"] == 42
        assert "is_spatial" in ds
        assert "is_temporal" in ds

    def test_empty_datasets(self):
        payload = json.loads(_presenter().to_json([]))
        assert payload == {"datasets": [], "showing": 0, "total": 0, "offset": 0}

    def test_pagination_hint_when_truncated(self):
        payload = json.loads(_presenter().to_json([_meta()], total=50, offset=0))
        assert payload["showing"] == 1
        assert payload["total"] == 50
        assert "pagination_hint" in payload
        assert "50" in payload["pagination_hint"]

    def test_no_pagination_hint_when_all_shown(self):
        payload = json.loads(_presenter().to_json([_meta()], total=1, offset=0))
        assert "pagination_hint" not in payload

    def test_pagination_hint_when_offset_beyond_total(self):
        payload = json.loads(_presenter().to_json([], total=30, offset=100))
        assert payload["showing"] == 0
        assert payload["total"] == 30
        assert "pagination_hint" in payload
        assert "beyond" in payload["pagination_hint"]


class TestToString:
    def test_queryable_dataset_line_exact(self):
        text = _presenter().to_string([_meta()], {})
        assert "- **My Data** (id: ds-1) [structured] [table: MyData] ✓" in text

    def test_never_exposes_storage_location(self):
        """The agent must never see the internal s3:// storage location."""
        text = _presenter().to_string([_meta()], {})
        assert "s3://" not in text
        assert "location" not in text

    def test_expired_marker(self):
        text = _presenter().to_string([_meta(data_expired=True)], {})
        assert "⚠️ expired" in text

    def test_latlon_coords_hint(self):
        meta = _meta(
            dimensions=Dimensions(
                spatial=SpatialInfo(latitude_column="lat", longitude_column="lon")
            )
        )
        text = _presenter().to_string([meta], {})
        assert "[coords: lon/lat]" in text

    def test_streaming_schema_preview_and_partition_hint(self):
        meta = _meta(id="stream-1", fill_pattern=FillPattern.STREAMING)
        text = _presenter().to_string(
            [meta], {"stream-1": ["year", "month", "vessel", "speed"]}
        )
        assert "[live/streaming]" in text
        assert "columns: year, month, vessel, speed" in text
        # Partition hint fires only for year/month/day/hour columns.
        assert "⚡ Partitioned by year, month —" in text
        assert "roots-platform-analytics_RunSQLQuery" in text

    def test_no_partition_hint_without_partition_columns(self):
        meta = _meta(id="stream-2", fill_pattern=FillPattern.STREAMING)
        text = _presenter().to_string([meta], {"stream-2": ["vessel", "speed"]})
        assert "Partitioned by" not in text

    def test_header_and_static_note(self):
        text = _presenter().to_string([_meta()], {})
        assert text.startswith(
            "Datasets in workspace (showing 1 of 1, most recent first):\n\n"
        )
        # Non-streaming → the GetDatasetSchema-first note.
        assert "**Note:** Call `xylem-workspace_GetDatasetSchema`" in text
        assert "then use `roots-platform-analytics_RunSQLQuery` for queries." in text

    def test_streaming_note_variant(self):
        meta = _meta(id="stream-1", fill_pattern=FillPattern.STREAMING)
        text = _presenter().to_string([meta], {"stream-1": ["year", "vessel"]})
        # Streaming present → the "query directly" tip instead.
        assert "**Tip:** Live/streaming datasets shown above" in text
        assert "No need to fetch this data from external" in text


class TestSearchToString:
    def test_with_query_shows_relevance_and_header(self):
        text = _presenter().search_to_string(
            [(_meta(), 0.873)], query="oil", primary_workspace_id="ws-1"
        )
        assert text.startswith("Found 1 dataset(s) matching 'oil':\n\n")
        assert "- **My Data** (id: ds-1) [structured] (relevance: 87%)" in text
        assert "Use `xylem-workspace_GetDatasetSchema`" in text

    def test_no_query_omits_relevance_and_shows_all(self):
        text = _presenter().search_to_string(
            [(_meta(), 1.0)], query=None, primary_workspace_id="ws-1"
        )
        assert "matching '(all)'" in text
        assert "relevance" not in text

    def test_foreign_workspace_labelled(self):
        meta = _meta(workspace_id="ws-2")
        text = _presenter().search_to_string(
            [(meta, 0.5)], query="x", primary_workspace_id="ws-1"
        )
        assert "[workspace: ws-2]" in text

    def test_primary_workspace_not_labelled(self):
        text = _presenter().search_to_string(
            [(_meta(), 0.5)], query="x", primary_workspace_id="ws-1"
        )
        assert "[workspace:" not in text


class TestSearchToJson:
    """search_to_json is the default SearchDatasets return — the agent's
    workspace.find indexes it directly (find(...)['datasets'][0]['id']), so it
    must be real JSON with stable keys, not prose."""

    def test_returns_indexable_json_with_matches(self):
        import json

        out = _presenter().search_to_json(
            [(_meta(), 0.873)], query="oil", primary_workspace_id="ws-1"
        )
        data = json.loads(out)  # must parse — the whole point of the fix
        assert data["count"] == 1
        m = data["datasets"][0]
        assert m["id"] == "ds-1"
        assert m["title"] == "My Data"
        assert m["relevance"] == 0.873

    def test_no_query_sets_relevance_none(self):
        import json

        data = json.loads(
            _presenter().search_to_json(
                [(_meta(), 1.0)], query=None, primary_workspace_id="ws-1"
            )
        )
        assert data["datasets"][0]["relevance"] is None

    def test_empty_results_is_empty_list_not_prose(self):
        import json

        data = json.loads(
            _presenter().search_to_json([], query="nope", primary_workspace_id="ws-1")
        )
        assert data["datasets"] == [] and data["count"] == 0

    def test_reports_has_more_when_the_page_is_capped(self):
        import json

        presenter = _presenter()
        capped = json.loads(
            presenter.search_to_json(
                [(_meta(), 1.0)], query="x", primary_workspace_id="ws-1", has_more=True
            )
        )
        whole = json.loads(
            presenter.search_to_json(
                [(_meta(), 1.0)], query="x", primary_workspace_id="ws-1"
            )
        )
        assert capped["has_more"] is True
        assert whole["has_more"] is False

    def test_prose_says_when_more_datasets_match(self):
        text = _presenter().search_to_string(
            [(_meta(), 0.5)], query="x", primary_workspace_id="ws-1", has_more=True
        )
        assert "more datasets match" in text

    def test_flags_foreign_workspace(self):
        import json

        data = json.loads(
            _presenter().search_to_json(
                [(_meta(workspace_id="ws-2"), 0.5)],
                query="x",
                primary_workspace_id="ws-1",
            )
        )
        assert data["datasets"][0]["is_primary_workspace"] is False


class TestSchemaToString:
    def test_includes_header_schema_and_sql_hint(self):
        text = _presenter().schema_to_string(
            ds_meta=_meta(size=42),
            dataset_id="ds-1",
            table_name="MyData",
            schema_table="col  type\nid   BIGINT",
            lat_col=None,
            lon_col=None,
        )
        assert "Dataset: My Data" in text
        assert f"{SCHEMA_TABLE_NAME_LABEL} MyData" in text
        assert "Records: 42" in text
        assert "id   BIGINT" in text
        assert 'use table_name "MyData"' in text

    def test_table_name_line_renders_from_the_shared_label(self):
        """The table-name label is a cross-package contract, not prose.

        ``workspace.schema()`` in the entmoot sandbox SDK parses the SQL table
        name back out of this rendered block (the name is not derivable from the
        opaque ``cedar-<hex>`` dataset id). The two services may not import each
        other, so ``SCHEMA_TABLE_NAME_LABEL`` in heartwood is the only thing
        binding renderer to parser — this pins that the presenter renders FROM
        that constant rather than a private literal, so re-wording the label
        moves both sides at once instead of silently yielding ``FROM None``.
        """
        text = _presenter().schema_to_string(
            ds_meta=_meta(size=42),
            dataset_id="ds-1",
            table_name="MyData",
            schema_table="",
            lat_col=None,
            lon_col=None,
        )

        assert f"{SCHEMA_TABLE_NAME_LABEL} MyData" in text

    def test_never_exposes_storage_location(self):
        """Schema text addresses datasets by table_name, never the s3 path."""
        text = _presenter().schema_to_string(
            ds_meta=_meta(size=42),
            dataset_id="ds-1",
            table_name="MyData",
            schema_table="col  type\nid   BIGINT",
            lat_col=None,
            lon_col=None,
        )
        assert "s3://" not in text
        assert "Location:" not in text

    def test_streaming_fill_line(self):
        text = _presenter().schema_to_string(
            ds_meta=_meta(fill_pattern=FillPattern.STREAMING),
            dataset_id="ds-1",
            table_name="MyData",
            schema_table="",
            lat_col=None,
            lon_col=None,
        )
        assert "Fill Pattern: streaming (continuously updated)" in text

    def test_latlon_hint_when_no_geometry(self):
        text = _presenter().schema_to_string(
            ds_meta=_meta(),
            dataset_id="ds-1",
            table_name="MyData",
            schema_table="",
            lat_col="lat",
            lon_col="lon",
        )
        assert "ST_Point(lon, lat)" in text


class TestClassifySchemaError:
    def test_missing_files(self):
        code, msg = _presenter().classify_schema_error(
            "ds-1", Exception("No files found at path")
        )
        assert code == ErrorCode.DATA_UNAVAILABLE
        assert "ds-1" in msg
        assert "not found" in msg

    def test_missing_files_does_not_leak_location(self):
        """A not-found error must not echo the internal storage path."""
        code, msg = _presenter().classify_schema_error(
            "ds-1", Exception("No files found at path")
        )
        assert "s3://" not in msg
        assert "location" not in msg.lower()

    def test_permission(self):
        code, msg = _presenter().classify_schema_error(
            "ds-1", Exception("Access Denied")
        )
        assert code == ErrorCode.PERMISSION_DENIED
        assert "Permission denied" in msg

    def test_timeout(self):
        code, msg = _presenter().classify_schema_error(
            "ds-1", Exception("Query timeout exceeded")
        )
        assert code == ErrorCode.TIMEOUT
        assert "Timeout reading dataset 'ds-1'" in msg

    def test_fallback_includes_raw_error(self):
        code, msg = _presenter().classify_schema_error(
            "ds-1", Exception("weird duckdb panic")
        )
        assert code == ErrorCode.UNKNOWN
        assert "Error reading schema for dataset 'ds-1'" in msg
        assert "weird duckdb panic" in msg
