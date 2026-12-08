"""Tests for the workspace object model (WorkspaceObject + WorkspaceRef)."""

import json

import pytest

from fangorn.heartwood.enums import (
    DatasetStatus,
    DataStructure,
    FillPattern,
    TableFormat,
)
from fangorn.heartwood.models.dimensions import TabularInfo
from fangorn.heartwood.models.workspace_object import (
    Annotation,
    Dimensions,
    ObjectProvenance,
    SpatialInfo,
    TemporalInfo,
    WorkspaceObject,
    WorkspaceRef,
)

# ---------------------------------------------------------------------------
# Enum tests
# ---------------------------------------------------------------------------


class TestDataStructure:
    def test_values(self):
        assert DataStructure.STRUCTURED.value == "structured"
        assert DataStructure.UNSTRUCTURED.value == "unstructured"
        assert DataStructure.BLOB.value == "blob"

    def test_is_queryable(self):
        assert DataStructure.STRUCTURED.is_queryable is True
        assert DataStructure.UNSTRUCTURED.is_queryable is False
        assert DataStructure.BLOB.is_queryable is False

    def test_is_processable(self):
        assert DataStructure.BLOB.is_processable is True
        assert DataStructure.STRUCTURED.is_processable is False
        assert DataStructure.UNSTRUCTURED.is_processable is False


class TestTableFormat:
    def test_values(self):
        assert TableFormat.PARQUET.value == "parquet"
        assert TableFormat.ICEBERG.value == "iceberg"


# ---------------------------------------------------------------------------
# Fixtures — representative objects for each structural type
# ---------------------------------------------------------------------------


@pytest.fixture
def spatial_structured():
    """STRUCTURED + spatial vector features (e.g. ESRI query to Iceberg)."""
    return WorkspaceObject(
        id="query-abc123",
        workspace_id="ws-xyz",
        title="Building Footprints",
        structure=DataStructure.STRUCTURED,
        mime_type="application/vnd.apache.parquet",
        table_format=TableFormat.ICEBERG,
        location="s3://warehouse/ws_xyz/roots_esri_query_abc123",
        dimensions=Dimensions(
            tabular=TabularInfo(
                columns=[
                    {"name": "objectid", "type": "int64"},
                    {"name": "name", "type": "string"},
                    {"name": "area_sqm", "type": "float64"},
                    {"name": "geometry", "type": "geometry"},
                ],
                identity_column="objectid",
            ),
            spatial=SpatialInfo(
                crs="EPSG:4326",
                extent=[-122.5, 37.7, -122.3, 37.9],
                geometry_column="geometry",
            ),
        ),
        size=1200,
        status=DatasetStatus.COMPLETE,
        provenance=ObjectProvenance(source="roots-geospatial-esri"),
    )


@pytest.fixture
def latlon_structured():
    """STRUCTURED with lat/lon columns but no geometry column."""
    return WorkspaceObject(
        id="import-stations",
        workspace_id="ws-x",
        title="Weather Stations",
        structure=DataStructure.STRUCTURED,
        mime_type="application/vnd.apache.parquet",
        table_format=TableFormat.PARQUET,
        location="s3://bucket/ws_x/import-stations.parquet",
        dimensions=Dimensions(
            tabular=TabularInfo(
                columns=[
                    {"name": "station_id", "type": "string"},
                    {"name": "lat", "type": "float64"},
                    {"name": "lon", "type": "float64"},
                    {"name": "temperature", "type": "float64"},
                ],
                identity_column="station_id",
            ),
            spatial=SpatialInfo(
                crs="EPSG:4326",
                latitude_column="lat",
                longitude_column="lon",
            ),
        ),
        size=50,
        status=DatasetStatus.COMPLETE,
        provenance=ObjectProvenance(source="user-upload"),
    )


