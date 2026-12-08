"""Correlation service for space-time analysis using H3 spatial binning.

This module provides the CorrelationService for computing spatial-temporal
correlations across multiple datasets using H3 hexagonal indexing and DuckDB.

The service reads parquet files directly from S3 using DuckDB's read_parquet()
function, following the Spark-like worker model.
"""

import geopandas as gpd
import h3
import numpy as np
import pandas as pd

from fangorn.heartwood.duckdb import AsyncDuckDBPool, sql_quote
from fangorn.heartwood.duckdb.queries import build_read_expr
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject

# H3 supports resolutions 0-15, gather all but the last since we'll use res+1 in edge lengths
H3_RESOLUTIONS = list(range(0, 15))

# Map resolution -> edge_length(res+1) to pick the next largest resolution
H3_EDGE_LENGTHS = {
    res: h3.average_hexagon_edge_length(res + 1) for res in H3_RESOLUTIONS
}


def _column_names(dataset: WorkspaceObject) -> set[str]:
    """The dataset's declared column names, empty when its schema is unknown."""
    tabular = dataset.dimensions.tabular if dataset.dimensions else None
    return {
        c.get("name")
        for c in (tabular.columns if tabular else None) or []
        if isinstance(c, dict)
    }


def correlation_input_error(dataset: WorkspaceObject) -> str | None:
    """Why this dataset cannot be correlated, or None if it can.

    The correlation SQL reads a ``geometry`` column, while ``is_spatial`` is also
    true for a dataset whose coordinates are plain numeric columns — that one has
    to be turned away here, with the reason, rather than dying on a DuckDB binder
    error the agent cannot act on. A dataset whose schema is unknown is let
    through: absent metadata is not evidence of absent geometry.
    """
    name = dataset.title or dataset.id
    spatial = dataset.dimensions.spatial if dataset.dimensions else None
    if spatial is None:
        return (
            f"Dataset '{name}' has no CRS metadata. "
            "Correlation requires a known coordinate reference system."
        )
    columns = _column_names(dataset)
    if spatial.geometry_column or "geometry" in columns:
        return None
    if spatial.latitude_column and spatial.longitude_column:
        carries = (
            f"carries coordinates in the columns "
            f"'{spatial.latitude_column}'/'{spatial.longitude_column}'"
        )
    elif columns:
        carries = "carries no geometry column"
    else:
        return None
    # Not a query: the SELECT is advisory text telling the agent how to build
    # the geometry it is missing. Both gates raise this string; nothing runs it.
    return (
        f"Dataset '{name}' {carries}, so it cannot be correlated: correlation "
        "bins a geometry per record. Build one first, e.g. RunSQLQuery with "
        "SELECT ST_Point(longitude, latitude) AS geometry, * FROM <table>, then "  # nosec B608
        "correlate that result."
    )


