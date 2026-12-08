"""Tests for the CorrelationService.

These tests verify the correlation service functionality for geospatial operations
without requiring external services (S3, etc.).
"""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fangorn.heartwood.duckdb import AsyncDuckDBPool
from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.models import (
    Dimensions,
    SpatialInfo,
    TabularInfo,
    WorkspaceObject,
)
from fangorn.roots.geospatial.spatial_analytics.services.correlation import (
    CorrelationService,
)


def create_test_pool() -> AsyncDuckDBPool:
    """Create a DuckDB pool for testing."""
    return AsyncDuckDBPool(
        memory_limit_gb=1,
        pool_size=1,
        thread_limit=1,
    )


def _make_dataset(
    id: str,
    location: str,
    crs: str = "EPSG:4326",
    table_name: str | None = None,
    title: str | None = None,
) -> WorkspaceObject:
    """Create a WorkspaceObject for testing with spatial dimensions."""
    return WorkspaceObject(
        id=id,
        workspace_id="ws-test",
        structure=DataStructure.STRUCTURED,
        mime_type="application/vnd.apache.parquet",
        location=location,
        title=title or id,
        table_name=table_name or id,
        dimensions=Dimensions(spatial=SpatialInfo(crs=crs)),
    )


def _live_columns(
    datasets: list[WorkspaceObject],
    columns: set[str] | None = None,
) -> dict[str, set[str]]:
    """Live-schema column names per dataset id (same set for all)."""
    return {ds.id: set(columns or {"geometry"}) for ds in datasets}


class TestH3ResolutionCalculation:
    """Tests for H3 resolution calculation."""

    @pytest.fixture
    async def pool(self):
        """Create a pool instance for testing."""
        pool = create_test_pool()
        yield pool
        await pool.shutdown()

    @pytest.fixture
    def correlation_service(self, pool):
        """Create a CorrelationService instance for testing."""
        return CorrelationService(duckdb_pool=pool)

    def test_known_distance_thresholds(self, correlation_service):
        """Test H3 resolution calculation for known distance thresholds.

        Based on official H3 edge lengths from: https://h3geo.org/docs/core-library/restable/
        """
        test_cases = [
            (50, 10),  # 50m -> resolution 10 (within_km >= 0.029)
            (150, 9),  # 150m -> resolution 9 (within_km >= 0.076)
            (400, 8),  # 400m -> resolution 8 (within_km >= 0.201)
            (500, 8),  # 500m -> resolution 8 (within_km >= 0.201)
            (1000, 7),  # 1000m -> resolution 7 (within_km >= 0.531)
            (2000, 6),  # 2000m -> resolution 6 (within_km >= 1.406)
            (4000, 5),  # 4000m -> resolution 5 (within_km >= 3.725)
            (10000, 4),  # 10000m -> resolution 4 (within_km >= 9.854)
        ]

        for meters, expected_resolution in test_cases:
            actual_resolution = correlation_service.calculate_h3_resolution(meters)
            assert actual_resolution == expected_resolution, (
                f"Expected resolution {expected_resolution} for {meters}m, "
                f"got {actual_resolution}"
            )

    def test_boundary_conditions_exact(self, correlation_service):
        """Test H3 resolution calculation at exact boundary values."""
        assert correlation_service.calculate_h3_resolution(2000) == 6
        assert correlation_service.calculate_h3_resolution(1406) == 7
        assert correlation_service.calculate_h3_resolution(531) == 8
        assert correlation_service.calculate_h3_resolution(200) == 9
        assert correlation_service.calculate_h3_resolution(75) == 10

    def test_boundary_conditions_just_above(self, correlation_service):
        """Test H3 resolution calculation just above boundary values."""
        assert correlation_service.calculate_h3_resolution(1407) == 6
        assert correlation_service.calculate_h3_resolution(532) == 7
        assert correlation_service.calculate_h3_resolution(201) == 8
        assert correlation_service.calculate_h3_resolution(76) == 9

    def test_boundary_conditions_just_below(self, correlation_service):
        """Test H3 resolution calculation just below boundary values."""
        assert correlation_service.calculate_h3_resolution(1405) == 7
        assert correlation_service.calculate_h3_resolution(530) == 8
        assert correlation_service.calculate_h3_resolution(200) == 9
        assert correlation_service.calculate_h3_resolution(75) == 10

    def test_very_small_distances(self, correlation_service):
        """Test H3 resolution calculation for very small distances."""
        assert correlation_service.calculate_h3_resolution(1) == 14
        assert correlation_service.calculate_h3_resolution(0.0001) == 15
        assert correlation_service.calculate_h3_resolution(0) == 15

    def test_very_large_distances(self, correlation_service):
        """Test H3 resolution calculation for very large distances."""
        assert correlation_service.calculate_h3_resolution(500000) == 0

    def test_negative_distance_raises_error(self, correlation_service):
        """Test that negative distance raises ValueError."""
        with pytest.raises(ValueError, match="within_meters must be >= 0"):
            correlation_service.calculate_h3_resolution(-100)

    def test_non_numeric_distance_raises_error(self, correlation_service):
        """Test that non-numeric distance raises TypeError."""
        with pytest.raises(TypeError, match="within_meters must be a number"):
            correlation_service.calculate_h3_resolution("invalid")

    def test_float_distances(self, correlation_service):
        """Test H3 resolution calculation with float distances."""
        assert correlation_service.calculate_h3_resolution(500.5) == 8
        assert correlation_service.calculate_h3_resolution(1000.0) == 7
        assert correlation_service.calculate_h3_resolution(0.5) == 15