@pytest.fixture
def tabular_structured():
    """STRUCTURED without spatial (plain analytics)."""
    return WorkspaceObject(
        id="agg-result-456",
        workspace_id="ws-x",
        title="Event Counts by Category",
        structure=DataStructure.STRUCTURED,
        mime_type="application/vnd.apache.parquet",
        table_format=TableFormat.PARQUET,
        location="s3://bucket/ws_x/agg-result-456.parquet",
        # An aggregation has no per-row identity — queryable but NOT tabular.
        size=10,
        status=DatasetStatus.COMPLETE,
        provenance=ObjectProvenance(source="roots-platform-analytics"),
    )


@pytest.fixture
def streaming_iceberg():
    """STRUCTURED + spatial + temporal + streaming (AIS Kafka feed)."""
    return WorkspaceObject(
        id="ais-feed-20260410",
        workspace_id="ws-ops",
        title="AIS Vessel Positions",
        structure=DataStructure.STRUCTURED,
        mime_type="application/vnd.apache.parquet",
        table_format=TableFormat.ICEBERG,
        fill_pattern=FillPattern.STREAMING,
        location="s3://warehouse/ws_ops/ais_feed",
        table_name="ws_ops.ais_feed_20260410",
        dimensions=Dimensions(
            tabular=TabularInfo(
                columns=[
                    {"name": "mmsi", "type": "int64"},
                    {"name": "timestamp", "type": "timestamp[us]"},
                    {"name": "speed", "type": "float64"},
                    {"name": "heading", "type": "float64"},
                    {"name": "geometry", "type": "geometry"},
                ],
                identity_column="mmsi",
            ),
            spatial=SpatialInfo(
                crs="EPSG:4326",
                extent=[-180, -90, 180, 90],
                geometry_column="geometry",
            ),
            temporal=TemporalInfo(
                timestamp_column="timestamp",
            ),
        ),
        size=0,
        status=DatasetStatus.COLLECTING,
        provenance=ObjectProvenance(source="flink-ais-pipeline"),
    )


@pytest.fixture
def markdown_unstructured():
    """UNSTRUCTURED markdown report."""
    return WorkspaceObject(
        id="report-001",
        workspace_id="ws-x",
        title="Operational Assessment Q2",
        structure=DataStructure.UNSTRUCTURED,
        mime_type="text/markdown",
        location="s3://bucket/ws_x/report-001.md",
        size=4200,
        status=DatasetStatus.COMPLETE,
        provenance=ObjectProvenance(source="agent-synthesis"),
    )


@pytest.fixture
def pdf_blob():
    """BLOB PDF document."""
    return WorkspaceObject(
        id="ops-plan-upload",
        workspace_id="ws-x",
        title="Operation Cedar Ridge Plan",
        structure=DataStructure.BLOB,
        mime_type="application/pdf",
        location="s3://bucket/ws_x/ops-plan.pdf",
        size=2_400_000,
        status=DatasetStatus.COMPLETE,
        provenance=ObjectProvenance(source="user-upload"),
    )


@pytest.fixture
def geotiff_blob():
    """BLOB + spatial (GeoTIFF satellite imagery)."""
    return WorkspaceObject(
        id="sentinel-tile",
        workspace_id="ws-x",
        title="Sentinel-2 B04 Red Band",
        structure=DataStructure.BLOB,
        mime_type="image/tiff",
        location="s3://bucket/ws_x/sentinel-B04.tif",
        dimensions=Dimensions(
            spatial=SpatialInfo(
                crs="EPSG:32610",
                extent=[500000, 4100000, 610000, 4210000],
            ),
        ),
        size=120_000_000,
        status=DatasetStatus.COMPLETE,
        provenance=ObjectProvenance(source="user-upload"),
    )


# ---------------------------------------------------------------------------
# WorkspaceObject tests
# ---------------------------------------------------------------------------


