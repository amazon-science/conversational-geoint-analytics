"""Tests for tool-invocation boundary DTOs.

Exercise the real DTO construction and serialization path
(``from_meta`` → ``as_tool_input`` → ``model_validate``) against actual
``WorkspaceObjectMeta`` objects, so the contract these DTOs encode is the
one the gateway actually relies on.
"""

from fangorn.heartwood.enums import DataStructure, TableFormat
from fangorn.heartwood.models import WorkspaceObject
from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo, TabularInfo
from fangorn.xylem.domain.models import (
    DatasetReceipt,
    ResolvedDatasetReference,
    ToolResultPersistence,
    build_dataset_summary,
)
from fangorn.xylem.domain.models.dataset import WorkspaceObjectMeta


def _make_meta(**kwargs) -> WorkspaceObjectMeta:
    defaults = dict(
        id="ds-1",
        workspace_id="ws-1",
        source="test-source",
        structure=DataStructure.STRUCTURED,
        table_format=TableFormat.PARQUET,
        location="s3://bucket/data.parquet",
        title="My Data",
    )
    defaults.update(kwargs)
    return WorkspaceObjectMeta(**defaults)


class TestResolvedDatasetReference:
    def test_from_meta_minimal(self):
        ref = ResolvedDatasetReference.from_meta(_make_meta(), "ws-1")
        assert ref.id == "ds-1"
        assert ref.workspace_id == "ws-1"
        assert ref.location == "s3://bucket/data.parquet"
        # table_name is the meta's query-safe (sanitized) table name
        assert ref.table_name == "MyData"
        assert ref.table_format == "parquet"

    def test_title_falls_back_to_id_when_unset(self):
        ref = ResolvedDatasetReference.from_meta(_make_meta(title=None), "ws-1")
        # title is None → falls back to id
        assert ref.title == "ds-1"
        # meta derives a sanitized table name from the id
        assert ref.table_name == "Ds1"

    def test_as_tool_input_omits_unset_optionals(self):
        ref = ResolvedDatasetReference.from_meta(_make_meta(), "ws-1")
        wire = ref.as_tool_input()
        # columns/dimensions unset → absent, not null
        assert "columns" not in wire
        assert "dimensions" not in wire
        # required fields always present
        assert wire["id"] == "ds-1"
        assert wire["location"] == "s3://bucket/data.parquet"

    def test_as_tool_input_includes_dimensions_and_columns(self):
        dims = Dimensions(
            tabular=TabularInfo(
                columns=[{"name": "geom", "type": "geometry"}],
                identity_column="geom",
            ),
            spatial=SpatialInfo(extent=[-1.0, -1.0, 1.0, 1.0]),
        )
        meta = _make_meta(dimensions=dims)
        wire = ResolvedDatasetReference.from_meta(meta, "ws-1").as_tool_input()
        assert wire["dimensions"]["tabular"]["columns"] == [
            {"name": "geom", "type": "geometry"}
        ]
        assert wire["dimensions"]["spatial"]["extent"] == [-1.0, -1.0, 1.0, 1.0]

    def test_tool_input_deserializes_into_workspace_object(self):
        """The wire shape must be consumable by a roots tool as a WorkspaceObject.

        This is the actual cross-service contract: the gateway emits
        ``as_tool_input()`` and a roots tool deserializes it.
        """
        dims = Dimensions(spatial=SpatialInfo(extent=[-1.0, -1.0, 1.0, 1.0]))
        meta = _make_meta(dimensions=dims)
        wire = ResolvedDatasetReference.from_meta(meta, "ws-1").as_tool_input()

        obj = WorkspaceObject.model_validate(wire)
        assert obj.id == "ds-1"
        assert obj.location == "s3://bucket/data.parquet"


class TestToolResultPersistence:
    def test_round_trip_through_our_serializer(self):
        original = ToolResultPersistence(
            datastore_ref="out-1",
            declared_parents=["ds-1", "ds-2"],
            artifact={"id": "out-1", "title": "Output"},
            result_summary=[{"type": "text", "text": "Dataset persisted: Output"}],
        )
        restored = ToolResultPersistence.model_validate(original.model_dump())
        assert restored == original

    def test_defaults_are_empty_not_none(self):
        result = ToolResultPersistence(datastore_ref="out-1")
        assert result.declared_parents == []
        assert result.result_summary == []
        assert result.artifact is None