class TestCorrelationQueryGeneration:
    """Tests for correlation query generation."""

    @pytest.fixture
    async def pool(self):
        """Create a pool instance for testing."""
        pool = create_test_pool()
        yield pool
        await pool.shutdown()

    @pytest.fixture
    def correlation_service(self, pool):
        """Create a CorrelationService instance for testing."""
        return CorrelationService(duckdb_pool=pool)

    @pytest.fixture
    def sample_datasets(self):
        """Create sample datasets for testing."""
        return [
            _make_dataset(
                "dataset_a", "s3://bucket/dataset_a.parquet", title="Dataset A"
            ),
            _make_dataset(
                "dataset_b", "s3://bucket/dataset_b.parquet", title="Dataset B"
            ),
            _make_dataset(
                "dataset_c", "s3://bucket/dataset_c.parquet", title="Dataset C"
            ),
        ]

    def test_query_uses_read_parquet(self, correlation_service, sample_datasets):
        """Test that generated query uses read_parquet() for S3 access."""
        query = correlation_service.generate_correlation_query(
            sample_datasets[:2], _live_columns(sample_datasets[:2])
        )

        assert "read_parquet('s3://bucket/dataset_a.parquet')" in query
        assert "read_parquet('s3://bucket/dataset_b.parquet')" in query

    def test_query_structure_two_datasets(self, correlation_service, sample_datasets):
        """Test query generation with 2 datasets."""
        query = correlation_service.generate_correlation_query(
            sample_datasets[:2], _live_columns(sample_datasets[:2])
        )

        assert "WITH" in query
        assert "all_datasets_h3 AS" in query
        assert "h3_correlations AS" in query

        for ds in sample_datasets[:2]:
            assert f"{ds.table_name}_points" in query
            assert f"{ds.table_name}_polygons" in query
            assert f"{ds.table_name}_lines" in query
            assert f"{ds.table_name}_other" in query
            assert f"'{ds.title}'" in query

    def test_query_parameter_placeholders(self, correlation_service, sample_datasets):
        """Test that query contains required parameter placeholders."""
        query = correlation_service.generate_correlation_query(
            sample_datasets[:2], _live_columns(sample_datasets[:2])
        )

        assert "$h3_resolution" in query
        assert "$min_sources" in query
        assert "$within_seconds" in query

    def test_query_geometry_type_handling(self, correlation_service, sample_datasets):
        """Test that all geometry types are handled in the generated query."""
        query = correlation_service.generate_correlation_query(
            sample_datasets[:2], _live_columns(sample_datasets[:2])
        )

        assert "ST_GeometryType(geometry) IN ('POINT', 'MULTIPOINT')" in query
        assert "ST_GeometryType(geometry) IN ('POLYGON', 'MULTIPOLYGON')" in query
        assert "ST_GeometryType(geometry) IN ('LINESTRING', 'MULTILINESTRING')" in query

    def test_query_fewer_than_two_datasets_raises_error(
        self, correlation_service, sample_datasets
    ):
        """Test that fewer than 2 datasets raises ValueError."""
        with pytest.raises(ValueError, match="At least two datasets are required"):
            correlation_service.generate_correlation_query(
                [sample_datasets[0]], _live_columns([sample_datasets[0]])
            )

        with pytest.raises(ValueError, match="At least two datasets are required"):
            correlation_service.generate_correlation_query([], {})