class TestWorkspaceObjectCreation:
    def test_structured_spatial(self, spatial_structured):
        obj = spatial_structured
        assert obj.structure == DataStructure.STRUCTURED
        assert obj.table_format == TableFormat.ICEBERG
        assert obj.dimensions.spatial.geometry_column == "geometry"
        assert obj.dimensions.spatial.crs == "EPSG:4326"

    def test_unstructured_defaults(self, markdown_unstructured):
        obj = markdown_unstructured
        assert obj.table_format is None
        assert obj.dimensions is None

    def test_blob_defaults(self, pdf_blob):
        assert pdf_blob.table_format is None
        assert pdf_blob.dimensions is None or pdf_blob.dimensions.tabular is None

    def test_default_status(self):
        obj = WorkspaceObject(
            id="x",
            workspace_id="ws",
            title="Test",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            table_format=TableFormat.PARQUET,
            location="s3://b/k",
        )
        assert obj.status == DatasetStatus.PENDING
        assert obj.fill_pattern == FillPattern.SNAPSHOT


class TestResolvedTableName:
    def test_explicit_table_name(self, streaming_iceberg):
        assert streaming_iceberg.resolved_table_name == "ws_ops.ais_feed_20260410"

    def test_derived_from_title(self, spatial_structured):
        assert spatial_structured.table_name is None
        assert spatial_structured.resolved_table_name == "building_footprints"

    def test_special_characters(self):
        obj = WorkspaceObject(
            id="x",
            workspace_id="ws",
            title="WFS Query: buildings (2026)",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://b/k",
        )
        assert obj.resolved_table_name == "wfs_query_buildings_2026"


class TestComputedCapabilities:
    def test_tabular_from_declared_dimension(self, spatial_structured):
        assert spatial_structured.is_tabular is True

    def test_not_tabular(self, tabular_structured, markdown_unstructured, pdf_blob):
        """No tabular axis without a declared schema and row identity."""
        assert tabular_structured.is_tabular is False
        assert markdown_unstructured.is_tabular is False
        assert pdf_blob.is_tabular is False

    def test_spatial_from_geometry_column(self, spatial_structured):
        assert spatial_structured.is_spatial is True

    def test_spatial_from_latlon(self, latlon_structured):
        assert latlon_structured.is_spatial is True

    def test_spatial_from_crs_only(self, geotiff_blob):
        assert geotiff_blob.is_spatial is True

    def test_not_spatial(self, tabular_structured, markdown_unstructured, pdf_blob):
        assert tabular_structured.is_spatial is False
        assert markdown_unstructured.is_spatial is False
        assert pdf_blob.is_spatial is False

    def test_temporal_from_streaming(self, streaming_iceberg):
        assert streaming_iceberg.is_temporal is True

    def test_temporal_from_declared_info(self):
        """Producers declare temporal capability explicitly."""
        obj = WorkspaceObject(
            id="x",
            workspace_id="ws",
            title="Events",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://b/k",
            dimensions=Dimensions(
                temporal=TemporalInfo(
                    timestamp_column="occurred_at",
                    time_range=["2026-01-01", "2026-03-31"],
                ),
            ),
        )
        assert obj.is_temporal is True

    def test_timestamp_column_without_declaration_not_temporal(self):
        """Timestamp columns alone don't make an object temporal — producer must declare."""
        obj = WorkspaceObject(
            id="x",
            workspace_id="ws",
            title="Events",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://b/k",
            dimensions=Dimensions(
                tabular=TabularInfo(
                    columns=[
                        {"name": "event_id", "type": "string"},
                        {"name": "occurred_at", "type": "timestamp[us]"},
                    ],
                    identity_column="event_id",
                ),
            ),
        )
        assert obj.is_temporal is False

    def test_not_temporal(self, tabular_structured, markdown_unstructured):
        assert tabular_structured.is_temporal is False
        assert markdown_unstructured.is_temporal is False

    def test_queryable(self, spatial_structured, tabular_structured):
        assert spatial_structured.is_queryable is True
        assert tabular_structured.is_queryable is True

    def test_not_queryable(self, markdown_unstructured, pdf_blob, geotiff_blob):
        assert markdown_unstructured.is_queryable is False
        assert pdf_blob.is_queryable is False
        assert geotiff_blob.is_queryable is False

    def test_managed(self, spatial_structured, streaming_iceberg):
        assert spatial_structured.is_managed is True
        assert streaming_iceberg.is_managed is True

    def test_not_managed(self, tabular_structured, markdown_unstructured):
        assert tabular_structured.is_managed is False
        assert markdown_unstructured.is_managed is False

    def test_streaming(self, streaming_iceberg):
        assert streaming_iceberg.is_streaming is True

    def test_not_streaming(self, spatial_structured, markdown_unstructured):
        assert spatial_structured.is_streaming is False
        assert markdown_unstructured.is_streaming is False

    def test_processable(self, pdf_blob, geotiff_blob):
        assert pdf_blob.is_processable is True
        assert geotiff_blob.is_processable is True

    def test_not_processable(self, spatial_structured, markdown_unstructured):
        assert spatial_structured.is_processable is False
        assert markdown_unstructured.is_processable is False

    def test_all_five_capabilities(self, streaming_iceberg):
        """AIS feed should have all five: spatial, temporal, queryable, managed, streaming."""
        obj = streaming_iceberg
        assert obj.is_spatial is True
        assert obj.is_temporal is True
        assert obj.is_queryable is True
        assert obj.is_managed is True
        assert obj.is_streaming is True


