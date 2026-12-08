"""Tests for CTEQueryService and DuckDBQueryBuilder."""

import re
from unittest.mock import AsyncMock

import pytest

from fangorn.heartwood.duckdb import (
    CTEQueryService,
    DuckDBQueryBuilder,
    build_cte_body_expr,
    build_read_expr,
)
from fangorn.heartwood.enums import TableFormat


def queries_are_equal(query1: str, query2: str) -> bool:
    """Test that 2 SQL queries are equal, ignoring whitespace."""
    q1 = re.sub(r"\s+", "", query1)
    q2 = re.sub(r"\s+", "", query2)
    return q1 == q2


class MockDataset:
    """Mock dataset for testing CTEQueryService."""

    def __init__(
        self,
        table_name: str,
        location: str,
        table_format: TableFormat = TableFormat.PARQUET,
    ):
        self._table_name = table_name
        self._location = location
        self._table_format = table_format

    @property
    def table_name(self) -> str:
        return self._table_name

    @property
    def location(self) -> str:
        return self._location

    @property
    def table_format(self) -> TableFormat:
        return self._table_format


class TestBuildIcebergScanExpr:
    """Tests for iceberg_scan dispatch via build_read_expr."""

    def test_basic_location(self):
        result = build_read_expr("s3://bucket/warehouse/ns/table")
        assert result == "iceberg_scan('s3://bucket/warehouse/ns/table')"

    def test_preserves_location_exactly(self):
        loc = "s3://my-bucket/iceberg/ws_abc/roots_geospatial_123"
        result = build_read_expr(loc)
        assert f"iceberg_scan('{loc}')" == result


class TestBuildReadExpr:
    """Tests for build_read_expr."""

    def test_string_without_parquet_ext_defaults_to_iceberg(self):
        result = build_read_expr("s3://bucket/table")
        assert result == "iceberg_scan('s3://bucket/table')"

    def test_string_with_parquet_ext_defaults_to_parquet(self):
        result = build_read_expr("s3://bucket/data.parquet")
        assert result == "read_parquet('s3://bucket/data.parquet')"

    def test_string_with_glob_defaults_to_parquet(self):
        result = build_read_expr("s3://bucket/data/*.parquet")
        assert "read_parquet(" in result

    def test_string_source_explicit_parquet(self):
        result = build_read_expr(
            "s3://bucket/data.parquet",
            table_format=TableFormat.PARQUET,
        )
        assert result == "read_parquet('s3://bucket/data.parquet')"

    def test_string_source_explicit_iceberg(self):
        result = build_read_expr(
            "s3://bucket/table",
            table_format=TableFormat.ICEBERG,
        )
        assert result == "iceberg_scan('s3://bucket/table')"

    def test_dataset_object_parquet(self):
        ds = MockDataset("T", "s3://bucket/data.parquet", TableFormat.PARQUET)
        result = build_read_expr(ds)
        assert result == "read_parquet('s3://bucket/data.parquet')"

    def test_dataset_object_iceberg(self):
        ds = MockDataset("T", "s3://bucket/table", TableFormat.ICEBERG)
        result = build_read_expr(ds)
        assert result == "iceberg_scan('s3://bucket/table')"

    def test_override_takes_precedence_over_object(self):
        ds = MockDataset("T", "s3://bucket/data.parquet", TableFormat.ICEBERG)
        result = build_read_expr(ds, table_format=TableFormat.PARQUET)
        assert result == "read_parquet('s3://bucket/data.parquet')"

    def test_parquet_with_hive_glob_and_sql(self):
        loc = "s3://bucket/ais/year=*/month=*/*.parquet"
        sql = "SELECT * WHERE year=2026 AND month=3"
        result = build_read_expr(loc, sql, table_format=TableFormat.PARQUET)
        assert "read_parquet(" in result
        assert "year=2026" in result
        assert "month=03" in result

    @pytest.mark.parametrize(
        "value", ["*/../../other-prefix/**", "x/y", "*", "..", "a b"]
    )
    def test_where_literal_cannot_rewrite_the_read_path(self, value):
        loc = "s3://bucket/ais/year=*/month=*/*.parquet"
        sql = f"SELECT * FROM t WHERE year = '{value}' AND month = 3"
        result = build_read_expr(loc, sql, table_format=TableFormat.PARQUET)
        assert result == (
            "read_parquet('s3://bucket/ais/year=*/month=03/*.parquet', "
            "hive_partitioning=true, union_by_name=true)"
        )

    def test_recursive_glob_enables_hive_partitioning(self):
        """A ** glob without explicit hive key segments should enable
        hive_partitioning=true so DuckDB can prune at runtime (#639)."""
        loc = "s3://bucket/omtad/west-grid/**/*.parquet"
        result = build_read_expr(loc, table_format=TableFormat.PARQUET)
        assert "hive_partitioning=true" in result
        assert "union_by_name=true" in result

    def test_recursive_glob_does_not_trigger_narrowing(self):
        """A ** glob should NOT attempt hive narrowing from WHERE predicates
        since there are no key=* segments to replace."""
        loc = "s3://bucket/data/**/*.parquet"
        sql = "SELECT * WHERE vessel_type = 'cargo' AND year = 2020"
        result = build_read_expr(loc, sql, table_format=TableFormat.PARQUET)
        # Should still have ** (not narrowed) but with hive_partitioning=true
        assert "**" in result
        assert "hive_partitioning=true" in result

    def test_single_star_glob_without_hive_keys_no_hive_partitioning(self):
        """A single * glob (not **) without hive key segments should NOT
        enable hive_partitioning — it's a flat directory listing."""
        loc = "s3://bucket/data/*.parquet"
        result = build_read_expr(loc, table_format=TableFormat.PARQUET)
        assert "hive_partitioning" not in result
        assert "union_by_name=true" in result

    def test_hive_glob_narrows_from_where_predicates(self):
        """A hive-aware glob (as produced by register-datasets.sh with
        partition_keys) should narrow from WHERE predicates (#639)."""
        # This is the location that register-datasets.sh now produces
        # for omtad with partition_keys: ["vessel_type", "year"]
        loc = "s3://bucket/ws-123/omtad/west-grid/vessel_type=*/year=*/*.parquet"
        sql = "SELECT * FROM data WHERE vessel_type = 'cargo' AND year = 2020"
        result = build_read_expr(loc, sql, table_format=TableFormat.PARQUET)
        assert "vessel_type=cargo" in result
        assert "year=2020" in result
        # Fully narrowed — no remaining hive wildcards, no hive_partitioning needed
        assert "hive_partitioning" not in result

    def test_hive_glob_partial_narrowing_keeps_hive_mode(self):
        """When only some partition keys match WHERE predicates, the
        remaining wildcards require hive_partitioning=true."""
        loc = "s3://bucket/ws-123/omtad/west-grid/vessel_type=*/year=*/*.parquet"
        sql = "SELECT * FROM data WHERE vessel_type = 'tanker'"
        result = build_read_expr(loc, sql, table_format=TableFormat.PARQUET)
        assert "vessel_type=tanker" in result
        assert "year=*" in result
        assert "hive_partitioning=true" in result


