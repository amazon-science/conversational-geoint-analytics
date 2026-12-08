"""Tests for producer-declared identity in the storage layer.

Covers the shared dimension assembly (``build_dimensions``), the
persist-path re-forming (``finalize_dimensions``), and the feature-id
materialization in ``geojson_features_to_arrow``. The tabular axis is
whole or absent: it forms only when the written schema AND a row
identity (declared, or carried and surviving) are both known.
"""

import pyarrow as pa
import pytest

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.models import (
    Dimensions,
    SpatialInfo,
    TabularInfo,
    TemporalInfo,
    WorkspaceObject,
)
from fangorn.roots.core.arrow import geojson_features_to_arrow
from fangorn.roots.core.storage.base import build_dimensions, finalize_dimensions

_COLS = [
    {"name": "OBJECTID", "type": "int64"},
    {"name": "name", "type": "string"},
]


def _whole_tabular(identity: str = "OBJECTID") -> TabularInfo:
    return TabularInfo(columns=_COLS, identity_column=identity)


class TestBuildDimensions:
    def test_identity_and_columns_form_tabular(self):
        dims = build_dimensions(columns=_COLS, identity_column="OBJECTID")
        assert dims.tabular.identity_column == "OBJECTID"
        assert dims.tabular.columns == _COLS

    def test_columns_without_identity_form_tabular_without_identity(self):
        """Schema alone is a valid tabular claim — identity is optional."""
        dims = build_dimensions(columns=_COLS)
        assert dims.tabular is not None
        assert dims.tabular.identity_column is None
        assert len(dims.tabular.columns) == len(_COLS)

    def test_nothing_declared_returns_none(self):
        assert build_dimensions() is None

    def test_computed_spatial_wins_over_carried(self):
        base = Dimensions(
            spatial=SpatialInfo(latitude_column="lat", longitude_column="lon")
        )
        dims = build_dimensions(
            crs="EPSG:3857",
            geometry_column="geometry",
            extent=[0, 0, 1, 1],
            base=base,
        )
        assert dims.spatial.geometry_column == "geometry"
        assert dims.spatial.crs == "EPSG:3857"
        assert dims.spatial.latitude_column is None

    def test_carried_spatial_bindings_survive_in_written_columns(self):
        base = Dimensions(
            spatial=SpatialInfo(latitude_column="lat", longitude_column="lon")
        )
        dims = build_dimensions(
            crs="EPSG:4326",
            columns=[
                {"name": "lat", "type": "float64"},
                {"name": "lon", "type": "float64"},
            ],
            base=base,
        )
        assert dims.spatial.latitude_column == "lat"
        assert dims.spatial.longitude_column == "lon"

    def test_carried_spatial_dropped_when_columns_do_not_survive(self):
        base = Dimensions(
            spatial=SpatialInfo(latitude_column="lat", longitude_column="lon")
        )
        dims = build_dimensions(
            columns=[{"name": "value", "type": "float64"}],
            identity_column="value",
            base=base,
        )
        assert dims.spatial is None

    def test_a_carried_pair_keeps_the_input_frame_not_this_call_default(self):
        """``crs`` describes geometry this call wrote, and it wrote none.

        SegmentTracks and friends never pass one, so taking the default here
        would relabel a projected input's coordinates as degrees.
        """
        base = Dimensions(
            spatial=SpatialInfo(
                crs="EPSG:3857", latitude_column="lat", longitude_column="lon"
            )
        )
        dims = build_dimensions(
            columns=[
                {"name": "lat", "type": "float64"},
                {"name": "lon", "type": "float64"},
            ],
            base=base,
        )
        assert dims.spatial.crs == "EPSG:3857"

    def test_explicit_identity_wins_over_carried(self):
        base = Dimensions(tabular=_whole_tabular())
        dims = build_dimensions(
            columns=[{"name": "new_id", "type": "int64"}],
            identity_column="new_id",
            base=base,
        )
        assert dims.tabular.identity_column == "new_id"

    def test_carried_identity_survives_when_its_column_flows_through(self):
        base = Dimensions(tabular=_whole_tabular())
        dims = build_dimensions(columns=_COLS, base=base)
        assert dims.tabular.identity_column == "OBJECTID"

    def test_carried_identity_dropped_when_projected_away(self):
        base = Dimensions(tabular=_whole_tabular())
        dims = build_dimensions(columns=[{"name": "name", "type": "string"}], base=base)
        assert dims.tabular is not None
        assert dims.tabular.identity_column is None
        assert dims.tabular.columns == [{"name": "name", "type": "string"}]

    def test_carried_temporal_binding_survives(self):
        base = Dimensions(temporal=TemporalInfo(timestamp_column="ts"))
        dims = build_dimensions(
            columns=[{"name": "ts", "type": "timestamp[us]"}],
            base=base,
        )
        assert dims.temporal.timestamp_column == "ts"