class TestWorkspaceObjectMethods:
    def test_to_mcp_response(self, spatial_structured):
        response = spatial_structured.to_mcp_response("Created 1200 features")
        assert len(response) == 2
        assert response[0].text == "Created 1200 features"
        parsed = json.loads(response[1].text)
        assert parsed["id"] == "query-abc123"
        assert parsed["structure"] == "structured"
        assert parsed["mime_type"] == "application/vnd.apache.parquet"
        assert parsed["table_format"] == "iceberg"
        assert parsed["dimensions"]["spatial"]["geometry_column"] == "geometry"

    def test_empty_result(self):
        obj = WorkspaceObject.empty_result(
            id="tc-999",
            workspace_id="ws-x",
            source="roots-geospatial-esri",
            title="No Results",
            query_extent="POLYGON((-122.5 37.5, -122.5 38.5, -121.5 38.5, -121.5 37.5, -122.5 37.5))",
            query_time_window=["2026-01-01", "2026-03-31"],
        )
        assert obj.status == DatasetStatus.EMPTY
        assert obj.structure == DataStructure.STRUCTURED
        assert obj.size == 0
        assert obj.dimensions.spatial.query_extent is not None
        assert obj.dimensions.temporal.query_time_window == [
            "2026-01-01",
            "2026-03-31",
        ]
        assert obj.is_queryable is True
        assert obj.is_spatial is True  # SpatialInfo present for query context
        assert obj.is_temporal is True  # TemporalInfo present for query context

    def test_serialization_roundtrip(self, spatial_structured):
        dumped = spatial_structured.model_dump()
        restored = WorkspaceObject.model_validate(dumped)
        assert restored.id == spatial_structured.id
        assert restored.structure == spatial_structured.structure
        assert restored.table_format == spatial_structured.table_format
        assert restored.is_spatial == spatial_structured.is_spatial

    def test_json_roundtrip(self, streaming_iceberg):
        json_str = streaming_iceberg.model_dump_json()
        restored = WorkspaceObject.model_validate_json(json_str)
        assert restored.fill_pattern == FillPattern.STREAMING
        assert restored.is_streaming is True


# ---------------------------------------------------------------------------
# WorkspaceRef tests
# ---------------------------------------------------------------------------