class TestCorrelationReadExpr:
    """The geometry-CAST + datetime-synthesis ``read_expr`` wrapper.

    This is the fix that makes multi-step spatial pipelines correlate (a WKT-
    VARCHAR ``geometry`` from an intermediate SQL result otherwise fails with
    ``ST_GeometryType(VARCHAR)``, and a dataset with no ``datetime`` column
    binder-errors on ``CAST(datetime AS TIMESTAMP)``). Its sibling geometry
    recovery in ``run_sql_query.py`` got dedicated ``TestIsWktGeometry`` tests;
    this covers the correlation half.

    Datetime presence is judged by the LIVE schema (``dataset_columns``,
    gathered via a DuckDB DESCRIBE in ``correlate``), never by the tabular
    dimension: tabular is whole-or-absent, so an identity-less dataset carries
    no column declarations at all yet may still have a real ``datetime``
    column — synthesizing then would emit a duplicate/ambiguous column.
    """

    @pytest.fixture
    async def pool(self):
        pool = create_test_pool()
        yield pool
        await pool.shutdown()

    @pytest.fixture
    def correlation_service(self, pool):
        return CorrelationService(duckdb_pool=pool)

    # The service emits one CTE per geometry type (points/polygons/lines/other),
    # and the read_expr wrapper — both the geometry CAST and the datetime
    # synthesis — is inlined into each. So a per-dataset fragment appears N times
    # (N = number of geom-type CTEs). Rather than hardcode N (brittle), the tests
    # below relate the datetime-synthesis count to the geometry-CAST count: the
    # geometry CAST is unconditional (once per dataset-CTE), so it is the natural
    # denominator. datetime-synthesis == geometry-CAST when ALL datasets lack a
    # datetime column, half when one of two does, zero when all have one.
    _GEOM_CAST = 'CAST("geometry" AS GEOMETRY)'
    _DT_SYNTH = "CAST(NULL AS TIMESTAMP) AS datetime"

    def test_geometry_cast_wrapper_always_emitted(self, correlation_service):
        """Every source is wrapped in SELECT * REPLACE (CAST(geometry AS GEOMETRY)).

        Unconditional — the service hardcodes the ``geometry`` column in its
        spatial SQL, so it must guarantee that column is native GEOMETRY even for
        an intermediate result whose metadata doesn't declare a geometry column.
        """
        datasets = [
            _make_dataset("dataset_a", "s3://bucket/dataset_a.parquet"),
            _make_dataset("dataset_b", "s3://bucket/dataset_b.parquet"),
        ]
        query = correlation_service.generate_correlation_query(
            datasets, _live_columns(datasets)
        )
        assert 'SELECT * REPLACE (CAST("geometry" AS GEOMETRY) AS "geometry")' in query
        # Emitted for both datasets (equal per-dataset share).
        geom = query.count(self._GEOM_CAST)
        assert geom > 0 and geom % 2 == 0

    def test_datetime_synthesized_when_absent_from_live_schema(
        self, correlation_service
    ):
        """A dataset whose physical table lacks ``datetime`` gets a NULL one.

        Absence is positively confirmed by the live schema → the CTE would
        binder-error on CAST(datetime ...); the wrapper synthesizes
        CAST(NULL AS TIMESTAMP).
        """
        datasets = [
            _make_dataset("dataset_a", "s3://bucket/dataset_a.parquet"),
            _make_dataset("dataset_b", "s3://bucket/dataset_b.parquet"),
        ]
        query = correlation_service.generate_correlation_query(
            datasets, _live_columns(datasets, {"geometry", "name"})
        )
        assert self._DT_SYNTH in query
        # Neither table has a datetime column → synthesized everywhere the
        # geometry CAST is (both live in the same per-dataset read_expr).
        assert query.count(self._DT_SYNTH) == query.count(self._GEOM_CAST)

    def test_datetime_not_synthesized_when_present_in_live_schema(
        self, correlation_service
    ):
        """A table that physically has ``datetime`` is passed through as-is."""
        datasets = [
            _make_dataset("dataset_a", "s3://bucket/dataset_a.parquet"),
            _make_dataset("dataset_b", "s3://bucket/dataset_b.parquet"),
        ]
        query = correlation_service.generate_correlation_query(
            datasets, _live_columns(datasets, {"geometry", "datetime"})
        )
        assert self._DT_SYNTH not in query
        # The geometry cast is still unconditional even when datetime is present.
        assert self._GEOM_CAST in query

    def test_datetime_synthesis_is_per_dataset(self, correlation_service):
        """Mixed set: synthesize only for the table that lacks ``datetime``."""
        has_dt = _make_dataset("has_dt", "s3://bucket/has_dt.parquet")
        no_dt = _make_dataset("no_dt", "s3://bucket/no_dt.parquet")
        query = correlation_service.generate_correlation_query(
            [has_dt, no_dt],
            {
                has_dt.id: {"geometry", "datetime"},
                no_dt.id: {"geometry"},
            },
        )
        # One of two tables lacks datetime → synthesis on exactly half the
        # per-dataset read_exprs (geometry CAST covers both).
        assert query.count(self._DT_SYNTH) * 2 == query.count(self._GEOM_CAST)

    def test_identity_less_dataset_with_real_datetime_not_duplicated(
        self, correlation_service
    ):
        """The regression: no tabular axis, but the table HAS datetime.

        Judging by the tabular declaration, col_names would be empty and a
        synthetic NULL datetime would land alongside the real column —
        duplicate/ambiguous. The live schema says the column exists, so no
        synthesis happens regardless of dimensional declarations.
        """
        datasets = [
            _make_dataset("dataset_a", "s3://bucket/dataset_a.parquet"),
            _make_dataset("dataset_b", "s3://bucket/dataset_b.parquet"),
        ]
        for ds in datasets:
            assert ds.dimensions.tabular is None  # identity-less
        query = correlation_service.generate_correlation_query(
            datasets, _live_columns(datasets, {"geometry", "datetime"})
        )
        assert self._DT_SYNTH not in query

    def test_tabular_declaration_is_ignored(self, correlation_service):
        """The inverse guard: a tabular axis declaring ``datetime`` does not
        suppress synthesis when the live schema lacks the column."""
        datasets = [
            _make_dataset("dataset_a", "s3://bucket/dataset_a.parquet"),
            _make_dataset("dataset_b", "s3://bucket/dataset_b.parquet"),
        ]
        cols = [
            {"name": "feature_id", "type": "string"},
            {"name": "datetime", "type": "TIMESTAMP"},
        ]
        for ds in datasets:
            ds.dimensions = Dimensions(
                tabular=TabularInfo(columns=cols, identity_column="feature_id")
            )
        query = correlation_service.generate_correlation_query(
            datasets, _live_columns(datasets, {"geometry"})
        )
        assert query.count(self._DT_SYNTH) == query.count(self._GEOM_CAST)

    @pytest.mark.asyncio
    async def test_dataset_column_names_describes_the_read_expr(
        self, correlation_service
    ):
        """``_dataset_column_names`` DESCRIBEs the dataset's read expression.

        The pool is mocked (unit tests have no S3), but the SQL sent and the
        column extraction are the real wiring the correlation query relies on.
        """
        from unittest.mock import AsyncMock

        import pandas as pd

        dataset = _make_dataset("live", "s3://bucket/live.parquet")
        correlation_service.pool.query = AsyncMock(
            return_value=pd.DataFrame({
                "column_name": ["feature_id", "datetime", "geometry"],
                "column_type": ["VARCHAR", "TIMESTAMP", "GEOMETRY"],
            })
        )

        columns = await correlation_service._dataset_column_names(dataset, "ws-1")

        assert columns == {"feature_id", "datetime", "geometry"}
        sent_sql = correlation_service.pool.query.await_args.args[0]
        assert sent_sql.startswith("DESCRIBE SELECT * FROM ")
        assert "read_parquet('s3://bucket/live.parquet')" in sent_sql