class TestFinalizeDimensions:
    def _obj(self, dimensions: Dimensions | None = None) -> WorkspaceObject:
        return WorkspaceObject(
            id="ds-1",
            workspace_id="ws-1",
            title="T",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://b/k",
            dimensions=dimensions,
        )

    def test_reforms_tabular_from_written_schema_and_surviving_identity(self):
        obj = self._obj(Dimensions(tabular=_whole_tabular()))
        schema = pa.schema([
            ("OBJECTID", pa.int64()),
            ("score", pa.float64()),
            ("geometry", pa.string()),
        ])
        finalize_dimensions(obj, schema)
        tabular = obj.dimensions.tabular
        assert tabular.identity_column == "OBJECTID"
        assert [c["name"] for c in tabular.columns] == ["OBJECTID", "score"]

    def test_no_identity_still_forms_tabular_from_schema(self):
        obj = self._obj()
        finalize_dimensions(obj, pa.schema([("a", pa.int64())]))
        assert obj.dimensions.tabular is not None
        assert obj.dimensions.tabular.identity_column is None
        assert obj.dimensions.tabular.columns == [{"name": "a", "type": "int64"}]

    def test_identity_projected_away_drops_identity_keeps_tabular(self):
        obj = self._obj(Dimensions(tabular=_whole_tabular()))
        finalize_dimensions(obj, pa.schema([("score", pa.float64())]))
        assert obj.dimensions.tabular is not None
        assert obj.dimensions.tabular.identity_column is None

    def test_carried_spatial_binding_survives_the_written_schema(self):
        obj = self._obj(
            Dimensions(
                tabular=_whole_tabular(),
                spatial=SpatialInfo(geometry_column="geometry"),
            )
        )
        schema = pa.schema([("OBJECTID", pa.int64()), ("geometry", pa.string())])
        finalize_dimensions(obj, schema)
        assert obj.dimensions.spatial.geometry_column == "geometry"
        assert obj.dimensions.tabular.identity_column == "OBJECTID"


class TestGeojsonFeatureIdMaterialization:
    def _features(self, with_ids: bool = True) -> list[dict]:
        return [
            {
                "id": "layer.1" if with_ids else None,
                "geometry": {"type": "Point", "coordinates": [0.0, 0.0]},
                "properties": {"name": "a"},
            },
            {
                "id": "layer.2" if with_ids else None,
                "geometry": {"type": "Point", "coordinates": [1.0, 1.0]},
                "properties": {"name": "b"},
            },
        ]

    def test_materializes_top_level_id(self):
        table, _ = geojson_features_to_arrow(
            self._features(), materialize_feature_id=True
        )
        assert table.column("feature_id").to_pylist() == ["layer.1", "layer.2"]

    def test_off_by_default(self):
        table, _ = geojson_features_to_arrow(self._features())
        assert "feature_id" not in table.column_names

    def test_null_ids_yield_null_column(self):
        table, _ = geojson_features_to_arrow(
            self._features(with_ids=False), materialize_feature_id=True
        )
        assert table.column("feature_id").to_pylist() == [None, None]

    def test_source_feature_id_property_is_namespaced(self):
        """The verified id owns feature_id; the source property is renamed.

        A source whose properties already carry ``feature_id`` cannot be
        allowed to shadow the verified gml:id — the declared identity
        would then point at an unverified property. The source value is
        preserved under ``source_feature_id`` instead.
        """
        features = self._features()
        features[0]["properties"]["feature_id"] = "native-1"
        features[1]["properties"]["feature_id"] = "native-2"
        table, _ = geojson_features_to_arrow(features, materialize_feature_id=True)
        assert table.column("feature_id").to_pylist() == ["layer.1", "layer.2"]
        assert table.column("source_feature_id").to_pylist() == [
            "native-1",
            "native-2",
        ]

    def test_rename_rule_is_identical_across_pages(self):
        """Per-layer rule, not first-page-sticky: every page renames alike."""
        pages = []
        for page_num in (1, 2):
            features = [
                {
                    "id": f"layer.{page_num}",
                    "geometry": {
                        "type": "Point",
                        "coordinates": [float(page_num), 0.0],
                    },
                    "properties": {"name": "x", "feature_id": f"native-{page_num}"},
                }
            ]
            table, _ = geojson_features_to_arrow(features, materialize_feature_id=True)
            pages.append(table)

        for page_num, table in enumerate(pages, start=1):
            assert table.column("feature_id").to_pylist() == [f"layer.{page_num}"]
            assert table.column("source_feature_id").to_pylist() == [
                f"native-{page_num}"
            ]
        assert pages[0].schema.names == pages[1].schema.names

    def test_double_collision_raises(self):
        """Both feature_id and source_feature_id present: no silent choice."""
        features = self._features()
        features[0]["properties"]["feature_id"] = "native-1"
        features[0]["properties"]["source_feature_id"] = "occupied"
        with pytest.raises(ValueError, match="source_feature_id"):
            geojson_features_to_arrow(features, materialize_feature_id=True)

    def test_no_rename_when_materialization_not_requested(self):
        """Without a verified identity, the source property is untouched."""
        features = self._features()
        features[0]["properties"]["feature_id"] = "native-1"
        features[1]["properties"]["feature_id"] = "native-2"
        table, _ = geojson_features_to_arrow(features)
        assert table.column("feature_id").to_pylist() == ["native-1", "native-2"]
        assert "source_feature_id" not in table.column_names
