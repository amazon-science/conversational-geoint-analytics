"""RunSQLQuery tool."""

from __future__ import annotations

import asyncio
import re
from textwrap import dedent

import geopandas as gpd
import pandas as pd
from mcp.server.fastmcp import Context
from mcp.types import TextContent
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode, ScopedStorageUnavailableError
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp.server import read_client_ctx
from fangorn.heartwood.models import Dimensions, WorkspaceObject
from fangorn.roots.core.inline_data import build_data_block
from fangorn.roots.platform.analytics.app import app, tool_scope
from fangorn.roots.platform.analytics.models import DatasetInfo
from fangorn.roots.platform.analytics.services.sql_normalization import (
    normalize_sql_table_references,
)


def _geometry_column_of(dataset: WorkspaceObject) -> str | None:
    """Extract the geometry column name from a dataset's spatial dimension.

    The query engine uses this to cast the column to a native DuckDB
    GEOMETRY so spatial functions work without manual ST_GeomFromText
    wrapping. Returns None for non-spatial datasets.
    """
    dimensions = getattr(dataset, "dimensions", None)
    spatial = getattr(dimensions, "spatial", None) if dimensions else None
    return getattr(spatial, "geometry_column", None) if spatial else None


def _single_parent_dimensions(
    datasets: list[WorkspaceObject],
) -> "Dimensions | None":
    """The lineage a query result inherits, if it has ONE parent.

    A single-input result derives from its parent's dimensions — the
    storage layer checks each axis against the written schema. A
    multi-dataset join has no single parent identity, so nothing carries.
    """
    if len(datasets) != 1:
        return None
    return datasets[0].dimensions


def _is_wkb_geometry(series: "pd.Series") -> bool:
    """Detect a geometry column returned as WKB bytes from native GEOMETRY.

    DuckDB serializes native GEOMETRY to WKB (bytes/bytearray) when the query
    projects the column without an explicit ST_AsText. An already-decoded
    GeoSeries or a WKT-text column is left alone.
    """
    if isinstance(series.dtype, gpd.array.GeometryDtype):
        return False
    for value in series:
        if value is None or (isinstance(value, float) and pd.isna(value)):
            continue
        return isinstance(value, (bytes, bytearray))
    return False  # all-null: nothing to recover


# WKT geometries start with one of these tokens (optionally after whitespace),
# optionally SRID-prefixed. Used to recover a `geometry` column that DuckDB
# returned as VARCHAR text rather than native WKB.
_WKT_PREFIX_RE = re.compile(
    r"^\s*(SRID=\d+;)?\s*(POINT|LINESTRING|POLYGON|MULTIPOINT|MULTILINESTRING|"
    r"MULTIPOLYGON|GEOMETRYCOLLECTION)\s*[ZM]*\s*[((]",
    re.IGNORECASE,
)


def _is_wkt_geometry(series: "pd.Series") -> bool:
    """Detect a `geometry` column returned as WKT *text* (VARCHAR), not WKB.

    This is the missed case behind multi-step spatial pipelines failing with
    ``ST_GeometryType(VARCHAR)`` / "correlate rejects the geometry": when a SQL
    result's geometry is computed (e.g. ``ST_Centroid(...) AS geometry``) from an
    input whose geometry was itself VARCHAR, DuckDB hands the column back as WKT
    strings, not WKB bytes. ``_is_wkb_geometry`` returns False for it, so without
    this the column persisted as plain VARCHAR and the NEXT spatial op failed.
    Recovering it here (like the WKB path) keeps geometry a real geometry across
    the whole chain.
    """
    if isinstance(series.dtype, gpd.array.GeometryDtype):
        return False
    for value in series:
        if value is None or (isinstance(value, float) and pd.isna(value)):
            continue
        return isinstance(value, str) and bool(_WKT_PREFIX_RE.match(value))
    return False  # all-null: nothing to recover


def _wkb_to_geoseries(series: "pd.Series") -> gpd.GeoSeries:
    """Recover a GeoSeries from a column of WKB bytes (nulls preserved)."""
    coerced = [bytes(v) if isinstance(v, (bytes, bytearray)) else None for v in series]
    return gpd.GeoSeries.from_wkb(pd.Series(coerced, index=series.index, dtype=object))