class TestDatasetReceiptFromWorkspaceObject:
    """The receipt is a projection of the typed object, not the raw payload."""

    def test_projects_typed_fields(self):
        obj = WorkspaceObject(
            id="ds-1",
            workspace_id="ws-1",
            title="Features",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://bucket/ds-1.parquet",
            size=500,
            dimensions=Dimensions(
                tabular=TabularInfo(
                    columns=[{"name": "geom", "type": "geometry"}],
                    identity_column="geom",
                ),
                spatial=SpatialInfo(extent=[-1.0, -2.0, 3.0, 4.0]),
            ),
        )
        receipt = DatasetReceipt.from_workspace_object(obj)
        assert receipt.dataset_id == "ds-1"
        assert receipt.title == "Features"
        # type comes from the typed structure enum, not a phantom dict key
        assert receipt.type_label == "structured"
        assert receipt.size == 500
        assert receipt.extent == [-1.0, -2.0, 3.0, 4.0]
        assert receipt.fields == ["geom"]

    def test_non_spatial_object_has_no_extent_or_fields(self):
        obj = WorkspaceObject(
            id="ds-2",
            workspace_id="ws-1",
            title="Blob",
            structure=DataStructure.BLOB,
            mime_type="application/octet-stream",
            location="s3://bucket/ds-2.bin",
            size=10,
        )
        receipt = DatasetReceipt.from_workspace_object(obj)
        assert receipt.extent is None
        assert receipt.fields is None
        # A BLOB leads with its mime type — "blob" alone tells the agent nothing
        # about whether a processor can handle the bytes.
        assert receipt.type_label == "binary (application/octet-stream)"
        assert receipt.is_binary is True
        assert receipt.location == "s3://bucket/ds-2.bin"

    def test_unstructured_object_is_a_document_not_a_table(self):
        obj = WorkspaceObject(
            id="render-1",
            workspace_id="ws-1",
            title="Rendered boundaries",
            structure=DataStructure.UNSTRUCTURED,
            mime_type="image/svg+xml",
            location="s3://bucket/render-1.svg",
            size=373,
        )
        receipt = DatasetReceipt.from_workspace_object(obj)
        assert receipt.is_document is True
        assert receipt.is_binary is False
        # Leads with the mime type: "unstructured" alone doesn't say it's an SVG.
        assert receipt.type_label == "document (image/svg+xml)"

    def test_structured_object_is_not_binary(self):
        obj = WorkspaceObject(
            id="ds-3",
            workspace_id="ws-1",
            title="Features",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://bucket/ds-3.parquet",
            size=42,
        )
        receipt = DatasetReceipt.from_workspace_object(obj)
        assert receipt.is_binary is False
        assert receipt.type_label == "structured"
        # location is only surfaced for binaries, which have no read tool.
        assert receipt.location is None