class TestCTEQueryService:
    """Tests for CTEQueryService."""

    @pytest.fixture
    def mock_pool(self):
        mock = AsyncMock()
        mock.query.return_value = []
        return mock

    @pytest.fixture
    def service(self, mock_pool):
        return CTEQueryService(pool=mock_pool)

    @pytest.fixture
    def dataset1(self):
        return MockDataset("Table1", "s3://bucket/table1.parquet")

    @pytest.fixture
    def dataset2(self):
        return MockDataset("Table2", "s3://bucket/table2.parquet")

    def test_build_query_single_dataset(self, service, dataset1):
        """Test building query with single dataset."""
        query = service.build_query("SELECT * FROM Table1", [dataset1])
        # Includes numbered alias and standard aliases
        # (snake_case of Table1 = table1, same as lowered, so no snake alias)
        expected = """
            WITH Table1 AS (SELECT * FROM read_parquet('s3://bucket/table1.parquet')),
                 dataset_1 AS (SELECT * FROM Table1),
                 data AS (SELECT * FROM Table1),
                 source AS (SELECT * FROM Table1),
                 input AS (SELECT * FROM Table1),
                 result AS (SELECT * FROM Table1)
            SELECT * FROM Table1
        """
        assert queries_are_equal(query, expected)

    def test_build_query_multiple_datasets(self, service, dataset1, dataset2):
        """Test building query with multiple datasets."""
        query = service.build_query(
            "SELECT * FROM Table1 JOIN Table2 ON Table1.id = Table2.id",
            [dataset1, dataset2],
        )
        # Includes numbered and standard aliases
        expected = """
            WITH Table1 AS (SELECT * FROM read_parquet('s3://bucket/table1.parquet')),
                 Table2 AS (SELECT * FROM read_parquet('s3://bucket/table2.parquet')),
                 dataset_1 AS (SELECT * FROM Table1),
                 dataset_2 AS (SELECT * FROM Table2),
                 data AS (SELECT * FROM Table1),
                 source AS (SELECT * FROM Table1),
                 input AS (SELECT * FROM Table1),
                 result AS (SELECT * FROM Table1)
            SELECT * FROM Table1 JOIN Table2 ON Table1.id = Table2.id
        """
        assert queries_are_equal(query, expected)

    def test_build_query_with_existing_cte(self, service, dataset1):
        """Test building query that already has a CTE - CTEs are merged."""
        query = service.build_query(
            "WITH temp AS (SELECT 1) SELECT * FROM Table1, temp",
            [dataset1],
        )
        # User's CTE is merged with our CTEs
        expected = """
            WITH Table1 AS (SELECT * FROM read_parquet('s3://bucket/table1.parquet')),
                 dataset_1 AS (SELECT * FROM Table1),
                 data AS (SELECT * FROM Table1),
                 source AS (SELECT * FROM Table1),
                 input AS (SELECT * FROM Table1),
                 result AS (SELECT * FROM Table1),
                 temp AS (SELECT 1)
            SELECT * FROM Table1, temp
        """
        assert queries_are_equal(query, expected)

    def test_build_query_deduplicates_tables(self, service, dataset1):
        """Test that duplicate datasets are only added once."""
        query = service.build_query(
            "SELECT * FROM Table1",
            [dataset1, dataset1],  # Same dataset twice
        )
        # Should only have one CTE
        assert query.count("WITH Table1 AS") == 1

    def test_build_query_standard_aliases(self, service, dataset1):
        """Test that standard aliases (data, source, input, result) work."""
        query = service.build_query("SELECT * FROM data", [dataset1])
        # Query should work because 'data' is aliased to Table1
        assert "data AS (SELECT * FROM Table1)" in query
        assert "source AS (SELECT * FROM Table1)" in query
        assert "input AS (SELECT * FROM Table1)" in query
        assert "result AS (SELECT * FROM Table1)" in query

    def test_build_query_result_alias(self, service, dataset1):
        """Test that 'result' alias resolves queries using FROM result."""
        query = service.build_query("SELECT * FROM result", [dataset1])
        assert "result AS (SELECT * FROM Table1)" in query

    def test_build_query_alias_conflict(self, service):
        """Test that aliases don't conflict with actual table names."""
        # Dataset named 'data' should not get a 'data' alias
        data_dataset = MockDataset("data", "s3://bucket/data.parquet")
        query = service.build_query("SELECT * FROM data", [data_dataset])
        # Should only have one 'data' CTE (the actual table, not the alias)
        assert query.count("data AS") == 1
        # But should still have source, input, and result aliases
        assert "source AS (SELECT * FROM data)" in query
        assert "input AS (SELECT * FROM data)" in query
        assert "result AS (SELECT * FROM data)" in query

    def test_build_query_snake_case_alias(self, service):
        """Test that PascalCase table names get snake_case aliases."""
        dataset = MockDataset("CoastalZone50km", "s3://bucket/coastal.parquet")
        query = service.build_query("SELECT * FROM coastal_zone50km", [dataset])
        # snake_case of CoastalZone50km -> coastal_zone50km
        assert "coastal_zone50km AS (SELECT * FROM CoastalZone50km)" in query
        # numbered alias always present
        assert "dataset_1 AS (SELECT * FROM CoastalZone50km)" in query

    def test_build_query_numbered_aliases(self, service):
        """Test that numbered aliases (dataset_1, dataset_2) are always created."""
        ds1 = MockDataset("AllCounties", "s3://bucket/all.parquet")
        ds2 = MockDataset("CoastalBuffer", "s3://bucket/coast.parquet")
        query = service.build_query(
            "SELECT * FROM dataset_1 JOIN dataset_2", [ds1, ds2]
        )
        assert "dataset_1 AS (SELECT * FROM AllCounties)" in query
        assert "dataset_2 AS (SELECT * FROM CoastalBuffer)" in query

    @pytest.mark.asyncio
    async def test_query_calls_pool(self, service, mock_pool, dataset1):
        """Test that query method calls pool with built query."""
        await service.query([dataset1], "SELECT * FROM Table1")
        mock_pool.query.assert_called_once()
        call_args = mock_pool.query.call_args
        # First positional arg should be the query with CTE
        assert "WITH Table1 AS" in call_args[0][0]

    def test_build_query_with_none_table_name(self, service):
        """build_query should generate fallback name when table_name is None."""
        from unittest.mock import Mock

        # Mock dataset with None table_name
        dataset = Mock()
        dataset.table_name = None
        dataset.id = "test-dataset-123"
        dataset.location = "s3://bucket/data.parquet"
        dataset.table_format = TableFormat.PARQUET

        query = "SELECT * FROM test_dataset_123"
        result = service.build_query(query, [dataset])

        # Should generate table name from ID
        assert "test_dataset_123" in result
        assert "SELECT * FROM read_parquet('s3://bucket/data.parquet')" in result

    def test_build_query_mixed_none_and_valid(self, service):
        """build_query should handle mix of None and valid table names."""
        from unittest.mock import Mock

        dataset1 = Mock()
        dataset1.table_name = "ValidTable"
        dataset1.location = "s3://bucket/valid.parquet"
        dataset1.table_format = TableFormat.PARQUET

        dataset2 = Mock()
        dataset2.table_name = None
        dataset2.id = "fallback-id"
        dataset2.location = "s3://bucket/fallback.parquet"
        dataset2.table_format = TableFormat.PARQUET

        query = "SELECT * FROM ValidTable JOIN fallback_id"
        result = service.build_query(query, [dataset1, dataset2])

        assert "ValidTable AS (SELECT * FROM read_parquet" in result
        assert "fallback_id AS (SELECT * FROM read_parquet" in result