@app.tool(
    name="RunSQLQuery",
    description=dedent(
        """
        Execute SQL queries against datasets using DuckDB.

        IMPORTANT: You MUST use the exact table_name from the datasets parameter
        in your SQL FROM clause. Do NOT invent table names.

        The datasets parameter provides:
        - id: Dataset identifier
        - table_name: EXACT name to use in SQL FROM clause
        - location: S3 URI (handled automatically)

        DUCKDB SPATIAL FUNCTIONS:
        - ST_Distance_Spheroid, ST_DWithin_Spheroid for distance in meters
        - ST_Point(lon, lat) to create points
        - ST_AsText(geometry) to output geometry as WKT

        The `geometry` column is a native GEOMETRY — use it directly in
        spatial functions (e.g. ST_Distance_Spheroid(geometry, ...)); no
        ST_GeomFromText wrapping is needed.

        CRITICAL FOR SPATIAL RESULTS:
        - Output geometry in EPSG:4326. You may select `geometry` directly
          (it is preserved automatically) or `ST_AsText(geometry) as
          geometry_wkt` if you want an explicit WKT column.

        Example with datasets=[{table_name: "FireData", ...}]:
        ```sql
        SELECT *, ST_AsText(geometry) as geometry_wkt
        FROM FireData
        WHERE ST_DWithin_Spheroid(geometry, ST_Point(-77.036, 38.895), 1000)
        ```

        The result rows come back with the response, so there is no second
        call to read your own result. The full result is ALSO saved as a new
        dataset — reference it by its id in later tools, or query it again to
        reduce it further.
        """
    ),
)
async def run_sql_query(
    ctx: Context,
    datasets: list[WorkspaceObject] = Field(
        description="Datasets to query. Each has id, table_name, and location (S3 URI)."
    ),
    sql_query: str = Field(
        description="SQL query to execute (DuckDB syntax). Use table_name in FROM clause.",
        max_length=65536,
    ),
    result_name: str | None = Field(
        default=None,
        description=(
            "Human-readable name for the result dataset "
            "(e.g., 'California Fires 2024'). "
            "Provide a descriptive name that describes what the data represents."
        ),
    ),
) -> list[TextContent]:
    """Execute a SQL query against datasets in S3."""
    async with tool_scope(ctx) as tc:
        client_meta = read_client_ctx(ctx)
        tool_call = client_meta.get("tool_call", {})
        tool_call_id = tool_call.get("tool_call_id")
        if not tool_call_id:
            tc.raise_error(
                "Missing tool_call_id in request metadata. "
                "Callers must provide _meta.client.tool_call.tool_call_id.",
                ErrorCode.INVOCATION_ERROR,
            )

        logger.info(f"Executing SQL query against {len(datasets)} datasets")

        # Convert to DatasetInfo for query service.
        # table_format=None lets build_read_expr() auto-detect from location
        # (Iceberg for s3://…/iceberg/… paths, Parquet for *.parquet paths).
        dataset_infos = [
            DatasetInfo(
                id=ds.id,
                table_name=ds.table_name,
                location=ds.location,
                table_format=getattr(ds, "table_format", None)
                or getattr(ds, "storage_format", None),
                geometry_column=_geometry_column_of(ds),
            )
            for ds in datasets
        ]

        # Build list of available table names for error messages
        available_tables = [ds.table_name for ds in datasets]
        available_tables.extend(f"dataset_{i + 1}" for i in range(len(datasets)))
        available_tables.extend(["data", "source", "input", "result"])

        # Normalize table references: fix case mismatches between SQL and
        # actual table names (common when plans use guessed names)
        sql_query = normalize_sql_table_references(sql_query, dataset_infos)

        try:
            result = await tc.query_service.query(
                dataset_infos, sql_query, workspace_id=tc.workspace_id
            )
        except ScopedStorageUnavailableError:
            raise
        except Exception as e:
            logger.exception(f"Query failed: {e}")
            error_str = str(e).lower()
            # Strip S3 paths from error messages to avoid leaking internal locations
            sanitized_error = re.sub(r"s3://[^\s'\"]+", "s3://...", str(e))
            if "catalog error" in error_str or "binder error" in error_str:
                error_code = ErrorCode.SCHEMA_MISMATCH
                table_list = ", ".join(available_tables)
                # Point the agent at DuckDB's "Candidate bindings" and the SAME
                # datasets: swapping to a table whose column name happens to match
                # its guess returns wrong data.
                tc.raise_error(
                    f"SQL query failed: {sanitized_error}\n"
                    f"Available tables: {table_list}\n"
                    f"Recovery: re-run the query against the SAME "
                    f"dataset(s) using the column names from "
                    f"'Candidate bindings' above. Do NOT switch to a "
                    f"different dataset to work around a column-name "
                    f"error — that produces results from the wrong "
                    f"data. If column names are unfamiliar, call "
                    f"SummarizeDataset first to inspect the schema.",
                    error_code,
                )
            elif "timeout" in error_str:
                error_code = ErrorCode.TIMEOUT
            elif "connection" in error_str:
                error_code = ErrorCode.CONNECTION_ERROR
            else:
                error_code = ErrorCode.QUERY_ERROR
            tc.raise_error(
                f"SQL query failed: {sanitized_error}",
                error_code,
            )

        # Handle geometry results. Geometry columns are cast to native DuckDB
        # GEOMETRY in the query CTE, so a `geometry` column comes back
        # as WKB bytes; a computed geometry (e.g. ST_Centroid(...) AS geometry) on
        # an already-VARCHAR intermediate comes back as WKT text; an explicit
        # `geometry_wkt` is WKT text. In every case recover it to a real
        # GeoSeries AND stamp EPSG:4326 on it — the query CTE emits geometry in
        # 4326, and downstream spatial tools (e.g. SpaceTimeCorroboration) reject
        # a dataset whose dimensions.spatial.crs is missing. Setting the CRS on
        # the GeoSeries here is what makes the persisted dataset carry it.
        result_crs = "EPSG:4326"
        recovered: gpd.GeoSeries | None = None
        if "geometry_wkt" in result.columns:
            recovered = gpd.GeoSeries.from_wkt(result["geometry_wkt"])
        elif "geometry" in result.columns and _is_wkb_geometry(result["geometry"]):
            recovered = _wkb_to_geoseries(result["geometry"])
        elif "geometry" in result.columns and _is_wkt_geometry(result["geometry"]):
            recovered = gpd.GeoSeries.from_wkt(result["geometry"])
        if recovered is not None:
            result = gpd.GeoDataFrame(result)
            # Stamp the known CRS so the persisted dataset records it (recovered
            # GeoSeries default to crs=None → "no CRS metadata" downstream).
            result["geometry"] = recovered.set_crs(result_crs, allow_override=True)
            result.set_geometry(col="geometry", inplace=True)

        row_count = len(result)
        title = result_name or "SQL Query Result"

        base_dimensions = _single_parent_dimensions(datasets)

        if row_count == 0:
            return await tc.storage.persist_and_respond(
                ctx=ctx,
                gdf=gpd.GeoDataFrame(result)
                if not isinstance(result, gpd.GeoDataFrame)
                else result,
                workspace_id=tc.workspace_id,
                tool_call_id=tool_call_id,
                title=title,
                description=f"Query: {sql_query[:100]}... - no results",
                summary="SQL query returned no results.",
                crs=result_crs,
                base_dimensions=base_dimensions,
            )

        try:
            if not isinstance(result, gpd.GeoDataFrame):
                result = gpd.GeoDataFrame(result)

            # Build compact preview for assistant context
            col_count = len(result.columns)
            preview_rows = min(5, row_count)
            preview = result.head(preview_rows).to_string()
            summary = (
                f"Query returned {row_count} rows, {col_count} columns. "
                f"Preview (first {preview_rows}):\n{preview}"
            )

            # Serialize off the shared event loop; to_thread (not run_in_executor)
            # keeps build_data_block's trace context on its size logs.
            data_block = await asyncio.to_thread(
                build_data_block,
                result,
                max_bytes=app.config.max_inline_result_bytes,
            )

            response = await tc.storage.persist_and_respond(
                ctx=ctx,
                gdf=result,
                workspace_id=tc.workspace_id,
                tool_call_id=tool_call_id,
                title=title,
                description=f"Query: {sql_query[:100]}...",
                summary=summary,
                crs=result_crs,
                base_dimensions=base_dimensions,
            )
            if data_block is not None:
                response.append(data_block)
            return response

        except Exception as e:
            logger.exception(f"Failed to persist results: {e}")
            tc.raise_error(
                f"Failed to persist results - {e}",
                ErrorCode.INVOCATION_ERROR,
            )