class TestBuildDatasetSummary:
    def test_includes_id_and_type_and_records(self):
        summary = build_dataset_summary(
            DatasetReceipt(
                dataset_id="ds-1", title="Features", size=500, type_label="structured"
            )
        )
        assert len(summary) == 1
        text = summary[0]["text"]
        assert "ds-1" in text
        assert "structured" in text
        assert "500" in text

    def test_extent_formatted_to_four_decimals(self):
        summary = build_dataset_summary(
            DatasetReceipt(
                dataset_id="ds-1",
                title="T",
                size=1,
                type_label="structured",
                extent=[-122.41945, 37.77490, -122.38, 37.80],
            )
        )
        text = summary[0]["text"]
        assert "extent" in text
        assert "-122.4194" in text

    def test_stays_under_budget(self):
        summary = build_dataset_summary(
            DatasetReceipt(
                dataset_id="ds-abc-123-long-identifier",
                title="ESRI Feature Query: Buildings in San Francisco Bay Area",
                size=15000,
                type_label="structured",
                extent=[-122.5167, 37.7083, -122.3556, 37.8117],
                fields=["objectid", "name", "type", "area", "perimeter"],
            )
        )
        assert len(summary[0]["text"]) < 500

    def test_binary_receipt_reports_bytes_not_records(self):
        """A BLOB's size is a byte count; calling it "records" misleads the agent.

        Regression: a 72,533-byte JPEG harvested from STAC was reported as
        "records: 72533" with an instruction to go query it — which a BLOB
        cannot satisfy (no rows; the REST content routes return 415). The
        receipt must not describe bytes as rows.

        The tool name is read from ``_DATASET_READ_TOOL`` rather than hardcoded:
        it changed under this test once already (PreviewDataset → RunSQLQuery,
        #632), and a stale literal here asserts against a string the code no
        longer emits, which passes while proving nothing.
        """
        from fangorn.xylem.domain.models.tool_io import _DATASET_READ_TOOL

        summary = build_dataset_summary(
            DatasetReceipt(
                dataset_id="blob-1",
                title="Sentinel thumbnail",
                size=72533,
                type_label="binary (image/jpeg)",
                is_binary=True,
                location="s3://bucket/ws-1/roots-geospatial-stac/blob-1.jpg",
            )
        )
        text = summary[0]["text"]
        assert "bytes: 72533" in text
        assert "records" not in text
        # Must not send the agent to a tool that cannot consume a binary.
        assert f"query this id with {_DATASET_READ_TOOL}" not in text
        assert f"cannot be queried with {_DATASET_READ_TOOL}" in text
        assert "s3://bucket/ws-1/roots-geospatial-stac/blob-1.jpg" in text

    def test_document_receipt_reports_bytes_and_no_sql_read(self):
        """An UNSTRUCTURED document's size is bytes and it has no rows either.

        Regression found on a live cluster: a 373-byte rendered SVG map came
        back as "records: 373 ... To work with the rows, query this id with
        RunSQLQuery" — wrong twice over, since 373 is a byte count and there is
        no table to query. Every artifacts.write report/markdown/SVG hit this
        too; the branch keyed on BLOB only, so UNSTRUCTURED fell through to the
        tabular wording.

        Unlike a BLOB, the content IS readable, so the receipt must say that
        rather than pointing at a processor tool.
        """
        from fangorn.xylem.domain.models.tool_io import _DATASET_READ_TOOL

        summary = build_dataset_summary(
            DatasetReceipt(
                dataset_id="render-1",
                title="Rendered boundaries",
                size=373,
                type_label="document (image/svg+xml)",
                is_document=True,
            )
        )
        text = summary[0]["text"]
        assert "bytes: 373" in text
        assert "records" not in text
        assert f"query this id with {_DATASET_READ_TOOL}" not in text
        assert f"cannot be queried with {_DATASET_READ_TOOL}" in text
        # A document is readable, so it must not be sent to a binary processor.
        assert "processing tool" not in text
        assert "Read its content" in text

    def test_binary_receipt_keeps_extent(self):
        """A BLOB still carries a footprint worth showing (the item's bbox)."""
        summary = build_dataset_summary(
            DatasetReceipt(
                dataset_id="blob-2",
                title="COG band",
                size=46717753,
                type_label="binary (image/tiff)",
                is_binary=True,
                extent=[8.9998, 44.1571, 10.3964, 45.1538],
            )
        )
        text = summary[0]["text"]
        assert "8.9998" in text
        assert "bytes: 46717753" in text

    def test_structured_receipt_still_points_at_read_tool(self):
        """The tabular path is unchanged — binaries are the only exception."""
        from fangorn.xylem.domain.models.tool_io import _DATASET_READ_TOOL

        summary = build_dataset_summary(
            DatasetReceipt(
                dataset_id="ds-1", title="T", size=5, type_label="structured"
            )
        )
        text = summary[0]["text"]
        assert "records: 5" in text
        assert f"query this id with {_DATASET_READ_TOOL}" in text

    def test_minimal_fields(self):
        summary = build_dataset_summary(DatasetReceipt(dataset_id="result-123"))
        assert len(summary) == 1
        text = summary[0]["text"]
        assert "result-123" in text
        assert len(text) < 200

    def test_receipt_steers_to_a_query_not_a_read_back(self):
        """The receipt names RunSQLQuery and frames the id as queryable.

        This string rides on EVERY persisted-dataset response, so it is what
        actually steers the agent to query the id (rows come back inline) rather
        than doing the separate read-back #632 exists to remove. Naming
        PreviewDataset here — or dropping the "query this id" framing — would
        silently re-teach that round-trip while unit CI stayed green, so both the
        tool name and the phrasing are pinned, not just the id/records fields.
        """
        summary = build_dataset_summary(
            DatasetReceipt(dataset_id="ds-1", title="Features", size=500)
        )
        text = summary[0]["text"]

        assert "RunSQLQuery" in text
        assert "query this id" in text
        # The read-back verb must not come back as agent-facing steering.
        assert "PreviewDataset" not in text

    def test_receipt_steering_tracks_the_read_tool_constant(self):
        """The emitted tool name comes from the constant, not a duplicated literal."""
        from fangorn.xylem.domain.models.tool_io import _DATASET_READ_TOOL

        text = build_dataset_summary(DatasetReceipt(dataset_id="ds-1"))[0]["text"]

        assert _DATASET_READ_TOOL in text


class TestTruncatedReceipt:
    """A capped result must say so in the receipt the chat agent reads."""

    @staticmethod
    def _obj(**kw) -> WorkspaceObject:
        return WorkspaceObject(
            id="ds-cap",
            workspace_id="ws-1",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://b/k",
            title="Capped",
            size=1000,
            **kw,
        )

    def test_receipt_projects_the_cap(self):
        receipt = DatasetReceipt.from_workspace_object(
            self._obj(truncated=True, row_cap=1000)
        )
        assert receipt.truncated is True
        assert receipt.row_cap == 1000

    def test_summary_names_the_cap_and_the_remedy(self):
        receipt = DatasetReceipt.from_workspace_object(
            self._obj(truncated=True, row_cap=1000)
        )
        text = build_dataset_summary(receipt)[0]["text"]
        assert "hit the per-query cap of 1000 rows" in text
        assert "TRUNCATED" in text

    def test_uncapped_summary_has_no_note(self):
        receipt = DatasetReceipt.from_workspace_object(self._obj())
        assert receipt.truncated is False
        assert "per-query cap" not in build_dataset_summary(receipt)[0]["text"]
