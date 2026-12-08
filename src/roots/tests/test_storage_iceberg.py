"""Tests for IcebergStorage and StorageFactory.

Tests synchronous utility methods and Arrow conversion.
Async PyIceberg operations are integration tests.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pyarrow as pa
import pytest
from pyiceberg.exceptions import TableAlreadyExistsError
from shapely.geometry import Point

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.iceberg import IcebergCatalogConfig
from fangorn.heartwood.iceberg.catalog import FangornTableProperties
from fangorn.heartwood.models import WorkspaceObject
from fangorn.heartwood.utils import (
    ICEBERG_WAREHOUSE_PREFIX,
    is_in_workspace_layouts,
    workspace_namespace,
)
from fangorn.roots.core.storage import (
    BaseStorage,
    DatasetStorage,
    IcebergStorage,
    StorageFactory,
)
from fangorn.roots.core.storage.iceberg import _gdf_to_arrow

geopandas = pytest.importorskip("geopandas")


def _pending_object(workspace_id: str, title: str) -> WorkspaceObject:
    """A caller-built object before storage fills its location."""
    return WorkspaceObject(
        id="tc-1",
        workspace_id=workspace_id,
        title=title,
        structure=DataStructure.STRUCTURED,
        mime_type="application/vnd.apache.parquet",
        location="",
    )


# ============================================================================
# StorageFactory Tests
# ============================================================================


class TestStorageFactory:
    def test_returns_parquet_when_no_iceberg_config(self):
        storage = StorageFactory.create(
            bucket="test-bucket",
            prefix="xylem",
            source_name="roots-geospatial-geoprocessing",
        )
        assert isinstance(storage, DatasetStorage)

    def test_returns_parquet_when_no_iceberg_config_object(self):
        storage = StorageFactory.create(
            bucket="test-bucket",
            prefix="xylem",
            source_name="roots-geospatial-geoprocessing",
            iceberg_config=None,
        )
        assert isinstance(storage, DatasetStorage)

    def test_returns_iceberg_when_config_provided(self):
        storage = StorageFactory.create(
            bucket="test-bucket",
            prefix="xylem",
            source_name="roots-geospatial-geoprocessing",
            iceberg_config=IcebergCatalogConfig(
                catalog_uri="sqlite:///:memory:",
                warehouse="/tmp/warehouse",
            ),
        )
        assert isinstance(storage, IcebergStorage)

    def test_all_backends_extend_base(self):
        parquet = StorageFactory.create(bucket="b", prefix="p", source_name="s")
        assert isinstance(parquet, BaseStorage)


# ============================================================================
# IcebergStorage naming Tests
# ============================================================================


class TestIcebergStorageNaming:
    @pytest.fixture
    def storage(self):
        return IcebergStorage(
            config=IcebergCatalogConfig(
                catalog_uri="sqlite:///:memory:",
                warehouse="/tmp/warehouse",
            ),
            source_name="roots-geospatial-geoprocessing",
        )

    def test_namespace(self, storage):
        assert storage._namespace("abc-def-123") == "abc_def_123"

    def test_namespace_no_hyphens(self, storage):
        assert storage._namespace("workspace1") == "workspace1"

    def test_table_id(self, storage):
        result = storage._table_id("ws-abc", "tool-call-123")
        assert result == "ws_abc.roots_geospatial_geoprocessing_tool_call_123"

    def test_warehouse_trailing_slash_stripped(self):
        storage = IcebergStorage(
            config=IcebergCatalogConfig(
                catalog_uri="sqlite:///:memory:",
                warehouse="s3://bucket/iceberg/",
            ),
            source_name="roots-test",
        )
        assert storage.warehouse == "s3://bucket/iceberg"

    def test_source_name_inherited(self, storage):
        assert storage.source_name == "roots-geospatial-geoprocessing"


# ============================================================================
# Concurrent write safety
# ============================================================================


class TestConcurrentWriteSafety:
    """Two executions sharing a workspace can hit the same table_id.

    The write path uses drop-then-create, which races: a concurrent writer
    can create the table in the window between our drop and create, raising
    ``TableAlreadyExistsError``. The write must recover by loading and
    appending to the winner's table rather than propagating the error to the
    agent (the integ symptom: "Table ... already exists").
    """

    @pytest.fixture
    def storage(self, tmp_path):
        return IcebergStorage(
            config=IcebergCatalogConfig(
                catalog_uri=f"sqlite:///{tmp_path}/catalog.db",
                warehouse=str(tmp_path / "warehouse"),
            ),
            source_name="roots-geospatial-esri",
        )

    def _arrow(self):
        return pa.table({"name": ["a", "b"], "value": [1, 2]})

    def test_write_single_recovers_from_concurrent_create(self, storage):
        arrow = self._arrow()
        real_create = storage._catalog.create_table
        calls = {"n": 0}

        def racing_create(*args, **kwargs):
            # First create loses the race to a concurrent writer.
            if calls["n"] == 0:
                calls["n"] += 1
                real_create(*args, **kwargs)  # the "other" writer wins
                raise TableAlreadyExistsError("lost the race")
            return real_create(*args, **kwargs)

        with patch.object(storage._catalog, "create_table", side_effect=racing_create):
            location = storage._write_single("ws-1e0e99", "node-001", arrow)

        assert location  # returns a usable location instead of raising

    def test_begin_incremental_recovers_from_concurrent_create(self, storage):
        arrow = self._arrow()
        real_create = storage._catalog.create_table
        calls = {"n": 0}

        def racing_create(*args, **kwargs):
            if calls["n"] == 0:
                calls["n"] += 1
                real_create(*args, **kwargs)
                raise TableAlreadyExistsError("lost the race")
            return real_create(*args, **kwargs)

        with patch.object(storage._catalog, "create_table", side_effect=racing_create):
            # Must not raise — the table exists, so proceed against it.
            storage._begin_incremental_sync("ws-1e0e99", "node-001", arrow)

        table = storage._catalog.load_table(storage._table_id("ws-1e0e99", "node-001"))
        assert table is not None


class TestTableLocationLayout:
    """Tables land at ``{warehouse}/{ws_ns}/{table}``.

    That is the ``xylem/iceberg/<ws_ns>/`` workspace layout every read is
    bounded by (``fangorn.heartwood.utils.workspace_layout``), so a PyIceberg upgrade
    that changed the default location (e.g. back to ``{ns}.db/``) would make
    every Iceberg dataset unreadable. Pinned for both write paths.
    """

    WS = "ws-0123456789ab"

    @pytest.fixture
    def warehouse(self, tmp_path):
        return f"file://{tmp_path}/xylem/iceberg"

    @pytest.fixture
    def storage(self, tmp_path, warehouse):
        return IcebergStorage(
            config=IcebergCatalogConfig(
                catalog_uri=f"sqlite:///{tmp_path}/catalog.db",
                warehouse=warehouse,
            ),
            source_name="roots-geospatial-esri",
        )

    def test_single_write_location(self, storage, warehouse):
        location = storage._write_single(
            self.WS, "node-001", pa.table({"value": [1, 2]})
        )
        assert (
            location
            == f"{warehouse}/{workspace_namespace(self.WS)}/roots_geospatial_esri_node_001"
        )
        table = storage._catalog.load_table(storage._table_id(self.WS, "node-001"))
        assert table.location() == location

    def test_incremental_write_location(self, storage, warehouse):
        storage._begin_incremental_sync(
            self.WS, "node-002", pa.table({"value": [1, 2]})
        )
        table = storage._catalog.load_table(storage._table_id(self.WS, "node-002"))
        assert table.location() == (
            f"{warehouse}/{workspace_namespace(self.WS)}/roots_geospatial_esri_node_002"
        )

    def test_layout_is_inside_the_workspace_layouts(self, storage, warehouse):
        location = storage._write_single(self.WS, "node-003", pa.table({"v": [1]}))
        relative = location.removeprefix(f"{warehouse}/")
        s3_location = f"s3://bucket/{ICEBERG_WAREHOUSE_PREFIX}/{relative}"
        assert is_in_workspace_layouts(
            s3_location, workspace_id=self.WS, bucket="bucket"
        )
        assert not is_in_workspace_layouts(
            s3_location, workspace_id="ws-ba9876543210", bucket="bucket"
        )


# ============================================================================
# _gdf_to_arrow Tests
# ============================================================================


class TestGdfToArrow:
    def test_basic_dataframe(self):
        gdf = geopandas.GeoDataFrame({"name": ["a", "b"], "value": [1, 2]})
        table = _gdf_to_arrow(gdf)
        assert isinstance(table, pa.Table)
        assert table.num_rows == 2
        assert "name" in table.column_names
        assert "value" in table.column_names

    def test_geometry_serialized_to_wkt(self):
        gdf = geopandas.GeoDataFrame(
            {"name": ["a"]},
            geometry=[Point(1.0, 2.0)],
            crs="EPSG:4326",
        )
        table = _gdf_to_arrow(gdf)
        geom_col = table.column("geometry")
        value = geom_col[0].as_py()
        assert isinstance(value, str)
        assert "POINT" in value

    def test_null_geometry_preserved(self):
        gdf = geopandas.GeoDataFrame(
            {"name": ["a", "b"]},
            geometry=[Point(1.0, 2.0), None],
            crs="EPSG:4326",
        )
        table = _gdf_to_arrow(gdf)
        geom_col = table.column("geometry")
        assert geom_col[1].as_py() is None

    def test_null_typed_column_cast_to_string(self):
        """Iceberg v2 cannot represent pa.null() — verify cast to string."""
        gdf = geopandas.GeoDataFrame({
            "name": ["a", "b"],
            "sparse": [None, None],
        })
        table = _gdf_to_arrow(gdf)
        sparse_field = table.schema.field("sparse")
        assert sparse_field.type == pa.string()

    def test_preserves_index_false(self):
        gdf = geopandas.GeoDataFrame(
            {"val": [10, 20]}, index=pd.Index([100, 200], name="custom_idx")
        )
        table = _gdf_to_arrow(gdf)
        assert "custom_idx" not in table.column_names

    def test_pre_serialized_geometry_left_as_is(self):
        """Geometry columns with string values (already WKT) are not re-serialized."""
        gdf = geopandas.GeoDataFrame({"geometry": ["POINT (1 2)", "POINT (3 4)"]})
        table = _gdf_to_arrow(gdf)
        geom_col = table.column("geometry")
        assert geom_col[0].as_py() == "POINT (1 2)"


# ============================================================================
# BaseStorage Tests
# ============================================================================


class TestBaseStorage:
    def test_empty_result_produces_workspace_object(self):
        from fangorn.heartwood.models import WorkspaceObject

        result = BaseStorage(source_name="test-src").empty_result(
            workspace_id="ws-1",
            tool_call_id="tc-1",
            title="Empty",
            description="No results",
            summary="Nothing found",
        )
        # Two-part MCP response: assistant summary + JSON metadata
        assert len(result) == 2
        payload = WorkspaceObject.model_validate_json(result[1].text)
        assert payload.provenance.source == "test-src"
        assert payload.provenance.query_timestamp is not None

    def test_empty_result_with_query_context(self):
        from fangorn.heartwood.models import WorkspaceObject

        result = BaseStorage(source_name="test-src").empty_result(
            workspace_id="ws-1",
            tool_call_id="tc-1",
            title="Empty",
            description="No results",
            summary="Nothing found",
            query_extent="POLYGON((0 0,1 0,1 1,0 1,0 0))",
            query_time_window=["2026-01-01", "2026-01-31"],
            query_timestamp="2026-01-01T00:00:00Z",
        )
        payload = WorkspaceObject.model_validate_json(result[1].text)
        assert payload.dimensions is not None
        assert payload.dimensions.spatial.query_extent is not None
        assert payload.provenance.query_timestamp == "2026-01-01T00:00:00Z"
        assert payload.dimensions.temporal.query_time_window == [
            "2026-01-01",
            "2026-01-31",
        ]


class TestIncrementalFinalizationIsAuthoritative:
    """A paginated write's last word must be its only word.

    WFS, STAC and opensearch pagination all land here. The first page stamps a
    provisional dimension so a mid-write read can still build geometry; Iceberg
    properties are append-only, so if finalization does not clear what it no
    longer asserts, that provisional value outlives the truth.
    """

    @pytest.fixture
    def storage(self, tmp_path):
        return IcebergStorage(
            config=IcebergCatalogConfig(
                catalog_uri=f"sqlite:///{tmp_path}/catalog.db",
                warehouse=str(tmp_path / "warehouse"),
            ),
            source_name="roots-geospatial-ogc",
        )

    @staticmethod
    def _page(rows: int = 3) -> pa.Table:
        """A page with no geometry and no identity — nothing to declare."""
        return pa.table({
            "vessel_name": [f"Cossack {i}" for i in range(rows)],
            "number_of_gaps": [3 + i for i in range(rows)],
        })

    @staticmethod
    def _dimensions_on_table(storage, workspace_id, dataset_id):
        table = storage._catalog.load_table(storage._table_id(workspace_id, dataset_id))
        return FangornTableProperties.from_iceberg(table.properties).dimensions

    @pytest.mark.asyncio
    async def test_finalization_clears_a_dimension_it_no_longer_asserts(self, storage):
        await storage.begin_incremental("ws-1", "node-004", self._page())
        assert self._dimensions_on_table(storage, "ws-1", "node-004") is not None, (
            "the first page is supposed to stamp a provisional CRS"
        )

        result = await storage.finalize_incremental(
            ctx=AsyncMock(),
            workspace_id="ws-1",
            dataset_id="node-004",
            title="vessel gaps",
            description="paged WFS result",
            summary="wrote it",
            total_rows=3,
        )

        registered = WorkspaceObject.model_validate_json(result[1].text)
        assert registered.dimensions is None
        assert self._dimensions_on_table(storage, "ws-1", "node-004") is None, (
            "the reader still sees the first page's dimension, which the "
            "registered object denies"
        )

    @pytest.mark.asyncio
    async def test_a_dimension_finalization_does_assert_is_kept(self, storage):
        """The clearing must be scoped to keys the final properties omit."""
        await storage.begin_incremental("ws-1", "node-005", self._page())
        result = await storage.finalize_incremental(
            ctx=AsyncMock(),
            workspace_id="ws-1",
            dataset_id="node-005",
            title="vessel gaps",
            description="paged WFS result",
            summary="wrote it",
            total_rows=3,
            columns=[{"name": "vessel_name", "type": "string"}],
            identity_column="vessel_name",
        )

        registered = WorkspaceObject.model_validate_json(result[1].text)
        assert registered.dimensions.tabular.identity_column == "vessel_name"
        stored = self._dimensions_on_table(storage, "ws-1", "node-005")
        assert stored.tabular.identity_column == "vessel_name"


class TestDriverlessDsnResolvesToInstalledDriver:
    """The catalog DSN names no driver, so SQLAlchemy picks one for us.

    ``IcebergStorage`` hands ``pyiceberg_properties()["uri"]`` straight to
    ``SqlCatalog``, which calls ``create_engine`` — and that imports the DBAPI
    eagerly, before any connection. SQLAlchemy 2.1 changed the driver a
    driverless ``postgresql://`` URL resolves to (psycopg2 to psycopg3), which
    took the write path and the MLflow ``db-upgrade`` init container into
    CrashLoopBackOff until psycopg3 was declared.

    The DSN has to stay driverless: ``POSTGRES_DSN`` is one secret shared with
    the asyncpg consumers, and asyncpg rejects a ``+driver`` suffix. So the
    driver SQLAlchemy chooses is not pinned by us, and the next default change
    should fail here rather than at pod start.
    """

    def test_catalog_uri_resolves_to_an_importable_dbapi(self):
        from sqlalchemy import create_engine

        uri = IcebergCatalogConfig(
            catalog_uri="postgresql://u:p@h:5432/db",
            warehouse="s3://bucket/xylem/iceberg",
        ).pyiceberg_properties()["uri"]

        engine = create_engine(uri)

        assert engine.dialect.dbapi is not None, (
            f"SQLAlchemy resolved driverless {uri!r} to driver "
            f"{engine.dialect.driver!r}, which is not installed — declare it in "
            f"src/roots/pyproject.toml"
        )


class TestIcebergStorageIamAuth:
    """The write path hands its engine to the shared IAM hook (review/integ).

    Only the pass-through is pinned here; the hook itself is tested in
    heartwood. Roots servers are the pods that would otherwise keep trying a
    password against a proxy that has none.
    """

    # The URI mints a token before SqlCatalog is built; stub it so the test
    # stays hermetic (CI runners have no AWS credentials to sign with).
    @patch.object(IcebergCatalogConfig, "iam_token_minter", return_value=lambda: "tok")
    @patch("fangorn.roots.core.storage.iceberg.attach_iam_auth")
    @patch("fangorn.roots.core.storage.iceberg.SqlCatalog")
    def test_attaches_iam_auth_to_the_catalog_engine(
        self, mock_catalog_cls, mock_attach, _mock_minter
    ):
        config = IcebergCatalogConfig(
            catalog_uri="postgresql://xylem_user@proxy/db",
            warehouse="s3://bucket/warehouse",
            iam_auth=True,
        )
        IcebergStorage(config)
        mock_attach.assert_called_once_with(
            mock_catalog_cls.return_value.engine, config
        )


class TestZeroRowResultGoesToParquet:
    """An empty result with a schema is stored as one Parquet file.

    The Parquet fallback writes it, so a watch that finds nothing every hour
    leaves no Iceberg table per run, and the result still has a location.
    """

    @pytest.fixture
    def fallback(self):
        fallback = MagicMock(spec=DatasetStorage)
        fallback.persist_and_respond = AsyncMock(return_value=["delegated"])
        fallback.persist = AsyncMock(return_value=["delegated"])
        return fallback

    @pytest.fixture
    def storage(self, tmp_path, fallback):
        return IcebergStorage(
            config=IcebergCatalogConfig(
                catalog_uri=f"sqlite:///{tmp_path}/catalog.db",
                warehouse=str(tmp_path / "warehouse"),
            ),
            source_name="roots-geospatial-esri",
            parquet_fallback=fallback,
        )

    @pytest.mark.asyncio
    async def test_zero_row_gdf_is_delegated(self, storage, fallback):
        gdf = geopandas.GeoDataFrame({"mag": pd.Series([], dtype="float64")})
        with patch.object(storage, "_write_single") as write_single:
            result = await storage.persist_and_respond(
                MagicMock(), gdf, "ws-1", "tc-1", "Quakes", "desc", "summary"
            )
        assert result == ["delegated"]
        write_single.assert_not_called()
        args = fallback.persist_and_respond.call_args
        assert args.args[1] is gdf
        assert args.kwargs["source"] == "roots-geospatial-esri"

    @pytest.mark.asyncio
    async def test_zero_row_arrow_table_is_delegated(self, storage, fallback):
        table = pa.table({"mag": pa.array([], pa.float64())})
        obj = _pending_object("ws-1", "Quakes")
        with patch.object(storage, "_write_single") as write_single:
            result = await storage.persist(MagicMock(), table, obj, "summary")
        assert result == ["delegated"]
        write_single.assert_not_called()

    @pytest.mark.asyncio
    async def test_zero_column_result_stays_location_less(self, storage, fallback):
        result = await storage.persist_and_respond(
            MagicMock(), geopandas.GeoDataFrame(), "ws-1", "tc-1", "T", "d", "s"
        )
        fallback.persist_and_respond.assert_not_called()
        assert json.loads(result[1].text)["location"] == ""