class TestWorkspaceRefProjection:
    def test_spatial_projection(self, spatial_structured):
        ref = spatial_structured.ref
        assert ref.id == "query-abc123"
        assert ref.structure == DataStructure.STRUCTURED
        assert ref.table_format == TableFormat.ICEBERG
        assert ref.table_name == "building_footprints"
        assert ref.dimensions.spatial.geometry_column == "geometry"
        assert ref.dimensions.spatial.crs == "EPSG:4326"
        assert ref.dimensions.tabular is not None
        assert len(ref.dimensions.tabular.columns) == 4
        assert ref.dimensions.tabular.identity_column == "objectid"

    def test_unstructured_projection(self, markdown_unstructured):
        ref = markdown_unstructured.ref
        assert ref.structure == DataStructure.UNSTRUCTURED
        assert ref.mime_type == "text/markdown"
        assert ref.table_format is None
        assert ref.dimensions is None
        assert ref.is_queryable is False

    def test_blob_projection(self, geotiff_blob):
        ref = geotiff_blob.ref
        assert ref.structure == DataStructure.BLOB
        assert ref.is_spatial is True
        assert ref.is_processable is True
        assert ref.dimensions.spatial.crs == "EPSG:32610"

    def test_explicit_table_name_preserved(self, streaming_iceberg):
        ref = streaming_iceberg.ref
        assert ref.table_name == "ws_ops.ais_feed_20260410"

    def test_a_capped_object_projects_its_cap(self, spatial_structured):
        capped = spatial_structured.model_copy(update={"truncated": True, "row_cap": 5})

        assert capped.ref.truncated is True
        assert capped.ref.row_cap == 5

    def test_an_uncapped_object_is_not_truncated(self, spatial_structured):
        assert spatial_structured.ref.truncated is False
        assert spatial_structured.ref.row_cap is None

    def test_ref_is_workspace_ref(self, spatial_structured):
        ref = spatial_structured.ref
        assert isinstance(ref, WorkspaceRef)
        assert ref.id == spatial_structured.id


class TestWorkspaceRefFromMetadata:
    def test_with_title(self):
        ref = WorkspaceRef.from_metadata(
            dataset_id="ds-001",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            table_format=TableFormat.PARQUET,
            title="My Dataset",
            dimensions=Dimensions(spatial=SpatialInfo(crs="EPSG:4326")),
        )
        assert ref.id == "ds-001"
        assert ref.table_name == "my_dataset"
        assert ref.is_queryable is True
        assert ref.is_spatial is True

    def test_table_name_from_id(self):
        ref = WorkspaceRef.from_metadata(
            dataset_id="roots-esri-query-abc123",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
        )
        assert ref.table_name == "roots_esri_query_abc123"

    def test_explicit_table_name(self):
        ref = WorkspaceRef.from_metadata(
            dataset_id="ds-001",
            structure=DataStructure.BLOB,
            mime_type="application/pdf",
            table_name="ops_plan",
        )
        assert ref.table_name == "ops_plan"
        assert ref.is_processable is True

    def test_with_dimensions(self):
        ref = WorkspaceRef.from_metadata(
            dataset_id="ds-geo",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            table_format=TableFormat.ICEBERG,
            title="Features",
            dimensions=Dimensions(
                spatial=SpatialInfo(
                    geometry_column="geometry",
                    crs="EPSG:4326",
                    extent=[-122.5, 37.7, -122.3, 37.9],
                ),
            ),
        )
        assert ref.is_spatial is True
        assert ref.is_managed is True


class TestWorkspaceRefCapabilities:
    def test_ref_is_tabular_mirrors_object(self, spatial_structured):
        ref = spatial_structured.ref
        assert ref.is_tabular == spatial_structured.is_tabular is True

    def test_capabilities_mirror_object(self, spatial_structured):
        ref = spatial_structured.ref
        assert ref.is_spatial == spatial_structured.is_spatial
        assert ref.is_queryable == spatial_structured.is_queryable
        assert ref.is_managed == spatial_structured.is_managed

    def test_temporal_from_declared_info(self):
        ref = WorkspaceRef(
            id="x",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://b/k",
            table_name="events",
            dimensions=Dimensions(
                temporal=TemporalInfo(
                    timestamp_column="ts",
                    time_range=["2026-01-01", "2026-03-31"],
                ),
            ),
        )
        assert ref.is_temporal is True

    def test_not_temporal_without_declaration(self):
        """Datetime columns or query_time_window don't imply temporal without declaration."""
        ref = WorkspaceRef(
            id="x",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://b/k",
            table_name="events",
            dimensions=Dimensions(
                tabular=TabularInfo(
                    columns=[
                        {"name": "event_id", "type": "string"},
                        {"name": "ts", "type": "datetime"},
                    ],
                    identity_column="event_id",
                ),
            ),
        )
        assert ref.is_temporal is False

    def test_serialization_roundtrip(self, spatial_structured):
        ref = spatial_structured.ref
        dumped = ref.model_dump()
        restored = WorkspaceRef.model_validate(dumped)
        assert restored.id == ref.id
        assert restored.structure == ref.structure
        assert restored.table_format == ref.table_format
        assert restored.dimensions.spatial.geometry_column == "geometry"


