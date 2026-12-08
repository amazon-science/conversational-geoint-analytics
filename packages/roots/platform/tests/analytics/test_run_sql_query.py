"""Tests for RunSQLQuery's geometry handling.

Covers the pure helpers that thread the geometry column through query
construction and recover a native-GEOMETRY result column (returned as WKB bytes)
back into a GeoSeries before persistence.

The inline ``DATA`` block is built by the shared
:mod:`fangorn.roots.core.inline_data` helper and tested against it directly in
``tests/common/test_inline_data.py`` — this tool only chooses when to call it.
"""

import os

os.environ.setdefault("ROOTS_ANALYTICS_S3_BUCKET", "test-bucket")
os.environ.setdefault("ROOTS_ANALYTICS_WARDEN_URL", "http://localhost:8010")


import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import Point

from fangorn.heartwood.duckdb import AsyncDuckDBPool
from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.models import WorkspaceObject
from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo, TabularInfo
from fangorn.roots.platform.analytics.models import DatasetInfo
from fangorn.roots.platform.analytics.services.query import QueryService
from fangorn.roots.platform.analytics.tools.run_sql_query import (
    _geometry_column_of,
    _is_wkb_geometry,
    _is_wkt_geometry,
    _single_parent_dimensions,
    _wkb_to_geoseries,
)


def _wkb(geom) -> bytes:
    return geom.wkb


def _make_object(dimensions: Dimensions | None = None) -> WorkspaceObject:
    return WorkspaceObject(
        id="ds-1",
        workspace_id="ws-1",
        title="Test Dataset",
        structure=DataStructure.STRUCTURED,
        mime_type="application/parquet",
        location="s3://bucket/ds-1/data.parquet",
        dimensions=dimensions,
    )


class TestGeometryColumnOf:
    def test_spatial_dataset_returns_geometry_column(self):
        ds = _make_object(Dimensions(spatial=SpatialInfo(geometry_column="geometry")))
        assert _geometry_column_of(ds) == "geometry"

    def test_custom_geometry_column_name(self):
        ds = _make_object(Dimensions(spatial=SpatialInfo(geometry_column="geom")))
        assert _geometry_column_of(ds) == "geom"

    def test_non_spatial_dataset_returns_none(self):
        ds = _make_object()
        assert _geometry_column_of(ds) is None

    def test_spatial_without_geometry_column_returns_none(self):
        ds = _make_object(Dimensions(spatial=SpatialInfo()))
        assert _geometry_column_of(ds) is None


class TestIsWkbGeometry:
    def test_wkb_bytes_detected(self):
        s = pd.Series([_wkb(Point(-77, 38)), _wkb(Point(-118, 34))], dtype=object)
        assert _is_wkb_geometry(s) is True

    def test_bytearray_detected(self):
        s = pd.Series([bytearray(_wkb(Point(-77, 38)))], dtype=object)
        assert _is_wkb_geometry(s) is True

    def test_wkt_text_not_detected(self):
        s = pd.Series(["POINT(-77 38)", "POINT(-118 34)"])
        assert _is_wkb_geometry(s) is False

    def test_existing_geoseries_not_detected(self):
        gs = gpd.GeoSeries([Point(-77, 38)])
        assert _is_wkb_geometry(gs) is False

    def test_all_null_not_detected(self):
        s = pd.Series([None, None], dtype=object)
        assert _is_wkb_geometry(s) is False


class TestIsWktGeometry:
    """The missed case behind multi-step spatial pipelines failing: a computed
    geometry column (e.g. ST_Centroid(...) AS geometry) that DuckDB returns as
    WKT *text*. Without recovery it persists as VARCHAR and the next spatial op
    fails with ST_GeometryType(VARCHAR)."""

    def test_wkt_point_detected(self):
        s = pd.Series(["POINT (-77 38)", "POINT (-118 34)"])
        assert _is_wkt_geometry(s) is True

    def test_wkt_polygon_and_multipolygon_detected(self):
        assert _is_wkt_geometry(pd.Series(["POLYGON ((0 0, 1 0, 1 1, 0 0))"])) is True
        assert (
            _is_wkt_geometry(pd.Series(["MULTIPOLYGON (((0 0,1 0,1 1,0 0)))"])) is True
        )

    def test_srid_prefixed_wkt_detected(self):
        assert _is_wkt_geometry(pd.Series(["SRID=4326;POINT (-77 38)"])) is True

    def test_leading_whitespace_tolerated(self):
        assert _is_wkt_geometry(pd.Series(["  POINT (-77 38)"])) is True

    def test_wkb_bytes_not_detected(self):
        # WKB is the other path (_is_wkb_geometry) — not this one.
        s = pd.Series([_wkb(Point(-77, 38))], dtype=object)
        assert _is_wkt_geometry(s) is False

    def test_plain_text_not_detected(self):
        assert _is_wkt_geometry(pd.Series(["hello", "world"])) is False

    def test_existing_geoseries_not_detected(self):
        assert _is_wkt_geometry(gpd.GeoSeries([Point(-77, 38)])) is False

    def test_all_null_not_detected(self):
        assert _is_wkt_geometry(pd.Series([None, None], dtype=object)) is False

    def test_recovered_wkt_round_trips_to_geoseries(self):
        # End-to-end: a detected WKT column recovers to a real GeoSeries.
        s = pd.Series(["POINT (-77 38)", "POINT (-118 34)"])
        assert _is_wkt_geometry(s) is True
        recovered = gpd.GeoSeries.from_wkt(s)
        assert isinstance(recovered.dtype, gpd.array.GeometryDtype)
        assert recovered.iloc[0].x == -77

    def test_leading_null_then_bytes_detected(self):
        s = pd.Series([None, _wkb(Point(-77, 38))], dtype=object)
        assert _is_wkb_geometry(s) is True