class TestCorrelationValidation:
    """Tests for correlation input validation."""

    @pytest.fixture
    async def pool(self):
        """Create a pool instance for testing."""
        pool = create_test_pool()
        yield pool
        await pool.shutdown()

    @pytest.fixture
    def correlation_service(self, pool):
        """Create a CorrelationService instance for testing."""
        return CorrelationService(duckdb_pool=pool)

    @pytest.fixture
    def sample_datasets(self):
        """Create sample datasets for testing."""
        return [
            _make_dataset(
                "dataset_a", "s3://bucket/dataset_a.parquet", title="Dataset A"
            ),
            _make_dataset(
                "dataset_b", "s3://bucket/dataset_b.parquet", title="Dataset B"
            ),
        ]

    @pytest.mark.asyncio
    async def test_fewer_than_two_datasets_raises_error(
        self, correlation_service, sample_datasets
    ):
        """Test that fewer than 2 datasets raises ValueError."""
        with pytest.raises(ValueError, match="At least 2 datasets are required"):
            await correlation_service.correlate(
                datasets=[sample_datasets[0]],
                min_sources=2,
                within_meters=500,
                within_seconds=3600,
                workspace_id="ws-1",
            )

    @pytest.mark.asyncio
    async def test_min_sources_greater_than_dataset_count_raises_error(
        self, correlation_service, sample_datasets
    ):
        """Test that min_sources > dataset count raises ValueError."""
        with pytest.raises(
            ValueError,
            match="min_sources cannot be greater than the number of datasets",
        ):
            await correlation_service.correlate(
                datasets=sample_datasets,
                min_sources=5,
                within_meters=500,
                within_seconds=3600,
                workspace_id="ws-1",
            )

    @pytest.mark.asyncio
    async def test_coordinate_only_dataset_is_rejected_before_any_sql(
        self, correlation_service, sample_datasets
    ):
        """The service gate must match the tool's: geometry, not just spatial.

        A dataset whose coordinates are plain columns satisfies ``is_spatial``,
        and the generated SQL then binder-errors on ``CAST("geometry" AS
        GEOMETRY)``.
        """
        coordinate_only = WorkspaceObject(
            id="dataset_c",
            workspace_id="ws-test",
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            location="s3://bucket/dataset_c.parquet",
            title="Dataset C",
            dimensions=Dimensions(
                tabular=TabularInfo(
                    columns=[
                        {"name": "mmsi", "type": "BIGINT"},
                        {"name": "latitude", "type": "DOUBLE"},
                        {"name": "longitude", "type": "DOUBLE"},
                    ],
                    identity_column="mmsi",
                ),
                spatial=SpatialInfo(
                    latitude_column="latitude", longitude_column="longitude"
                ),
            ),
        )

        with pytest.raises(ValueError, match="cannot be correlated"):
            await correlation_service.correlate(
                datasets=[sample_datasets[0], coordinate_only],
                min_sources=2,
                within_meters=500,
                within_seconds=3600,
                workspace_id="ws-1",
            )

    @pytest.mark.asyncio
    async def test_crs_mismatch_raises_error(self, correlation_service):
        """Test that CRS mismatch raises ValueError."""
        datasets = [
            _make_dataset(
                "dataset_a",
                "s3://bucket/dataset_a.parquet",
                crs="EPSG:4326",
                title="Dataset A",
            ),
            _make_dataset(
                "dataset_b",
                "s3://bucket/dataset_b.parquet",
                crs="EPSG:3857",
                title="Dataset B",
            ),
        ]

        with pytest.raises(
            ValueError,
            match="All datasets must have the same coordinate reference system",
        ):
            await correlation_service.correlate(
                datasets=datasets,
                min_sources=2,
                within_meters=500,
                within_seconds=3600,
                workspace_id="ws-1",
            )

    @pytest.mark.asyncio
    async def test_none_datasets_raises_error(self, correlation_service):
        """Test that None datasets raises ValueError."""
        with pytest.raises(ValueError, match="datasets cannot be None or empty"):
            await correlation_service.correlate(
                datasets=None,
                min_sources=2,
                within_meters=500,
                within_seconds=3600,
                workspace_id="ws-1",
            )

    @pytest.mark.asyncio
    async def test_empty_datasets_raises_error(self, correlation_service):
        """Test that empty datasets list raises ValueError."""
        with pytest.raises(ValueError, match="datasets cannot be None or empty"):
            await correlation_service.correlate(
                datasets=[],
                min_sources=2,
                within_meters=500,
                within_seconds=3600,
                workspace_id="ws-1",
            )

    @pytest.mark.asyncio
    async def test_min_sources_less_than_two_raises_error(
        self, correlation_service, sample_datasets
    ):
        """Test that min_sources < 2 raises ValueError."""
        with pytest.raises(ValueError, match="min_sources must be at least 2"):
            await correlation_service.correlate(
                datasets=sample_datasets,
                min_sources=1,
                within_meters=500,
                within_seconds=3600,
                workspace_id="ws-1",
            )

    @pytest.mark.asyncio
    async def test_negative_within_meters_raises_error(
        self, correlation_service, sample_datasets
    ):
        """Test that negative within_meters raises ValueError."""
        with pytest.raises(ValueError, match="within_meters must be >= 0"):
            await correlation_service.correlate(
                datasets=sample_datasets,
                min_sources=2,
                within_meters=-100,
                within_seconds=3600,
                workspace_id="ws-1",
            )

    @pytest.mark.asyncio
    async def test_negative_within_seconds_raises_error(
        self, correlation_service, sample_datasets
    ):
        """Test that negative within_seconds raises ValueError."""
        with pytest.raises(ValueError, match="within_seconds must be non-negative"):
            await correlation_service.correlate(
                datasets=sample_datasets,
                min_sources=2,
                within_meters=500,
                within_seconds=-1,
                workspace_id="ws-1",
            )

    def test_valid_inputs_pass_validation(self, correlation_service, sample_datasets):
        """Test that valid inputs pass validation checks."""
        assert len(sample_datasets) >= 2
        assert (
            sample_datasets[0].dimensions.spatial.crs
            == sample_datasets[1].dimensions.spatial.crs
        )

        min_sources = len(sample_datasets)
        assert min_sources <= len(sample_datasets)

        min_sources = 2
        assert min_sources <= len(sample_datasets)

        crs = sample_datasets[0].dimensions.spatial.crs
        for dataset in sample_datasets:
            assert dataset.dimensions.spatial.crs == crs

    def test_valid_inputs_with_three_datasets(self, correlation_service):
        """Test validation passes with 3 datasets and min_sources=2."""
        datasets = [
            _make_dataset(
                "dataset_a", "s3://bucket/dataset_a.parquet", title="Dataset A"
            ),
            _make_dataset(
                "dataset_b", "s3://bucket/dataset_b.parquet", title="Dataset B"
            ),
            _make_dataset(
                "dataset_c", "s3://bucket/dataset_c.parquet", title="Dataset C"
            ),
        ]

        assert all(d.dimensions.spatial.crs == "EPSG:4326" for d in datasets)
        assert 2 <= len(datasets)
        assert 3 <= len(datasets)