# ---------------------------------------------------------------------------
# WorkspaceRef.context tests
# ---------------------------------------------------------------------------


class TestWorkspaceRefContext:
    def test_structured_spatial_context(self, spatial_structured):
        ctx = spatial_structured.ref.context
        assert "[query-abc123] Building Footprints" in ctx
        assert "table: building_footprints (iceberg)" in ctx
        assert "tabular" in ctx
        assert "spatial" in ctx
        assert "queryable" in ctx
        assert "managed" in ctx
        assert "objectid:int64" in ctx
        assert "geometry:geometry" in ctx
        assert "s3://" not in ctx

    def test_unstructured_context(self, markdown_unstructured):
        ctx = markdown_unstructured.ref.context
        assert "[report-001]" in ctx
        assert "type: unstructured (text/markdown)" in ctx
        assert "queryable" not in ctx
        assert "s3://" not in ctx

    def test_blob_context(self, pdf_blob):
        ctx = pdf_blob.ref.context
        assert "type: blob (application/pdf)" in ctx
        assert "processable" in ctx
        assert "s3://" not in ctx

    def test_spatial_blob_context(self, geotiff_blob):
        ctx = geotiff_blob.ref.context
        assert "spatial" in ctx
        assert "processable" in ctx
        assert "EPSG:32610" in ctx

    def test_streaming_context(self, streaming_iceberg):
        ctx = streaming_iceberg.ref.context
        assert "table: ws_ops.ais_feed_20260410 (iceberg)" in ctx
        assert "spatial" in ctx
        assert "temporal" in ctx
        assert "queryable" in ctx
        assert "managed" in ctx

    def test_annotations_in_context(self):
        obj = WorkspaceObject(
            id="enriched-001",
            workspace_id="ws-x",
            title="Intel Report",
            structure=DataStructure.UNSTRUCTURED,
            mime_type="text/markdown",
            location="s3://b/k",
            annotations=[
                Annotation(key="entity:vessel", value="12"),
                Annotation(key="topic", value="maritime_security"),
            ],
        )
        ctx = obj.ref.context
        assert "entity:vessel: 12" in ctx
        assert "topic: maritime_security" in ctx

    def test_lineage_in_context(self):
        obj = WorkspaceObject(
            id="derived-001",
            workspace_id="ws-x",
            title="Joined",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://b/k",
            provenance=ObjectProvenance(
                source="roots-geospatial-geoprocessing",
                parent_ids=["src-a", "src-b"],
            ),
        )
        ctx = obj.ref.context
        assert "derived_from: src-a, src-b" in ctx

    def test_location_never_exposed(self, spatial_structured, streaming_iceberg):
        for obj in [spatial_structured, streaming_iceberg]:
            ctx = obj.ref.context
            assert "s3://" not in ctx
            assert obj.location not in ctx


# ---------------------------------------------------------------------------
# Dimensions tests
# ---------------------------------------------------------------------------