class TestWkbToGeoseries:
    def test_recovers_geometry(self):
        s = pd.Series([_wkb(Point(-77, 38)), _wkb(Point(-118, 34))], dtype=object)
        gs = _wkb_to_geoseries(s)
        assert isinstance(gs, gpd.GeoSeries)
        assert gs.iloc[0].x == pytest.approx(-77)
        assert gs.iloc[1].y == pytest.approx(34)

    def test_preserves_nulls(self):
        s = pd.Series([_wkb(Point(-77, 38)), None], dtype=object)
        gs = _wkb_to_geoseries(s)
        assert gs.iloc[0] is not None
        assert gs.isna().iloc[1]

    def test_bytearray_recovered(self):
        s = pd.Series([bytearray(_wkb(Point(-77, 38)))], dtype=object)
        gs = _wkb_to_geoseries(s)
        assert gs.iloc[0].x == pytest.approx(-77)

    def test_recovered_series_is_geometry_dtype_for_persistence(self):
        # The persistence layer serializes via to_wkt only when the column is
        # a real geometry dtype — this is the round-trip the fix protects.
        s = pd.Series([_wkb(Point(-77, 38))], dtype=object)
        gs = _wkb_to_geoseries(s)
        assert gs.dtype.name == "geometry"


class TestSingleParentDimensions:
    """The single-input guard: only a lone parent's lineage carries.

    The dims pass RAW — the storage layer checks each axis against the
    written schema at persist time (build_dimensions/finalize_dimensions).
    """

    def _dims(self) -> Dimensions:
        return Dimensions(
            tabular=TabularInfo(
                columns=[{"name": "OBJECTID", "type": "int64"}],
                identity_column="OBJECTID",
            ),
            spatial=SpatialInfo(geometry_column="geometry"),
        )

    def test_single_input_carries_its_dimensions_raw(self):
        ds = _make_object(dimensions=self._dims())
        assert _single_parent_dimensions([ds]) is ds.dimensions

    def test_multi_dataset_join_carries_nothing(self):
        a = _make_object(dimensions=self._dims())
        b = _make_object(dimensions=self._dims())
        assert _single_parent_dimensions([a, b]) is None

    def test_single_input_without_dimensions_carries_none(self):
        assert _single_parent_dimensions([_make_object()]) is None


@pytest.fixture
async def pool():
    pool = AsyncDuckDBPool(memory_limit_gb=1, pool_size=1, thread_limit=1)
    yield pool
    await pool.shutdown()


class TestEmptyResultIsQueryable:
    """A zero-row result is stored as a zero-row Parquet file with its
    schema (``DatasetStorage.persist_and_respond``). SQL over it must return
    zero rows, not fail, so a watch that finds nothing completes."""

    async def test_filter_over_a_zero_row_table_returns_no_rows(
        self, pool, tmp_path, monkeypatch
    ):
        # Reads are S3-only in production; let this one read a local file.
        monkeypatch.setattr(
            "fangorn.heartwood.duckdb.queries._validate_location",
            lambda _location: None,
        )
        # The same write the storage layer does: GeoDataFrame.to_parquet.
        path = tmp_path / "quakes.parquet"
        gpd.GeoDataFrame(
            {"mag": pd.Series([], dtype="float64")},
            geometry=gpd.GeoSeries([], crs="EPSG:4326"),
        ).to_parquet(path, index=False)
        dataset = DatasetInfo(
            id="ds-1",
            table_name="quakes",
            location=str(path),
            table_format="parquet",
            structure="structured",
        )

        result = await QueryService(pool).query(
            [dataset], "SELECT mag FROM quakes WHERE mag >= 6", workspace_id=None
        )

        assert len(result) == 0
        assert list(result.columns) == ["mag"]