class SpatialMockDataset(MockDataset):
    """Mock dataset that declares a geometry column."""

    def __init__(
        self,
        table_name: str,
        location: str,
        geometry_column: str | None = "geometry",
        table_format: TableFormat = TableFormat.PARQUET,
    ):
        super().__init__(table_name, location, table_format)
        self.geometry_column = geometry_column


class TestBuildCteBodyExpr:
    """Tests for geometry-aware CTE body construction (see #500)."""

    def test_non_spatial_dataset_is_plain_select(self):
        ds = MockDataset("T", "s3://bucket/t.parquet")
        body = build_cte_body_expr(ds, "read_parquet('s3://bucket/t.parquet')")
        assert body == "SELECT * FROM read_parquet('s3://bucket/t.parquet')"

    def test_bare_location_string_is_plain_select(self):
        body = build_cte_body_expr("s3://bucket/t.parquet", "iceberg_scan('x')")
        assert body == "SELECT * FROM iceberg_scan('x')"

    def test_spatial_dataset_casts_geometry_to_native(self):
        ds = SpatialMockDataset("T", "s3://bucket/t.parquet")
        body = build_cte_body_expr(ds, "iceberg_scan('s3://bucket/t')")
        # CAST(... AS GEOMETRY) parses WKT text (Iceberg) and is an identity
        # no-op on native GEOMETRY (GeoParquet) — correct for both formats.
        assert body == (
            'SELECT * REPLACE (CAST("geometry" AS GEOMETRY) AS "geometry") '
            "FROM iceberg_scan('s3://bucket/t')"
        )

    def test_custom_geometry_column_name(self):
        ds = SpatialMockDataset("T", "s3://bucket/t.parquet", geometry_column="geom")
        body = build_cte_body_expr(ds, "iceberg_scan('x')")
        assert 'CAST("geom" AS GEOMETRY) AS "geom"' in body

    def test_none_geometry_column_is_plain_select(self):
        ds = SpatialMockDataset("T", "s3://bucket/t.parquet", geometry_column=None)
        body = build_cte_body_expr(ds, "iceberg_scan('x')")
        assert body == "SELECT * FROM iceberg_scan('x')"

    def test_invalid_identifier_is_rejected(self):
        # Defense-in-depth: a non-identifier geometry column must not be
        # interpolated into the CAST expression.
        ds = SpatialMockDataset("T", "s3://bucket/t.parquet", geometry_column="a; DROP")
        body = build_cte_body_expr(ds, "iceberg_scan('x')")
        assert body == "SELECT * FROM iceberg_scan('x')"

    def test_build_query_wraps_geometry_in_cte(self):
        service = CTEQueryService(pool=AsyncMock())
        ds = SpatialMockDataset("Fires", "s3://bucket/fires")
        query = service.build_query(
            "SELECT ST_Distance_Spheroid(geometry, ST_Point(-77, 38)) FROM Fires",
            [ds],
        )
        assert 'Fires AS (SELECT * REPLACE (CAST("geometry" AS GEOMETRY)' in query
        # Downstream aliases still reference the wrapped table, not re-wrap.
        assert "data AS (SELECT * FROM Fires)" in query


