"""Tests for xylem domain objects.

Tests DatasetObjectFactory, SpatialTableObject, TableObject, and
storage mixins.
"""

import geopandas as gpd
import pandas as pd
import pyarrow as pa
import pytest
from geojson_pydantic import Feature, FeatureCollection
from shapely.geometry import Point

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo
from fangorn.xylem.domain.models import WorkspaceObjectMeta
from fangorn.xylem.domain.objects import (
    DatasetObjectFactory,
    ParquetStorageMixin,
    SpatialTableObject,
    TableObject,
)

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def spatial_meta():
    """Provide spatial dataset metadata."""
    return WorkspaceObjectMeta(
        id="ds-spatial-1",
        workspace_id="ws-test",
        structure=DataStructure.STRUCTURED,
        title="Test Parks",
        dimensions=Dimensions(spatial=SpatialInfo()),
    )


@pytest.fixture
def tabular_meta():
    """Provide tabular dataset metadata."""
    return WorkspaceObjectMeta(
        id="ds-tabular-1",
        workspace_id="ws-test",
        structure=DataStructure.STRUCTURED,
        title="Test Table",
    )


@pytest.fixture
def sample_gdf():
    """Provide a sample GeoDataFrame."""
    return gpd.GeoDataFrame(
        {"name": ["Park A", "Park B"], "area": [100.0, 200.0]},
        geometry=[Point(-122.4, 37.8), Point(-122.5, 37.7)],
        crs="EPSG:4326",
    )


@pytest.fixture
def sample_feature_collection():
    """Provide a sample FeatureCollection."""
    return FeatureCollection(
        type="FeatureCollection",
        features=[
            Feature(
                type="Feature",
                geometry={"type": "Point", "coordinates": [-122.4, 37.8]},
                properties={"name": "Park A"},
            ),
            Feature(
                type="Feature",
                geometry={"type": "Point", "coordinates": [-122.5, 37.7]},
                properties={"name": "Park B"},
            ),
        ],
    )


@pytest.fixture
def sample_dataframe():
    """Provide a sample DataFrame."""
    return pd.DataFrame({"col_a": [1, 2, 3], "col_b": ["x", "y", "z"]})


# ============================================================================
# DatasetObjectFactory.create Tests
# ============================================================================


class TestDatasetObjectFactory:
    def test_create_spatial_from_feature_collection(
        self, sample_feature_collection, spatial_meta
    ):
        obj = DatasetObjectFactory.create(sample_feature_collection, spatial_meta)
        assert isinstance(obj, SpatialTableObject)
        assert spatial_meta.size == 2

    def test_create_spatial_from_geodataframe(self, sample_gdf, spatial_meta):
        obj = DatasetObjectFactory.create(sample_gdf, spatial_meta)
        assert isinstance(obj, SpatialTableObject)
        assert spatial_meta.size == 2

    def test_create_tabular_from_dataframe(self, sample_dataframe, tabular_meta):
        obj = DatasetObjectFactory.create(sample_dataframe, tabular_meta)
        assert isinstance(obj, TableObject)
        assert tabular_meta.size == 3

    def test_create_tabular_from_list(self, tabular_meta):
        data = [{"a": 1, "b": 2}, {"a": 3, "b": 4}]
        obj = DatasetObjectFactory.create(data, tabular_meta)
        assert isinstance(obj, TableObject)
        assert tabular_meta.size == 2

    def test_create_tabular_from_single_record_dict(self, tabular_meta):
        data = {"name": "test", "value": 42}
        obj = DatasetObjectFactory.create(data, tabular_meta)
        assert isinstance(obj, TableObject)
        assert tabular_meta.size == 1

    def test_create_tabular_from_column_dict(self, tabular_meta):
        data = {"name": ["a", "b"], "value": [1, 2]}
        obj = DatasetObjectFactory.create(data, tabular_meta)
        assert isinstance(obj, TableObject)
        assert tabular_meta.size == 2

    def test_create_structured_from_dict(self, tabular_meta):
        """STRUCTURED data from a dict produces a TableObject."""
        obj = DatasetObjectFactory.create({"col_a": 1, "col_b": "x"}, tabular_meta)
        assert isinstance(obj, TableObject)
        assert tabular_meta.size == 1