class TestDimensions:
    def test_spatial_overlap(self):
        a = SpatialInfo(extent=[-122.5, 37.7, -122.3, 37.9])
        b = SpatialInfo(extent=[-122.4, 37.8, -122.2, 38.0])
        assert a.overlaps(b) is True

    def test_spatial_no_overlap(self):
        a = SpatialInfo(extent=[-122.5, 37.7, -122.3, 37.9])
        b = SpatialInfo(extent=[10.0, 50.0, 11.0, 51.0])
        assert a.overlaps(b) is False

    def test_spatial_unknown_extent_assumes_overlap(self):
        a = SpatialInfo(extent=[-122.5, 37.7, -122.3, 37.9])
        b = SpatialInfo()  # No extent
        assert a.overlaps(b) is True

    def test_spatial_contains_point(self):
        s = SpatialInfo(extent=[-122.5, 37.7, -122.3, 37.9])
        assert s.contains_point(-122.4, 37.8) is True
        assert s.contains_point(0.0, 0.0) is False

    def test_temporal_overlap(self):
        a = TemporalInfo(time_range=["2026-01-01", "2026-06-30"])
        b = TemporalInfo(time_range=["2026-03-01", "2026-12-31"])
        assert a.overlaps(b) is True

    def test_temporal_no_overlap(self):
        a = TemporalInfo(time_range=["2026-01-01", "2026-03-31"])
        b = TemporalInfo(time_range=["2026-06-01", "2026-12-31"])
        assert a.overlaps(b) is False

    def test_dimensions_axes(self):
        d = Dimensions(
            spatial=SpatialInfo(),
            temporal=TemporalInfo(),
        )
        assert d.axes == ["spatial", "temporal"]

    def test_dimensions_axes_partial(self):
        d = Dimensions(spatial=SpatialInfo())
        assert d.axes == ["spatial"]

    def test_dimensions_overlaps(self):
        d1 = Dimensions(
            spatial=SpatialInfo(extent=[-122.5, 37.7, -122.3, 37.9]),
            temporal=TemporalInfo(time_range=["2026-01-01", "2026-06-30"]),
        )
        d2 = Dimensions(
            spatial=SpatialInfo(extent=[-122.4, 37.8, -122.2, 38.0]),
            temporal=TemporalInfo(time_range=["2026-06-01", "2026-12-31"]),
        )
        result = d1.overlaps(d2)
        assert result["spatial"] is True
        assert result["temporal"] is True  # Ranges touch at June

    def test_dimensions_summary(self):
        d = Dimensions(
            spatial=SpatialInfo(extent=[-122.5, 37.7, -122.3, 37.9]),
            temporal=TemporalInfo(time_range=["2026-01-01", "2026-06-30"]),
        )
        assert "spatial" in d.summary
        assert "temporal" in d.summary

    def test_dimensions_projected_to_ref(self):
        dims = Dimensions(
            spatial=SpatialInfo(
                crs="EPSG:4326",
                geometry_column="geometry",
                extent=[-122.5, 37.7, -122.3, 37.9],
            ),
            temporal=TemporalInfo(
                timestamp_column="ts",
                time_range=["2026-01-01", "2026-06-30"],
            ),
        )
        obj = WorkspaceObject(
            id="x",
            workspace_id="ws",
            title="Test",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://b/k",
            dimensions=dims,
        )
        ref = obj.ref
        assert ref.is_spatial is True
        assert ref.is_temporal is True
        assert ref.dimensions.spatial.crs == "EPSG:4326"
        assert ref.dimensions.temporal.timestamp_column == "ts"


# ---------------------------------------------------------------------------
# ObjectProvenance tests
# ---------------------------------------------------------------------------