def _safe_fill_na(df: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Fill NA values in GeoDataFrame with appropriate defaults by column type.

    This handles the various column types that may appear in correlation results,
    including geometry columns, numeric columns, and object columns containing lists.
    """
    for col in df.columns:
        # Skip geometry columns - they need special handling
        if hasattr(df[col], "dtype") and isinstance(
            df[col].dtype, gpd.array.GeometryDtype
        ):
            df[col] = df[col].fillna(None)
        elif pd.api.types.is_numeric_dtype(df[col]):
            if df[col].dtype == np.int64:
                df[col] = df[col].fillna(0).astype(int)
            elif df[col].dtype == np.float64:
                df[col] = df[col].fillna(0.0).astype(float)
            else:
                df[col] = df[col].fillna(0)
        # Handle object columns that might contain lists with NumPy types
        elif df[col].dtype == "object":
            first_item = (
                df[col].dropna().iloc[0] if not df[col].dropna().empty else None
            )
            if isinstance(first_item, list):

                def convert_list_contents(lst):
                    if not isinstance(lst, list):
                        return lst
                    return [
                        int(item)
                        if isinstance(item, np.integer)
                        else float(item)
                        if isinstance(item, np.floating)
                        else item
                        for item in lst
                    ]

                df[col] = df[col].apply(
                    lambda x: convert_list_contents(x) if isinstance(x, list) else []
                )
            df[col] = df[col].fillna("")
        else:
            df[col] = df[col].fillna("")

    df = df.infer_objects(copy=False)
    return df


class CorrelationService:
    """Computes space-time correlation using H3 spatial binning and DuckDB.

    This service finds spatial-temporal overlaps across N datasets by:
    1. Converting geometries to H3 hexagonal cells at an appropriate resolution
    2. Finding pairs of records from different datasets in the same H3 cell
       within a temporal threshold
    3. Aggregating results to identify cells with data from multiple sources

    The service reads parquet files directly from S3 using DuckDB's read_parquet()
    function, following the Spark-like worker model where workers access shared
    storage directly without going through a query service.
    """

    def __init__(
        self,
        duckdb_pool: AsyncDuckDBPool,
        transitive_time_window: bool = True,
    ):
        """Initialize the correlation service.

        Args:
            duckdb_pool: DuckDB connection pool for query execution
            transitive_time_window: If True, allows time windows to expand through
                transitive correlation. If False, uses strict time windows.
        """
        self.pool = duckdb_pool
        self.transitive_time_window = transitive_time_window

    def calculate_h3_resolution(self, within_meters: int | float) -> int:
        """Calculate appropriate H3 resolution based on distance threshold.

        Uses official H3 edge lengths from: https://h3geo.org/docs/core-library/restable/

        The algorithm picks the smallest resolution where the edge length is
        smaller than the distance threshold, optimizing for recall.

        Args:
            within_meters: Distance threshold in meters

        Returns:
            H3 resolution (0-15, where 15 is finest)

        Raises:
            TypeError: If within_meters is not a number
            ValueError: If within_meters is negative
        """
        if not isinstance(within_meters, (int, float)):
            raise TypeError("within_meters must be a number")
        if within_meters < 0:
            raise ValueError("within_meters must be >= 0")

        # Convert meters to kilometers for comparison
        within_km = within_meters / 1000.0

        # Pick the smallest resolution with an edge length smaller than within_km
        # Optimized for recall - picks the first hexagon edge length greater than within_km
        possible_resolutions = [
            res
            for res, edge_length in H3_EDGE_LENGTHS.items()
            if edge_length <= within_km
        ]

        # If no possible resolutions, the within_km is very small - use finest resolution
        return (
            min(possible_resolutions)
            if possible_resolutions
            else max(H3_RESOLUTIONS) + 1  # +1 since we only got to second-to-last res
        )

    async def _dataset_column_names(
        self, dataset: WorkspaceObject, workspace_id: str | None
    ) -> set[str]:
        """Fetch the live column names of a dataset's physical table.

        Runs a DuckDB ``DESCRIBE`` over the same read expression the
        correlation query uses, so the answer reflects what the query will
        actually see — including intermediate results that carry no
        dimensional declarations at all.

        Args:
            dataset: The dataset to introspect.
            workspace_id: The caller's workspace, which owns ``dataset``.

        Returns:
            The set of column names present in the physical table.
        """
        describe_sql = f"DESCRIBE SELECT * FROM {build_read_expr(dataset)}"  # nosec B608 -- read expr from build_read_expr
        result = await self.pool.query(describe_sql, workspace_id=workspace_id)
        return set(result["column_name"].tolist())

    def generate_correlation_query(
        self,
        datasets: list[WorkspaceObject],
        dataset_columns: dict[str, set[str]],
    ) -> str:
        """Generate SQL query for N-dataset H3 correlation.

        This generates a DuckDB SQL query that:
        1. Reads each dataset directly from S3 using read_parquet()
        2. Converts geometries to H3 cells based on geometry type
        3. Finds temporal pairs within the same H3 cell
        4. Aggregates to find cells with data from multiple sources

        Args:
            datasets: List of datasets to correlate (minimum 2)
            dataset_columns: Live column names per dataset id (from
                ``_dataset_column_names``) — the source of truth for
                whether a physical ``datetime`` column exists

        Returns:
            SQL query string with $h3_resolution, $min_sources, and
            $within_seconds parameters

        Raises:
            ValueError: If fewer than 2 datasets provided
        """
        if not isinstance(datasets, list) or len(datasets) < 2:
            raise ValueError("At least two datasets are required for correlation")

        dataset_ctes = []
        union_parts: list[str] = []
        additional_count_fields = []
        individual_count_columns = []

        for dataset in datasets:
            table_name = dataset.table_name
            source_name = sql_quote(dataset.title)

            # Normalize the `geometry` column to native GEOMETRY before the
            # ST_GeometryType/ST_Centroid/ST_AsText calls below. A dataset whose
            # geometry is stored as WKT VARCHAR (Iceberg) otherwise fails with
            # "No function matches ST_GeometryType(VARCHAR)". This is the same
            # CAST(... AS GEOMETRY) normalization the generic query path applies,
            # identity no-op on native GEOMETRY (GeoParquet).
            #
            # We cast UNCONDITIONALLY rather than via build_cte_body_expr because
            # this service hardcodes the column name `geometry` in its spatial
            # SQL, so it always needs that column to be GEOMETRY — but
            # build_cte_body_expr only casts when the dataset's *metadata*
            # declares geometry_column, and an intermediate result (e.g. a SQL
            # ST_Centroid output the agent feeds in) can carry a real `geometry`
            # column without that declaration. Casting here closes that gap. The
            # CAST is inside SELECT * REPLACE so all other columns pass through.
            #
            # Also guarantee a `datetime` column: the CTE below does
            # CAST(datetime AS TIMESTAMP), which binder-errors ("column datetime
            # ... cannot be referenced before it is defined") if the dataset has
            # no such column — common, since many spatial datasets carry time
            # under another name (eventTime, time, timestamp). The correlation is
            # spatial-primary and already tolerates NULL datetimes downstream
            # (WHERE datetime IS NOT NULL), so synthesize a NULL `datetime` when
            # absent rather than hard-failing. Present datetimes pass through.
            #
            # Presence is judged by the LIVE schema (`dataset_columns`, from a
            # DuckDB DESCRIBE over the same read expression), never by the
            # tabular dimension: tabular is whole-or-absent, so an identity-less
            # dataset carries no column declarations at all yet may still have a
            # real `datetime` column — synthesizing then would emit a duplicate.
            base_read = build_read_expr(dataset)
            datetime_select = (
                ""
                if "datetime" in dataset_columns[dataset.id]
                else ", CAST(NULL AS TIMESTAMP) AS datetime"
            )
            read_expr = (
                f'(SELECT * REPLACE (CAST("geometry" AS GEOMETRY) AS "geometry")'
                f"{datetime_select} "
                f"FROM {base_read})"  # nosec B608 -- base_read from build_read_expr
            )

            cte_parts: list[str] = []
            for geom_type, geom_filter, h3_func in [
                (
                    "points",
                    "IN ('POINT', 'MULTIPOINT')",
                    "h3_latlng_to_cell_string(ST_Y(ST_Centroid(geometry)), ST_X(ST_Centroid(geometry)), $h3_resolution)",
                ),
                (
                    "polygons",
                    "IN ('POLYGON', 'MULTIPOLYGON')",
                    "UNNEST(h3_polygon_wkt_to_cells_experimental_string(ST_AsText(geometry), $h3_resolution, 'overlap'))",
                ),
                (
                    "lines",
                    "IN ('LINESTRING', 'MULTILINESTRING')",
                    "h3_latlng_to_cell_string(ST_Y(ST_Centroid(geometry)), ST_X(ST_Centroid(geometry)), $h3_resolution)",
                ),
                (
                    "other",
                    "NOT IN ('POINT', 'MULTIPOINT', 'POLYGON', 'MULTIPOLYGON', 'LINESTRING', 'MULTILINESTRING')",
                    "h3_latlng_to_cell_string(ST_Y(ST_Centroid(geometry)), ST_X(ST_Centroid(geometry)), $h3_resolution)",
                ),
            ]:
                cte_name = f"{table_name}_{geom_type}"
                # Generate row number as ID - the id column is only used internally
                # for deduplication, not exposed in output
                cte_sql = f"""{cte_name} AS (
    SELECT
        CAST(ROW_NUMBER() OVER () AS VARCHAR) as id,
        CAST(datetime as TIMESTAMP) as datetime,
        geometry,
        '{source_name}' as source_name,
        {h3_func} as h3_cell
    FROM {read_expr}
    WHERE ST_GeometryType(geometry) {geom_filter}
    )"""  # nosec B608 -- table_name sanitized by _title_to_table_name, source_name SQL-escaped, read_expr from build_read_expr
                cte_parts.append(cte_sql)

            dataset_ctes.extend(cte_parts)

            union_sql = f"""  SELECT * FROM {table_name}_points
    UNION ALL
    SELECT * FROM {table_name}_polygons
    UNION ALL
    SELECT * FROM {table_name}_lines
    UNION ALL
    SELECT * FROM {table_name}_other"""  # nosec B608 -- table_name sanitized by _title_to_table_name ([a-z0-9_] only)
            union_parts.append(union_sql)

            additional_count_fields.append(  # nosec B608
                f"SUM(CASE WHEN source_name = '{source_name}' THEN 1 ELSE 0 END) as {table_name}_count"
            )
            individual_count_columns.append(f"{table_name}_count")

        if self.transitive_time_window:
            filter_time_window_query = f"""valid_records AS (
    SELECT DISTINCT h3_cell, source_a as source_name, datetime_a as datetime FROM h3_pairs
    UNION
    SELECT DISTINCT h3_cell, source_b as source_name, datetime_b as datetime FROM h3_pairs
    ),
    -- Group by H3 cell and apply minimum source filter
    h3_correlations AS (
    SELECT
        h3_cell,
        COUNT(DISTINCT source_name) as unique_sources,
        COUNT(*) as total_count,
        {", ".join(additional_count_fields)},
        MIN(datetime) as first_seen,
        MAX(datetime) as last_seen
    FROM valid_records
    WHERE datetime IS NOT NULL
    GROUP BY h3_cell
    HAVING COUNT(DISTINCT source_name) >= $min_sources
    )

    SELECT
    h3_cell || '_' || strftime(first_seen, '%Y-%m-%d-%H-%M-%S') as id,
    h3_cell,
    h3_cell_to_boundary_wkt(h3_cell) as geometry_wkt,
    total_count,
    unique_sources,
    first_seen,
    last_seen,
    {", ".join(individual_count_columns)}
    FROM h3_correlations
    ORDER BY unique_sources DESC, h3_cell;
    """  # nosec B608 -- all interpolated values are sanitized (table_name: [a-z0-9_], source_name: SQL-escaped, read_expr: build_read_expr)
        else:
            filter_time_window_query = f"""windowed_records AS (
    SELECT
        h3_cell,
        LEAST(datetime_a, datetime_b) as window_start,
        source_a as source_name,
        datetime_a as datetime
    FROM h3_pairs

    UNION ALL

    SELECT
        h3_cell,
        LEAST(datetime_a, datetime_b) as window_start,
        source_b as source_name,
        datetime_b as datetime
    FROM h3_pairs
    ),
    h3_correlations AS (
    SELECT
        h3_cell,
        window_start,
        COUNT(DISTINCT source_name) as unique_sources,
        COUNT(*) as total_count,
        MIN(datetime) as first_seen,
        MAX(datetime) as last_seen,
        {", ".join(additional_count_fields)},
        h3_cell || '_' || strftime(window_start, '%Y-%m-%d-%H-%M-%S') as id
    FROM windowed_records
    GROUP BY h3_cell, window_start
    HAVING COUNT(DISTINCT source_name) >= $min_sources
    )
    SELECT
    id,
    h3_cell,
    h3_cell_to_boundary_wkt(h3_cell) as geometry_wkt,
    total_count,
    unique_sources,
    first_seen,
    last_seen,
    {", ".join(individual_count_columns)}
    FROM h3_correlations
    ORDER BY unique_sources DESC, h3_cell;
    """  # nosec B608

        query = f"""
    WITH
    {",".join(dataset_ctes)},
    -- Union all datasets with source identification
    all_datasets_h3 AS (
    {" UNION ALL ".join(union_parts)}
    ),
    h3_pairs AS (
    SELECT
        a.h3_cell,
        a.source_name as source_a,
        b.source_name as source_b,
        a.datetime as datetime_a,
        b.datetime as datetime_b,
        ABS(EXTRACT(EPOCH FROM (a.datetime - b.datetime))) as time_diff_seconds
    FROM all_datasets_h3 a
    JOIN all_datasets_h3 b ON a.h3_cell = b.h3_cell
    WHERE a.source_name < b.source_name  -- Avoid duplicate pairs
        AND a.datetime IS NOT NULL
        AND b.datetime IS NOT NULL
        AND ABS(EXTRACT(EPOCH FROM (a.datetime - b.datetime))) <= $within_seconds
    ),
    {filter_time_window_query}
    """  # nosec B608

        return query

    async def correlate(
        self,
        datasets: list[WorkspaceObject],
        min_sources: int,
        within_meters: int,
        within_seconds: int,
        *,
        workspace_id: str | None,
    ) -> gpd.GeoDataFrame | None:
        """Execute correlation and return results as GeoDataFrame.

        This method:
        1. Validates inputs
        2. Calculates appropriate H3 resolution for the distance threshold
        3. Generates and executes the correlation SQL query
        4. Returns results as a GeoDataFrame with H3 cell geometries

        Args:
            datasets: List of datasets to correlate (minimum 2)
            min_sources: Minimum number of different datasets that must have
                data in an H3 cell for it to be included in results
            within_meters: Spatial correlation threshold in meters
            within_seconds: Temporal correlation threshold in seconds
            workspace_id: The caller's workspace, which owns the datasets.
                With scoped storage credentials on, the queries read S3 with
                its read-only credentials.

        Returns:
            GeoDataFrame with H3 cells containing data from at least min_sources
            datasets, or None if no correlations found

        Raises:
            ValueError: If validation fails (< 2 datasets, CRS mismatch, etc.)
            TypeError: If parameter types are invalid
            ScopedStorageUnavailableError: If scoped credentials are on
                and cannot be issued for ``workspace_id``.
        """
        if datasets is None or (isinstance(datasets, list) and len(datasets) == 0):
            raise ValueError("datasets cannot be None or empty")
        if not isinstance(datasets, list):
            raise TypeError("datasets must be a list")
        if len(datasets) < 2:
            raise ValueError("At least 2 datasets are required for correlation")

        # Validate every dataset carries a geometry in a known reference system
        for dataset in datasets:
            problem = correlation_input_error(dataset)
            if problem:
                raise ValueError(problem)

        crs = datasets[0].dimensions.spatial.crs
        # Validate each dataset has same CRS
        for dataset in datasets:
            ds_crs = dataset.dimensions.spatial.crs
            if ds_crs != crs:
                raise ValueError(
                    f"All datasets must have the same coordinate reference system. "
                    f"Dataset {dataset.title} has CRS {ds_crs}, expected {crs}"
                )

        if not isinstance(min_sources, int):
            raise TypeError("min_sources must be an integer")
        if min_sources < 2:
            raise ValueError("min_sources must be at least 2")
        if min_sources > len(datasets):
            raise ValueError(
                "min_sources cannot be greater than the number of datasets"
            )

        if not isinstance(within_meters, (int, float)):
            raise TypeError("within_meters must be a number")
        if within_meters < 0:
            raise ValueError("within_meters must be >= 0")

        if not isinstance(within_seconds, (int, float)):
            raise TypeError("within_seconds must be a number")
        if within_seconds < 0:
            raise ValueError("within_seconds must be non-negative")

        logger.trace(
            f"Starting H3 correlation with {len(datasets)} datasets, min_sources={min_sources}"
        )

        # Calculate appropriate H3 resolution
        h3_resolution = self.calculate_h3_resolution(within_meters)
        logger.trace(
            f"Using H3 resolution {h3_resolution} for {within_meters}m threshold"
        )

        logger.trace("Generating and executing H3 N-source correlation SQL query")
        dataset_columns = {
            dataset.id: await self._dataset_column_names(dataset, workspace_id)
            for dataset in datasets
        }
        query = self.generate_correlation_query(datasets, dataset_columns)

        result = await self.pool.query(
            sql=query,
            params={
                "h3_resolution": h3_resolution,
                "min_sources": min_sources,
                "within_seconds": within_seconds,
            },
            workspace_id=workspace_id,
        )

        if result.empty:
            logger.trace("No H3 correlations found")
            return None

        # Convert to GeoDataFrame with geometry from WKT
        result = gpd.GeoDataFrame(
            result,
            geometry=gpd.GeoSeries.from_wkt(result["geometry_wkt"], crs=crs),
        )

        logger.trace(
            f"Found {len(result)} H3 cells with data from at least {min_sources} sources"
        )

        return _safe_fill_na(result)


__all__ = ["CorrelationService"]