# ============================================================================
# Promotion from DECLARED coordinate columns
# ============================================================================


def _declaring_meta(lat="latitude", lon="longitude", **spatial_kwargs):
    """Metadata whose caller declared which columns hold coordinates."""
    return WorkspaceObjectMeta(
        id="ds-declared-1",
        workspace_id="ws-test",
        structure=DataStructure.STRUCTURED,
        title="Declared coordinates",
        dimensions=Dimensions(
            spatial=SpatialInfo(
                latitude_column=lat, longitude_column=lon, **spatial_kwargs
            )
        ),
    )


class TestDeclaredLatLonPromotion:
    """This path writes real geometry, so only a DECLARATION may drive it.

    Registration hands over a frame of numbers and no input object, so nothing
    here can derive which columns are coordinates. A guess off the column names
    would be persisted geometry in the wrong place — not merely a schema hint —
    so the caller must say, and the frame alone is stored flat.
    """

    def test_declared_columns_are_promoted(self):
        meta = _declaring_meta()
        frame = pd.DataFrame({
            "mmsi": [503327737, 219000123],
            "latitude": [-20.6, 55.7],
            "longitude": [115.6, 12.6],
        })
        obj = DatasetObjectFactory.create(frame, meta)
        assert isinstance(obj, SpatialTableObject)
        assert obj.data.geometry.iloc[0].x == pytest.approx(115.6)
        assert obj.data.geometry.iloc[0].y == pytest.approx(-20.6)

    def test_the_declared_crs_is_used_for_the_geometry(self):
        meta = _declaring_meta(crs="EPSG:4269")
        frame = pd.DataFrame({"latitude": [41.9], "longitude": [-87.6]})
        obj = DatasetObjectFactory.create(frame, meta)
        assert obj.data.crs.to_string() == "EPSG:4269"

    def test_arrow_backed_declared_columns_are_promoted(self):
        # A frame read back from Iceberg is Arrow-backed — the commonest shape a
        # read → transform → save round trip hands over.
        meta = _declaring_meta()
        frame = pd.DataFrame({
            "mmsi": pd.array([503327737], dtype=pd.ArrowDtype(pa.int64())),
            "latitude": pd.array([-20.6], dtype=pd.ArrowDtype(pa.float64())),
            "longitude": pd.array([115.6], dtype=pd.ArrowDtype(pa.float64())),
        })
        obj = DatasetObjectFactory.create(frame, meta)
        assert isinstance(obj, SpatialTableObject)
        assert obj.data.geometry.iloc[0].x == pytest.approx(115.6)

    def test_a_lat_lon_frame_nobody_declared_is_stored_flat(self, tabular_meta):
        # The names look like coordinates and the values are in range, so only
        # refusing to guess keeps this off the map.
        frame = pd.DataFrame({"latitude": [-20.6], "longitude": [115.6]})
        obj = DatasetObjectFactory.create(frame, tabular_meta)
        assert isinstance(obj, TableObject)
        assert tabular_meta.dimensions is None

    def test_an_x_y_scatter_frame_is_not_promoted(self, tabular_meta):
        # ``SELECT length AS x, speed AS y`` — plotting axes, not coordinates.
        frame = pd.DataFrame({"x": [120.0, 34.0], "y": [12.0, 18.5]})
        obj = DatasetObjectFactory.create(frame, tabular_meta)
        assert isinstance(obj, TableObject)
        assert tabular_meta.dimensions is None

    def test_a_declared_column_missing_from_the_frame_is_stored_flat(self):
        # A stale or mistyped declaration must not abort the write: the caller
        # loses the map affordance, not the data. The declaration is dropped
        # too — an object left reading as spatial with neither geometry nor
        # coordinates is one the map draws as an empty layer.
        meta = _declaring_meta(lat="lat_dd", lon="lon_dd")
        frame = pd.DataFrame({"latitude": [-20.6], "longitude": [115.6]})
        obj = DatasetObjectFactory.create(frame, meta)
        assert isinstance(obj, TableObject)
        assert not meta.is_spatial, (
            "the object still claims a spatial dimension it cannot locate"
        )

    def test_dropping_the_pair_keeps_the_rest_of_the_declaration(self):
        # The other branch of the trim: a declaration carrying more than the
        # absent pair keeps that content — and its frame, which a rebuild from
        # scratch would silently reset to the WGS 84 default.
        meta = _declaring_meta(
            lat="lat_dd", lon="lon_dd", crs="EPSG:4269", query_extent="POINT (0 0)"
        )
        frame = pd.DataFrame({"latitude": [-20.6], "longitude": [115.6]})
        obj = DatasetObjectFactory.create(frame, meta)
        assert isinstance(obj, TableObject)
        spatial = meta.dimensions.spatial
        assert spatial is not None, "the whole dimension was dropped, not just the pair"
        assert (spatial.latitude_column, spatial.longitude_column) == (None, None)
        assert spatial.query_extent == "POINT (0 0)"
        assert spatial.crs == "EPSG:4269"

    def test_a_wkt_frame_still_reaches_the_geometry_coercion(self):
        # A plain frame can carry real WKT, which ``coerce_spatial`` parses. The
        # flat fallback above must not shadow that: storing this one flat would
        # leave its geometry an unparsed string column and the object unmappable.
        meta = WorkspaceObjectMeta(
            id="ds-wkt-1",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
            title="WKT frame",
            dimensions=Dimensions(spatial=SpatialInfo(geometry_column="geometry")),
        )
        frame = pd.DataFrame({
            "name": ["A"],
            "geometry": ["POINT (115.6 -20.6)"],
        })
        obj = DatasetObjectFactory.create(frame, meta)
        assert isinstance(obj, SpatialTableObject)
        assert obj.data.geometry.iloc[0].x == pytest.approx(115.6)

    def test_a_geometry_wkt_column_is_coerced_too(self):
        # ``coerce_spatial`` accepts either name, so the fallback's guard has to
        # know both or this frame stores flat.
        meta = WorkspaceObjectMeta(
            id="ds-wkt-2",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
            title="WKT frame",
            dimensions=Dimensions(spatial=SpatialInfo()),
        )
        frame = pd.DataFrame({"geometry_wkt": ["POINT (12.6 55.7)"]})
        obj = DatasetObjectFactory.create(frame, meta)
        assert isinstance(obj, SpatialTableObject)

    def test_a_declaring_dict_payload_is_promoted(self):
        # The create route accepts column-oriented dicts too, and they take the
        # same declaration.
        meta = _declaring_meta()
        obj = DatasetObjectFactory.create(
            {"latitude": [-20.6, 55.7], "longitude": [115.6, 12.6]}, meta
        )
        assert isinstance(obj, SpatialTableObject)
        assert meta.size == 2


