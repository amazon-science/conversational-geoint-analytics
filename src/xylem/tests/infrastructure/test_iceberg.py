"""Tests for fangorn.xylem.infrastructure.iceberg — catalog reader and table info."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from fangorn.heartwood.iceberg import FangornTableProperties, IcebergCatalogConfig
from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo, TemporalInfo
from fangorn.xylem.domain.models.table_info import IcebergTableInfo
from fangorn.xylem.infrastructure.iceberg import IcebergCatalogReader

# ---------------------------------------------------------------------------
# IcebergTableInfo
# ---------------------------------------------------------------------------


class TestIcebergTableInfo:
    def test_frozen(self):
        info = IcebergTableInfo(location="s3://bucket/path")
        with pytest.raises(Exception):
            info.location = "other"

    def test_defaults(self):
        info = IcebergTableInfo(location="s3://bucket/path")
        assert info.row_count is None
        assert info.columns is None
        assert info.dimensions is None
        assert info.source is None
        assert info.dataset_type is None

    def test_full_construction(self):
        dims = Dimensions(
            spatial=SpatialInfo(
                crs="EPSG:4326",
                extent=[-122.5, 37.7, -122.3, 37.8],
                geometry_column="geometry",
            ),
            temporal=TemporalInfo(
                query_time_window=["2026-01-01", "2026-04-01"],
            ),
        )
        info = IcebergTableInfo(
            location="s3://bucket/path",
            row_count=42,
            columns=[{"name": "id", "type": "long"}],
            dimensions=dims,
            source="roots-geospatial-geoprocessing",
            dataset_type="SPATIAL",
        )
        assert info.row_count == 42
        assert len(info.columns) == 1
        assert info.dimensions.spatial.extent[0] == -122.5
        assert info.dimensions.temporal.query_time_window == [
            "2026-01-01",
            "2026-04-01",
        ]
        assert info.source == "roots-geospatial-geoprocessing"


# ---------------------------------------------------------------------------
# IcebergCatalogReader
# ---------------------------------------------------------------------------


def _make_mock_table(
    *,
    location: str = "s3://bucket/warehouse/ns/table",
    properties: dict | None = None,
    fields: list | None = None,
    total_records: str | None = None,
    has_snapshot: bool = True,
) -> MagicMock:
    """Build a mock Iceberg table for testing the reader."""
    mock_fields = fields or []
    mock_schema = MagicMock()
    mock_schema.fields = mock_fields

    mock_snapshot = None
    if has_snapshot:
        mock_snapshot = MagicMock()
        summary = {}
        if total_records is not None:
            summary["total-records"] = total_records
        mock_snapshot.summary = summary

    mock_table = MagicMock()
    mock_table.location.return_value = location
    mock_table.properties = properties or {}
    mock_table.schema.return_value = mock_schema
    mock_table.current_snapshot.return_value = mock_snapshot
    return mock_table


class TestIcebergCatalogReader:
    @patch("fangorn.xylem.infrastructure.iceberg.SqlCatalog")
    def test_load_table_info_full(self, mock_catalog_cls):
        """Reader extracts all fields from a fully-populated table."""
        mock_field_1 = MagicMock()
        mock_field_1.name = "id"
        mock_field_1.field_type = "long"

        mock_field_2 = MagicMock()
        mock_field_2.name = "geometry"
        mock_field_2.field_type = "string"

        dims = Dimensions(
            spatial=SpatialInfo(
                crs="EPSG:4326",
                extent=[-122.5, 37.7, -122.3, 37.8],
                geometry_column="geometry",
            ),
        )

        mock_table = _make_mock_table(
            properties=FangornTableProperties(
                dimensions=dims,
                source="roots-geospatial-geoprocessing",
                dataset_type="SPATIAL",
            ).to_iceberg(),
            fields=[mock_field_1, mock_field_2],
            total_records="150",
        )

        mock_catalog = MagicMock()
        mock_catalog.load_table.return_value = mock_table
        mock_catalog_cls.return_value = mock_catalog

        reader = IcebergCatalogReader(
            config=IcebergCatalogConfig(
                catalog_uri="postgresql://host/db", warehouse="s3://bucket/warehouse"
            )
        )
        info = reader.load_table_info("ws_abc.roots_geospatial_xyz")

        assert info.location == "s3://bucket/warehouse/ns/table"
        assert info.row_count == 150
        assert info.columns == [
            {"name": "id", "type": "long"},
            {"name": "geometry", "type": "string"},
        ]
        assert info.dimensions is not None
        assert info.dimensions.spatial.crs == "EPSG:4326"
        assert info.dimensions.spatial.extent == [-122.5, 37.7, -122.3, 37.8]
        assert info.dimensions.spatial.geometry_column == "geometry"
        assert info.source == "roots-geospatial-geoprocessing"
        assert info.dataset_type == "SPATIAL"

    @patch("fangorn.xylem.infrastructure.iceberg.SqlCatalog")
    def test_load_table_info_no_snapshot(self, mock_catalog_cls):
        """Reader handles tables with no snapshot (empty table)."""
        mock_table = _make_mock_table(has_snapshot=False)

        mock_catalog = MagicMock()
        mock_catalog.load_table.return_value = mock_table
        mock_catalog_cls.return_value = mock_catalog

        reader = IcebergCatalogReader(
            config=IcebergCatalogConfig(
                catalog_uri="postgresql://host/db", warehouse="s3://bucket/wh"
            )
        )
        info = reader.load_table_info("ws_1.test_table")

        assert info.location == "s3://bucket/warehouse/ns/table"
        assert info.row_count is None
        assert info.dimensions is None

    @patch("fangorn.xylem.infrastructure.iceberg.SqlCatalog")
    def test_load_table_info_invalid_dimensions_json(self, mock_catalog_cls):
        """Reader handles malformed dimensions property gracefully."""
        mock_table = _make_mock_table(
            properties={"fangorn.dimensions": "not-valid-json"},
            has_snapshot=False,
        )

        mock_catalog = MagicMock()
        mock_catalog.load_table.return_value = mock_table
        mock_catalog_cls.return_value = mock_catalog

        reader = IcebergCatalogReader(
            config=IcebergCatalogConfig(
                catalog_uri="postgresql://host/db", warehouse="s3://bucket/wh"
            )
        )
        info = reader.load_table_info("ws_1.test_table")

        assert info.dimensions is None

    @patch("fangorn.xylem.infrastructure.iceberg.SqlCatalog")
    def test_load_table_info_temporal_only(self, mock_catalog_cls):
        """Reader handles tables with only temporal dimensions."""
        dims = Dimensions(
            temporal=TemporalInfo(
                timezone="UTC",
                query_time_window=["2026-01-01T00:00:00", "2026-04-01T00:00:00"],
            ),
        )
        mock_table = _make_mock_table(
            properties=FangornTableProperties(
                dimensions=dims,
            ).to_iceberg(),
            total_records="500",
        )

        mock_catalog = MagicMock()
        mock_catalog.load_table.return_value = mock_table
        mock_catalog_cls.return_value = mock_catalog

        reader = IcebergCatalogReader(
            config=IcebergCatalogConfig(
                catalog_uri="postgresql://host/db", warehouse="s3://bucket/wh"
            )
        )
        info = reader.load_table_info("ws_1.temporal_table")

        assert info.row_count == 500
        assert info.dimensions is not None
        assert info.dimensions.spatial is None
        assert info.dimensions.temporal is not None
        assert info.dimensions.temporal.timezone == "UTC"


# ---------------------------------------------------------------------------
# SQLAlchemy DBAPI resolution
# ---------------------------------------------------------------------------


class TestDriverlessDsnResolvesToInstalledDriver:
    """The catalog DSN names no driver, so SQLAlchemy picks one for us.

    ``IcebergCatalogReader`` hands ``pyiceberg_properties()["uri"]`` straight to
    ``SqlCatalog``, which calls ``create_engine`` — and that imports the DBAPI
    eagerly, before any connection. SQLAlchemy 2.1 changed the driver a
    driverless ``postgresql://`` URL resolves to (psycopg2 to psycopg3), which
    took every reader pod into CrashLoopBackOff until psycopg3 was declared.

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
            f"src/xylem/pyproject.toml"
        )


# ---------------------------------------------------------------------------
# IAM database auth
# ---------------------------------------------------------------------------


class TestIcebergCatalogReaderIamAuth:
    """The reader hands its engine to the shared IAM hook (review/integ).

    Only the pass-through is pinned here; the hook itself is tested in
    heartwood. A dropped call would silently leave the reader on password
    auth against a proxy that has none to offer.
    """

    # The URI mints a token before SqlCatalog is built; stub it so the test
    # stays hermetic (CI runners have no AWS credentials to sign with).
    @patch.object(IcebergCatalogConfig, "iam_token_minter", return_value=lambda: "tok")
    @patch("fangorn.xylem.infrastructure.iceberg.attach_iam_auth")
    @patch("fangorn.xylem.infrastructure.iceberg.SqlCatalog")
    def test_attaches_iam_auth_to_the_catalog_engine(
        self, mock_catalog_cls, mock_attach, _mock_minter
    ):
        config = IcebergCatalogConfig(
            catalog_uri="postgresql://xylem_user@proxy/db",
            warehouse="s3://bucket/warehouse",
            iam_auth=True,
        )
        IcebergCatalogReader(config=config)
        mock_attach.assert_called_once_with(
            mock_catalog_cls.return_value.engine, config
        )