class TestObjectProvenance:
    def test_defaults(self):
        prov = ObjectProvenance()
        assert prov.source == ""
        assert prov.parent_ids == []
        assert prov.transformation is None
        assert prov.execution_id is None
        assert prov.query_timestamp is None
        assert prov.created_at is None

    def test_lineage_with_transformation(self):
        prov = ObjectProvenance(
            source="roots-geospatial-geoprocessing",
            parent_ids=["ds-001", "ds-002"],
            transformation="spatial_join",
            execution_id="exec-abc",
        )
        assert prov.parent_ids == ["ds-001", "ds-002"]
        assert prov.transformation == "spatial_join"

    def test_query_context_in_dimensions(self):
        """Query context (extent, time window) lives in dimensions, not provenance."""
        obj = WorkspaceObject(
            id="derived-001",
            workspace_id="ws-x",
            title="Joined Features",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            table_format=TableFormat.PARQUET,
            location="s3://b/k",
            dimensions=Dimensions(
                spatial=SpatialInfo(
                    query_extent="POLYGON((-122 37, -122 38, -121 38, -121 37, -122 37))",
                ),
                temporal=TemporalInfo(
                    query_time_window=["2026-01-01", "2026-06-30"],
                ),
            ),
            provenance=ObjectProvenance(
                source="roots-geospatial-geoprocessing",
                parent_ids=["src-a", "src-b"],
                transformation="spatial_join",
            ),
        )
        ref = obj.ref
        assert ref.parent_dataset_ids == ["src-a", "src-b"]
        assert ref.dimensions.spatial.query_extent is not None
        assert ref.dimensions.temporal.query_time_window == [
            "2026-01-01",
            "2026-06-30",
        ]

    def test_provenance_serialization_roundtrip(self):
        obj = WorkspaceObject(
            id="x",
            workspace_id="ws",
            title="Test",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://b/k",
            provenance=ObjectProvenance(
                source="roots-geospatial-esri",
                parent_ids=["p1"],
                transformation="buffer_500m",
            ),
        )
        restored = WorkspaceObject.model_validate_json(obj.model_dump_json())
        assert restored.provenance.source == "roots-geospatial-esri"
        assert restored.provenance.parent_ids == ["p1"]
        assert restored.provenance.transformation == "buffer_500m"


# ---------------------------------------------------------------------------
# Annotation tests
# ---------------------------------------------------------------------------


class TestAnnotation:
    def test_basic_annotation(self):
        ann = Annotation(key="entity:vessel", value="12")
        assert ann.key == "entity:vessel"
        assert ann.value == "12"
        assert ann.metadata is None

    def test_annotation_with_metadata(self):
        ann = Annotation(
            key="topic",
            value="maritime_security",
            metadata={"confidence": 0.92, "model": "classifier-v2"},
        )
        assert ann.metadata["confidence"] == 0.92

    def test_annotations_on_object(self):
        obj = WorkspaceObject(
            id="enriched-pdf-001",
            workspace_id="ws-x",
            title="Intel Report",
            structure=DataStructure.UNSTRUCTURED,
            mime_type="text/markdown",
            location="s3://b/k",
            annotations=[
                Annotation(key="entity:vessel", value="12"),
                Annotation(key="entity:person", value="3"),
                Annotation(key="topic", value="maritime_security"),
            ],
        )
        assert len(obj.annotations) == 3
        keys = [a.key for a in obj.annotations]
        assert "entity:vessel" in keys
        assert "topic" in keys

    def test_annotations_projected_to_ref(self):
        annotations = [
            Annotation(key="modality", value="sar"),
            Annotation(key="classification", value="unclassified"),
        ]
        obj = WorkspaceObject(
            id="x",
            workspace_id="ws",
            title="SAR Imagery Report",
            structure=DataStructure.UNSTRUCTURED,
            mime_type="text/markdown",
            location="s3://b/k",
            annotations=annotations,
        )
        ref = obj.ref
        assert ref.annotations is not None
        assert len(ref.annotations) == 2
        assert ref.annotations[0].key == "modality"

    def test_annotations_none_by_default(self):
        obj = WorkspaceObject(
            id="x",
            workspace_id="ws",
            title="Plain",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://b/k",
        )
        assert obj.annotations is None
        ref = obj.ref
        assert ref.annotations is None

    def test_annotations_serialization_roundtrip(self):
        obj = WorkspaceObject(
            id="x",
            workspace_id="ws",
            title="Test",
            structure=DataStructure.BLOB,
            mime_type="application/pdf",
            location="s3://b/k",
            annotations=[
                Annotation(
                    key="entity:location",
                    value="5",
                    metadata={"extractor": "ner-v3"},
                ),
            ],
        )
        restored = WorkspaceObject.model_validate_json(obj.model_dump_json())
        assert len(restored.annotations) == 1
        assert restored.annotations[0].key == "entity:location"
        assert restored.annotations[0].metadata["extractor"] == "ner-v3"