# ============================================================================
# DatasetObjectFactory.coerce_spatial Tests
# ============================================================================


class TestCoerceSpatial:
    def test_coerce_feature_collection(self, sample_feature_collection):
        result = DatasetObjectFactory.coerce_spatial(sample_feature_collection)
        assert isinstance(result, FeatureCollection)

    def test_coerce_geodataframe(self, sample_gdf):
        result = DatasetObjectFactory.coerce_spatial(sample_gdf)
        assert isinstance(result, gpd.GeoDataFrame)

    def test_coerce_dict_feature_collection(self):
        data = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {"type": "Point", "coordinates": [0, 0]},
                    "properties": {},
                }
            ],
        }
        result = DatasetObjectFactory.coerce_spatial(data)
        assert isinstance(result, FeatureCollection)

    def test_coerce_dataframe_with_geometry_column(self):
        df = pd.DataFrame({
            "name": ["A"],
            "geometry": ["POINT (0 0)"],
        })
        result = DatasetObjectFactory.coerce_spatial(df)
        assert isinstance(result, gpd.GeoDataFrame)

    def test_coerce_dataframe_with_geometry_wkt_column(self):
        df = pd.DataFrame({
            "name": ["A"],
            "geometry_wkt": ["POINT (0 0)"],
        })
        result = DatasetObjectFactory.coerce_spatial(df)
        assert isinstance(result, gpd.GeoDataFrame)

    def test_coerce_dataframe_without_geometry_raises(self):
        df = pd.DataFrame({"name": ["A"], "value": [1]})
        with pytest.raises(ValueError, match="geometry"):
            DatasetObjectFactory.coerce_spatial(df)

    def test_coerce_unsupported_type_raises(self):
        with pytest.raises(ValueError, match="Cannot create SpatialTableObject"):
            DatasetObjectFactory.coerce_spatial(42)


