"""Tests for fangorn.heartwood.iceberg.catalog — naming, URI helpers, and properties."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from pydantic import ValidationError

from fangorn.heartwood.iceberg.catalog import (
    _PROP_DIMENSIONS,
    _PROP_SOURCE,
    _PROP_TYPE,
    FangornTableProperties,
    IcebergCatalogConfig,
    IcebergTableNaming,
    _ensure_search_path,
    _parse_catalog_uri,
)
from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo, TabularInfo

# ---------------------------------------------------------------------------
# IcebergTableNaming
# ---------------------------------------------------------------------------


class TestIcebergTableNaming:
    def test_namespace_replaces_hyphens(self):
        assert IcebergTableNaming.namespace("abc-def-123") == "abc_def_123"

    def test_namespace_no_hyphens(self):
        assert IcebergTableNaming.namespace("workspace1") == "workspace1"

    def test_table_id_basic(self):
        tid = IcebergTableNaming.table_id(
            "ws-1", "roots-geospatial-geoprocessing", "ds-abc"
        )
        assert tid == "ws_1.roots_geospatial_geoprocessing_ds_abc"

    def test_table_id_no_hyphens(self):
        tid = IcebergTableNaming.table_id("ws1", "esri", "dataset1")
        assert tid == "ws1.esri_dataset1"

    def test_table_id_multiple_hyphens(self):
        tid = IcebergTableNaming.table_id(
            "a-b-c", "roots-ogc-wfs", "id-with-many-parts"
        )
        assert tid == "a_b_c.roots_ogc_wfs_id_with_many_parts"


# ---------------------------------------------------------------------------
# _ensure_search_path
# ---------------------------------------------------------------------------


class TestEnsureSearchPath:
    def test_adds_search_path_to_postgresql_uri(self):
        uri = "postgresql://user:pass@host:5432/db"
        result = _ensure_search_path(uri)
        assert "-csearch_path" in result
        assert "xylem" in result
        assert result.startswith("postgresql://")

    def test_adds_search_path_to_postgres_uri(self):
        uri = "postgres://user:pass@host/db"
        result = _ensure_search_path(uri)
        assert "-csearch_path" in result
        assert "xylem" in result

    def test_preserves_existing_search_path(self):
        uri = "postgresql://host/db?options=-csearch_path=custom"
        result = _ensure_search_path(uri)
        assert result == uri

    def test_non_postgres_uri_unchanged(self):
        uri = "sqlite:///path/to/db"
        result = _ensure_search_path(uri)
        assert result == uri

    def test_custom_schema(self):
        uri = "postgresql://host/db"
        result = _ensure_search_path(uri, schema="custom_schema")
        assert "custom_schema" in result
        assert "-csearch_path" in result

    def test_preserves_existing_query_params(self):
        uri = "postgresql://host/db?sslmode=require"
        result = _ensure_search_path(uri)
        assert "sslmode=require" in result
        assert "-csearch_path" in result
        assert "xylem" in result


# ---------------------------------------------------------------------------
# _parse_catalog_uri
# ---------------------------------------------------------------------------


class TestParseCatalogUri:
    def test_postgresql_dsn_to_jdbc(self):
        jdbc, user, pw = _parse_catalog_uri(
            "postgresql://admin:secret@host:5432/fangorn"
        )
        assert jdbc == "jdbc:postgresql://host:5432/fangorn?currentSchema=xylem"
        assert user == "admin"
        assert pw == "secret"

    def test_strips_options_query_param(self):
        jdbc, _, _ = _parse_catalog_uri(
            "postgresql://u:p@host/db?options=-csearch_path%3Dxylem"
        )
        assert "options" not in jdbc
        assert "currentSchema=xylem" in jdbc

    def test_jdbc_uri_passthrough(self):
        uri = "jdbc:postgresql://host:5432/db?currentSchema=xylem"
        jdbc, user, pw = _parse_catalog_uri(uri)
        assert jdbc == uri
        assert user is None
        assert pw is None

    def test_preserves_sslmode_in_jdbc_uri(self):
        jdbc, _, _ = _parse_catalog_uri("postgresql://u:p@host/db?sslmode=require")
        assert "sslmode=require" in jdbc
        assert "ssl=true" in jdbc
        assert "currentSchema=xylem" in jdbc

    def test_defaults_for_missing_parts(self):
        jdbc, _, _ = _parse_catalog_uri("postgresql:///")
        assert "localhost:5432" in jdbc


# ---------------------------------------------------------------------------
# IcebergCatalogConfig
# ---------------------------------------------------------------------------


class TestIcebergCatalogConfig:
    def test_catalog_name(self):
        cfg = IcebergCatalogConfig(
            catalog_uri="postgresql://host/db", warehouse="s3://b/w"
        )
        assert cfg.catalog_name == "fangorn"

    def test_jdbc_uri_sets_current_schema(self):
        cfg = IcebergCatalogConfig(
            catalog_uri="postgresql://u:p@host/db", warehouse="s3://b/w"
        )
        jdbc, user, pw = cfg.jdbc_uri()
        assert "currentSchema=xylem" in jdbc
        assert user == "u"
        assert pw == "p"

    def test_pyiceberg_uri_sets_search_path(self):
        cfg = IcebergCatalogConfig(
            catalog_uri="postgresql://host/db", warehouse="s3://b/w"
        )
        uri = cfg.pyiceberg_uri()
        assert "search_path" in uri
        assert "xylem" in uri

    def test_region_reads_ambient_aws_region(self, monkeypatch):
        monkeypatch.delenv("ICEBERG_REGION", raising=False)
        monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        cfg = IcebergCatalogConfig(
            catalog_uri="postgresql://host/db", warehouse="s3://b/w"
        )
        assert cfg.region == "us-east-1"

    def test_region_is_required(self, monkeypatch):
        # No default and no None: an unset region fails rather than guessing.
        for var in ("ICEBERG_REGION", "AWS_REGION", "AWS_DEFAULT_REGION"):
            monkeypatch.delenv(var, raising=False)
        with pytest.raises(ValidationError):
            IcebergCatalogConfig(
                catalog_uri="postgresql://host/db", warehouse="s3://b/w"
            )

    def test_empty_region_is_rejected(self, monkeypatch):
        # min_length=1 rejects it: a present-but-empty env var is still a
        # provided value, so it cannot satisfy the required region.
        monkeypatch.delenv("ICEBERG_REGION", raising=False)
        monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
        monkeypatch.setenv("AWS_REGION", "")
        with pytest.raises(ValidationError):
            IcebergCatalogConfig(
                catalog_uri="postgresql://host/db", warehouse="s3://b/w"
            )

    def test_pyiceberg_properties_carry_the_region(self, monkeypatch):
        # The region must reach PyIceberg's S3FileIO (s3.region) and the catalog
        # client (client.region), not be resolved from an ambient default.
        monkeypatch.delenv("ICEBERG_REGION", raising=False)
        monkeypatch.setenv("AWS_REGION", "eu-west-1")
        cfg = IcebergCatalogConfig(
            catalog_uri="postgresql://host/db", warehouse="s3://b/w"
        )
        props = cfg.pyiceberg_properties()
        assert props["s3.region"] == "eu-west-1"
        assert props["client.region"] == "eu-west-1"

    def test_catalog_schema(self):
        cfg = IcebergCatalogConfig(
            catalog_uri="postgresql://host/db", warehouse="s3://b/w"
        )
        assert cfg.catalog_schema == "xylem"

    def test_warehouse_prefix(self):
        cfg = IcebergCatalogConfig(
            catalog_uri="postgresql://host/db", warehouse="s3://b/w"
        )
        assert cfg.warehouse_prefix == "xylem/iceberg"

    def test_warehouse_for_bucket(self):
        uri = IcebergCatalogConfig.warehouse_for_bucket("my-bucket")
        assert uri == "s3://my-bucket/xylem/iceberg"

    def test_from_fields_returns_config_when_both_set(self):
        from pydantic import SecretStr

        cfg = IcebergCatalogConfig.from_fields(
            SecretStr("postgresql://host/db"), "s3://b/w"
        )
        assert cfg is not None
        assert cfg.warehouse == "s3://b/w"

    def test_from_fields_returns_none_when_missing(self):
        assert IcebergCatalogConfig.from_fields(None, "s3://b/w") is None
        assert IcebergCatalogConfig.from_fields(None, None) is None


# ---------------------------------------------------------------------------
# FangornTableProperties
# ---------------------------------------------------------------------------


class TestFangornTablePropertiesToIceberg:
    def test_full_roundtrip(self):
        dims = Dimensions(spatial=SpatialInfo(crs="EPSG:4326"))
        props = FangornTableProperties(
            dimensions=dims,
            source="roots-geospatial-geoprocessing",
            dataset_type="SPATIAL",
        )
        raw = props.to_iceberg()
        assert _PROP_SOURCE in raw
        assert raw[_PROP_SOURCE] == "roots-geospatial-geoprocessing"
        assert raw[_PROP_TYPE] == "SPATIAL"
        assert _PROP_DIMENSIONS in raw

        restored = FangornTableProperties.from_iceberg(raw)
        assert restored.source == "roots-geospatial-geoprocessing"
        assert restored.dataset_type == "SPATIAL"
        assert restored.dimensions is not None
        assert restored.dimensions.spatial.crs == "EPSG:4326"

    def test_tabular_identity_roundtrip(self):
        """identity_column must survive persist → hydrate via fangorn.dimensions."""
        dims = Dimensions(
            tabular=TabularInfo(
                columns=[{"name": "OBJECTID", "type": "int64"}],
                identity_column="OBJECTID",
            ),
            spatial=SpatialInfo(crs="EPSG:4326"),
        )
        raw = FangornTableProperties(dimensions=dims).to_iceberg()
        restored = FangornTableProperties.from_iceberg(raw)
        assert restored.dimensions.tabular.identity_column == "OBJECTID"
        assert restored.dimensions.tabular.columns == [
            {"name": "OBJECTID", "type": "int64"}
        ]

    def test_property_keys_covers_every_key_to_iceberg_can_emit(self):
        """The one place this model's "both sides stay in sync" promise can break.

        A finalizing writer clears the keys it no longer asserts using
        ``property_keys()``, because Iceberg properties are append-only. Add a
        field to ``to_iceberg()`` and forget the frozenset and the stale key
        survives — the reader then reports a dimension the tool response denies.
        """
        fully_populated = FangornTableProperties(
            dimensions=Dimensions(spatial=SpatialInfo(crs="EPSG:4326")),
            source="roots-geospatial-geoprocessing",
            dataset_type="SPATIAL",
        )
        assert FangornTableProperties.property_keys() == set(
            fully_populated.to_iceberg()
        )

    def test_none_fields_omitted(self):
        props = FangornTableProperties()
        raw = props.to_iceberg()
        assert raw == {}

    def test_partial_fields(self):
        props = FangornTableProperties(source="roots-geospatial-esri")
        raw = props.to_iceberg()
        assert raw == {_PROP_SOURCE: "roots-geospatial-esri"}
        assert _PROP_DIMENSIONS not in raw
        assert _PROP_TYPE not in raw


class TestFangornTablePropertiesFromIceberg:
    def test_empty_props(self):
        restored = FangornTableProperties.from_iceberg({})
        assert restored.dimensions is None
        assert restored.source is None
        assert restored.dataset_type is None

    def test_malformed_dimensions_returns_none(self):
        raw = {_PROP_DIMENSIONS: "not valid json"}
        restored = FangornTableProperties.from_iceberg(raw)
        assert restored.dimensions is None

    def test_extra_keys_ignored(self):
        raw = {
            _PROP_SOURCE: "test",
            "some.other.property": "value",
        }
        restored = FangornTableProperties.from_iceberg(raw)
        assert restored.source == "test"


class TestPyicebergProperties:
    """pyiceberg_properties() is the single source of truth for SqlCatalog
    construction across roots (write) and xylem (read) — it must always carry
    the S3 retry strategy so a transient 503 SlowDown doesn't fail the op."""

    def _config(self):
        from fangorn.heartwood.iceberg import IcebergCatalogConfig

        return IcebergCatalogConfig(
            catalog_uri="postgresql://u:p@h:5432/db",
            warehouse="s3://bucket/xylem/iceberg",
        )

    def test_includes_s3_retry_strategy(self):
        props = self._config().pyiceberg_properties()
        assert (
            props["s3.retry-strategy-impl"]
            == "fangorn.heartwood.iceberg.s3_retry.FangornS3RetryStrategy"
        )

    def test_carries_uri_and_warehouse(self):
        props = self._config().pyiceberg_properties()
        assert props["warehouse"] == "s3://bucket/xylem/iceberg"
        assert "search_path" in props["uri"]  # pyiceberg_uri ensures it

    def test_enables_pool_pre_ping(self):
        # RDS Proxy closes client connections idle past idleClientTimeout; the
        # ping replaces a dead pooled connection before a query uses it.
        from pyiceberg.catalog.sql import SqlCatalog

        props = self._config().pyiceberg_properties()
        assert props["pool_pre_ping"] == "true"
        with patch("pyiceberg.catalog.sql.create_engine") as create_engine:
            with patch.object(SqlCatalog, "_init_catalog"):
                SqlCatalog("fangorn", **props)
        assert create_engine.call_args.kwargs["pool_pre_ping"] is True

    def test_retry_strategy_is_zero_arg_constructible(self):
        # PyIceberg imports the impl and calls class_() with NO args
        # (_import_retry_strategy), so the class must default max_attempts.
        import pyarrow.fs as fs

        from fangorn.heartwood.iceberg.s3_retry import FangornS3RetryStrategy

        inst = FangornS3RetryStrategy()
        assert isinstance(inst, fs.AwsStandardS3RetryStrategy)