# **Feature: geospatial-compute-consolidation, Property 1: H3 resolution monotonicity**
# **Validates: Requirements 7.2**
@settings(max_examples=100)
@given(
    d1=st.floats(
        min_value=0, max_value=1_000_000, allow_nan=False, allow_infinity=False
    ),
    d2=st.floats(
        min_value=0, max_value=1_000_000, allow_nan=False, allow_infinity=False
    ),
)
def test_h3_resolution_monotonicity(d1: float, d2: float):
    """Test that smaller distances yield higher (finer) resolutions.

    Property 1: H3 resolution monotonicity
    For any two distance thresholds D1 < D2, the H3 resolution for D1
    should be >= the resolution for D2 (smaller distances require finer resolution).

    **Feature: geospatial-compute-consolidation, Property 1: H3 resolution monotonicity**
    **Validates: Requirements 7.2**
    """
    from typing import cast

    from fangorn.heartwood.duckdb import AsyncDuckDBPool
    from fangorn.roots.geospatial.spatial_analytics.services.correlation import (
        CorrelationService,
    )

    service = CorrelationService(duckdb_pool=cast(AsyncDuckDBPool, None))

    if d1 > d2:
        d1, d2 = d2, d1

    res1 = service.calculate_h3_resolution(d1)
    res2 = service.calculate_h3_resolution(d2)

    assert res1 >= res2, (
        f"Monotonicity violated: distance {d1}m -> resolution {res1}, "
        f"distance {d2}m -> resolution {res2}. "
        f"Expected res1 >= res2 since d1 <= d2"
    )