class TestGeometryCastEndToEnd:
    """Live-DuckDB proof that the CTE cast fixes #500.

    Reproduces the bug: geometry stored as WKT text (VARCHAR, how Iceberg
    stores it) makes spatial functions return NULL / fail to bind. The
    build_cte_body_expr cast normalizes it to native GEOMETRY.
    """

    @pytest.fixture
    async def pool(self):
        from fangorn.heartwood.duckdb import AsyncDuckDBPool

        pool = AsyncDuckDBPool(memory_limit_gb=1, pool_size=1, thread_limit=1)
        yield pool
        await pool.shutdown()

    @pytest.mark.asyncio
    async def test_spatial_fn_on_wkt_text_without_cast_is_broken(self, pool):
        # A WKT-text geometry column (VARCHAR) — spatial fn cannot bind.
        sql = (
            "WITH t AS (SELECT 'POINT(-77.036 38.895)' AS geometry) "
            "SELECT ST_Distance_Spheroid(geometry, ST_Point(-77.0, 38.0)) AS d "
            "FROM t"
        )
        with pytest.raises(Exception, match="(?i)no function matches|binder"):
            await pool.query(sql)

    @pytest.mark.asyncio
    async def test_spatial_fn_works_after_cte_cast(self, pool):
        # With the cast the same column supports ST_Distance_Spheroid directly.
        body = build_cte_body_expr(
            SpatialMockDataset("t", "s3://b/t"),
            "(SELECT 'POINT(-77.036 38.895)' AS geometry)",
        )
        sql = (
            f"WITH t AS ({body}) "
            "SELECT ST_Distance_Spheroid(geometry, ST_Point(-77.0, 38.0)) AS d "
            "FROM t"
        )
        result = await pool.query(sql)
        assert result["d"].iloc[0] > 0  # ~22.8km, a real spheroid distance

    @pytest.mark.asyncio
    async def test_cast_is_noop_on_native_geometry(self, pool):
        # CAST(... AS GEOMETRY) on an already-native GEOMETRY column is an
        # identity no-op — proves the GeoParquet path is not regressed.
        body = build_cte_body_expr(
            SpatialMockDataset("t", "s3://b/t"),
            "(SELECT ST_Point(-118.24, 34.05) AS geometry)",
        )
        sql = f"WITH t AS ({body}) SELECT ST_AsText(geometry) AS wkt FROM t"
        result = await pool.query(sql)
        assert "POINT" in result["wkt"].iloc[0]