# ============================================================================
# SpatialTableObject Tests
# ============================================================================


class TestSpatialTableObject:
    def test_set_extent_from_geodataframe(self, sample_gdf, spatial_meta):
        SpatialTableObject(data=sample_gdf, meta=spatial_meta)
        assert spatial_meta.dimensions.spatial.extent is not None
        assert len(spatial_meta.dimensions.spatial.extent) == 4

    def test_set_extent_from_feature_collection(
        self, sample_feature_collection, spatial_meta
    ):
        SpatialTableObject(data=sample_feature_collection, meta=spatial_meta)
        assert spatial_meta.dimensions.spatial.extent is not None
        assert len(spatial_meta.dimensions.spatial.extent) == 4

    def test_set_extent_empty_geodataframe(self, spatial_meta):
        gdf = gpd.GeoDataFrame()
        SpatialTableObject(data=gdf, meta=spatial_meta)
        assert spatial_meta.dimensions.spatial.extent is None

    def test_serialize_feature_collection(
        self, sample_feature_collection, spatial_meta
    ):
        obj = SpatialTableObject(data=sample_feature_collection, meta=spatial_meta)
        result = obj.serialize()
        assert result["type"] == "FeatureCollection"
        assert len(result["features"]) == 2

    def test_serialize_geodataframe(self, sample_gdf, spatial_meta):
        obj = SpatialTableObject(data=sample_gdf, meta=spatial_meta)
        result = obj.serialize()
        assert result["type"] == "FeatureCollection"

    def test_empty_feature_collection(self, spatial_meta):
        fc = FeatureCollection(type="FeatureCollection", features=[])
        obj = SpatialTableObject(data=fc, meta=spatial_meta)
        assert obj.empty is True

    def test_non_empty_feature_collection(
        self, sample_feature_collection, spatial_meta
    ):
        obj = SpatialTableObject(data=sample_feature_collection, meta=spatial_meta)
        assert obj.empty is False

    def test_empty_geodataframe(self, spatial_meta):
        gdf = gpd.GeoDataFrame()
        obj = SpatialTableObject(data=gdf, meta=spatial_meta)
        assert obj.empty is True

    def test_non_empty_geodataframe(self, sample_gdf, spatial_meta):
        obj = SpatialTableObject(data=sample_gdf, meta=spatial_meta)
        assert obj.empty is False

    def test_table_name_property(self, sample_gdf, spatial_meta):
        obj = SpatialTableObject(data=sample_gdf, meta=spatial_meta)
        assert obj.table_name is not None

    def test_repr(self, sample_gdf, spatial_meta):
        obj = SpatialTableObject(data=sample_gdf, meta=spatial_meta)
        repr_str = repr(obj)
        assert "ds-spatial-1" in repr_str

    def test_write_and_read_roundtrip(self, sample_gdf, spatial_meta):
        obj = SpatialTableObject(data=sample_gdf, meta=spatial_meta)
        data_bytes = obj.write()
        assert isinstance(data_bytes, bytes)
        assert len(data_bytes) > 0

        # Read back
        fc = SpatialTableObject.read(data_bytes)
        assert isinstance(fc, FeatureCollection)
        assert len(fc.features) == 2

    def test_write_feature_collection(self, sample_feature_collection, spatial_meta):
        obj = SpatialTableObject(data=sample_feature_collection, meta=spatial_meta)
        data_bytes = obj.write()
        assert isinstance(data_bytes, bytes)
        assert len(data_bytes) > 0