class TestDuckDBQueryBuilder:
    """Tests for DuckDBQueryBuilder."""

    @pytest.fixture
    def builder(self):
        return DuckDBQueryBuilder("test_table")

    def test_select_all(self, builder):
        """Test SELECT * query."""
        builder.select()
        assert builder.query == "SELECT * FROM test_table"

    def test_select_columns(self, builder):
        """Test SELECT with specific columns."""
        builder.select(["col1", "col2"])
        assert builder.query == 'SELECT "col1","col2" FROM test_table'

    def test_select_with_geometry(self, builder):
        """Test SELECT with geometry column gets special handling."""
        builder.select(["id", "geometry"])
        assert "ST_AsText(geometry) as geometry" in builder.query
        assert "* EXCLUDE (geometry)" not in builder.query

    def test_select_star_with_geometry(self, builder):
        """Test SELECT * with geometry column."""
        builder.select(["*", "geometry"])
        assert "ST_AsText(geometry) as geometry" in builder.query
        assert "* EXCLUDE (geometry)" in builder.query

    def test_count(self, builder):
        """Test COUNT query."""
        builder.count()
        assert builder.query == "SELECT COUNT(*) as count FROM test_table"

    def test_equals(self, builder):
        """Test equality filter."""
        builder.select()
        builder.equals("status", "active")
        assert builder.query == 'SELECT * FROM test_table WHERE "status" = $status'
        assert builder.params == {"status": "active"}

    def test_like(self, builder):
        """Test LIKE filter."""
        builder.select()
        builder.like("name", "test")
        assert 'ILIKE $"name"' in builder.query
        assert builder.params == {"name": "%test%"}

    def test_limit(self, builder):
        """Test LIMIT clause."""
        builder.select()
        builder.limit(10)
        assert builder.query == "SELECT * FROM test_table LIMIT $limit"
        assert builder.params == {"limit": 10}

    def test_limit_with_offset(self, builder):
        """Test LIMIT with OFFSET."""
        builder.select()
        builder.limit(10, offset=20)
        assert "LIMIT $limit OFFSET $offset" in builder.query
        assert builder.params == {"limit": 10, "offset": 20}

    def test_order(self, builder):
        """Test ORDER BY clause."""
        builder.select()
        builder.order("created_at", "DESC")
        assert builder.query == 'SELECT * FROM test_table ORDER BY "created_at" DESC'

    def test_combined_query(self, builder):
        """Test combining multiple clauses."""
        builder.select(["id", "name"])
        builder.equals("status", "active")
        builder.order("name", "ASC")
        builder.limit(10)

        query = builder.query
        assert '"id","name"' in query
        assert '"status" = $status' in query
        assert 'ORDER BY "name" ASC' in query
        assert "LIMIT $limit" in query

    def test_no_select_raises(self, builder):
        """Test that query without select raises error."""
        with pytest.raises(ValueError, match="No select clause defined"):
            _ = builder.query


class TestCTEQueryServiceSecurity:
    """Security tests for CTEQueryService dataset location validation."""

    @pytest.fixture
    def mock_pool(self):
        mock = AsyncMock()
        mock.query.return_value = []
        return mock

    @pytest.fixture
    def service(self, mock_pool):
        return CTEQueryService(pool=mock_pool)

    def test_validate_location_accepts_valid_s3_path(self, service):
        """Valid S3 paths should pass validation."""
        valid_paths = [
            "s3://bucket/path/to/file.parquet",
            "s3a://bucket/path/to/file.parquet",
            "s3://my-bucket-123/folder/subfolder/data.parquet",
            "s3://bucket/file.parquet",
        ]
        for path in valid_paths:
            # Should not raise
            result = service._validate_dataset_location(path)
            assert result == path

    def test_validate_location_rejects_local_paths(self, service):
        """Local filesystem paths should be rejected."""
        invalid_paths = [
            "/local/path/to/file.parquet",
            "./relative/path/file.parquet",
            "../relative/path/file.parquet",
            "file:///local/path/file.parquet",
            "C:\\Windows\\path\\file.parquet",
        ]
        for path in invalid_paths:
            with pytest.raises(ValueError, match="only S3 paths are allowed"):
                service._validate_dataset_location(path)

    def test_validate_location_rejects_path_traversal(self, service):
        """Paths with .. should be rejected to prevent traversal attacks."""
        invalid_paths = [
            "s3://bucket/../etc/passwd",
            "s3://bucket/path/../../../file.parquet",
            "s3://bucket/normal/path/../sensitive/data.parquet",
        ]
        for path in invalid_paths:
            with pytest.raises(ValueError, match="path traversal patterns"):
                service._validate_dataset_location(path)

    def test_validate_location_rejects_empty_string(self, service):
        """Empty location should be rejected."""
        with pytest.raises(ValueError, match="cannot be empty"):
            service._validate_dataset_location("")

    def test_validate_location_rejects_triple_slash(self, service):
        """Triple slashes (absolute paths) should be rejected."""
        invalid_paths = [
            "s3:///etc/passwd",
            "s3a:///etc/passwd",
        ]
        for path in invalid_paths:
            with pytest.raises(ValueError, match="absolute paths with triple slashes"):
                service._validate_dataset_location(path)

    def test_validate_location_rejects_missing_bucket(self, service):
        """Paths without bucket name should be rejected."""
        # Test cases with expected error messages
        test_cases = [
            ("s3://", "must include both bucket name and object key"),
            ("s3://bucket", "must include both bucket name and object key"),
        ]
        for path, expected_error in test_cases:
            with pytest.raises(ValueError, match=expected_error):
                service._validate_dataset_location(path)

    def test_build_query_validates_location(self, service):
        """build_query should validate locations before building SQL."""
        malicious_dataset = MockDataset("Table1", "/etc/passwd")

        with pytest.raises(ValueError, match="only S3 paths are allowed"):
            service.build_query("SELECT * FROM Table1", [malicious_dataset])

    def test_build_query_rejects_path_traversal_in_location(self, service):
        """build_query should reject path traversal attempts."""
        traversal_dataset = MockDataset("Table1", "s3://bucket/../../../etc/passwd")

        with pytest.raises(ValueError, match="path traversal patterns"):
            service.build_query("SELECT * FROM Table1", [traversal_dataset])