# ============================================================================
# TableObject Tests
# ============================================================================


class TestTableObject:
    def test_creation(self, sample_dataframe, tabular_meta):
        obj = TableObject(data=sample_dataframe, meta=tabular_meta)
        assert obj.table_name is not None

    def test_empty_dataframe(self, tabular_meta):
        df = pd.DataFrame()
        obj = TableObject(data=df, meta=tabular_meta)
        assert obj.empty is True

    def test_non_empty_dataframe(self, sample_dataframe, tabular_meta):
        obj = TableObject(data=sample_dataframe, meta=tabular_meta)
        assert obj.empty is False

    def test_serialize(self, sample_dataframe, tabular_meta):
        obj = TableObject(data=sample_dataframe, meta=tabular_meta)
        result = obj.serialize()
        assert isinstance(result, dict)
        assert "col_a" in result
        assert "col_b" in result

    def test_write_and_read_roundtrip(self, sample_dataframe, tabular_meta):
        obj = TableObject(data=sample_dataframe, meta=tabular_meta)
        data_bytes = obj.write()
        assert isinstance(data_bytes, bytes)

        # Read back
        df = TableObject.read(data_bytes)
        assert len(df) == 3
        assert "col_a" in df.columns

    def test_repr(self, sample_dataframe, tabular_meta):
        obj = TableObject(data=sample_dataframe, meta=tabular_meta)
        repr_str = repr(obj)
        assert "ds-tabular-1" in repr_str


# ============================================================================
# ParquetStorageMixin Tests
# ============================================================================


class TestParquetStorageMixin:
    def test_write_parquet_bytes(self, sample_dataframe):
        mixin = ParquetStorageMixin()
        result = mixin.write_parquet_bytes(sample_dataframe)
        assert isinstance(result, bytes)
        assert len(result) > 0

    def test_read_parquet_bytes(self, sample_dataframe):
        mixin = ParquetStorageMixin()
        data_bytes = mixin.write_parquet_bytes(sample_dataframe)
        df = ParquetStorageMixin.read_parquet_bytes(data_bytes)
        assert len(df) == 3

    def test_write_handles_empty_strings(self):
        mixin = ParquetStorageMixin()
        df = pd.DataFrame({"col": ["a", "", "c"]})
        result = mixin.write_parquet_bytes(df)
        assert isinstance(result, bytes)

    def test_write_handles_string_dtype(self):
        mixin = ParquetStorageMixin()
        df = pd.DataFrame({"col": pd.array(["a", "", "c"], dtype="string")})
        result = mixin.write_parquet_bytes(df)
        assert isinstance(result, bytes)


# ============================================================================
# DatasetObjectFactory.read Tests
# ============================================================================


class TestDatasetObjectFactoryRead:
    def test_read_spatial(self, sample_gdf, spatial_meta):
        obj = SpatialTableObject(data=sample_gdf, meta=spatial_meta)
        data_bytes = obj.write()
        result = DatasetObjectFactory.read(
            DataStructure.STRUCTURED, data_bytes, is_spatial=True
        )
        assert isinstance(result, FeatureCollection)

    def test_read_tabular(self, sample_dataframe, tabular_meta):
        obj = TableObject(data=sample_dataframe, meta=tabular_meta)
        data_bytes = obj.write()
        result = DatasetObjectFactory.read(DataStructure.STRUCTURED, data_bytes)
        assert isinstance(result, pd.DataFrame)
