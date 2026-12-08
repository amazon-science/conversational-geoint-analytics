"""Iceberg-backed storage backend for Roots MCP servers.

Extends BaseStorage with PyIceberg-backed table writes.
Supports two write modes:
    1. Single-shot: persist_and_respond() for non-paginated results
    2. Incremental: begin_incremental() / append_page() / finalize()
       for paginated APIs (ESRI, OGC WFS) without memory accumulation
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from functools import partial

import geopandas as gpd
import pandas as pd
import pyarrow as pa
from mcp.server.fastmcp import Context
from mcp.types import TextContent
from pyiceberg.catalog import Catalog
from pyiceberg.catalog.sql import SqlCatalog
from pyiceberg.exceptions import (
    NamespaceAlreadyExistsError,
    NoSuchTableError,
    TableAlreadyExistsError,
)
from pyiceberg.table import Table as IcebergTable
from shapely import to_wkt

from fangorn.heartwood.aws import get_workspace_credentials
from fangorn.heartwood.enums import DatasetStatus, DataStructure, TableFormat
from fangorn.heartwood.iceberg import (
    FangornTableProperties,
    IcebergCatalogConfig,
    IcebergTableNaming,
    attach_iam_auth,
    scoped_catalog,
)
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo
from fangorn.roots.core.arrow import reconcile_schema, sanitize_null_columns
from fangorn.roots.core.geometry import safe_geoseries_from_wkt
from fangorn.roots.core.storage.base import (
    BaseStorage,
    build_dimensions,
    finalize_dimensions,
)
from fangorn.roots.core.storage.continuation import ContinuationState
from fangorn.roots.core.storage.parquet import DatasetStorage
from fangorn.roots.core.truncation import cap_notice, is_capped

# Snapshot-summary property naming the call that made an append, so a failed
# continuation rolls back only its own snapshots, never another replica's.
_WRITER_PROPERTY = "fangorn.writer"

# TODO(geospatial-native): Replace WKT bridge with native Iceberg geometry types.
#
# Iceberg V3 spec has native geometry(C) / geography(C, A) types with
# schema-level CRS (merged Feb 2025, apache/iceberg#10260). PyIceberg
# merged type definitions (apache/iceberg-python#2859, Feb 2026) but
# hasn't shipped them in a release yet (not in 0.11.1).
#
# Current bridge:
#   Write: geometry → WKT string column, CRS in fangorn.dimensions
#   Read:  WKT string → GeoSeries.from_wkt(), CRS from fangorn.dimensions
#
# When PyIceberg ships native geometry support:
#   1. _gdf_to_arrow(): use WKB encoding + geometry schema type instead of WKT
#   2. _get_or_create_table(): set CRS on the geometry column schema
#   3. _read_iceberg_sync(): read geometry natively with CRS from schema


def _gdf_to_arrow(gdf: gpd.GeoDataFrame) -> pa.Table:
    """Convert GeoDataFrame to Arrow table with geometry as WKT strings.

    PyIceberg doesn't support geometry types natively, so we serialize
    geometry columns to WKT before writing. Downstream reads use
    DuckDB's iceberg_scan() which can parse WKT via ST_GeomFromText().

    Handles edge cases from real query results:
    - Null-typed columns (all-null columns like sparse AIS fields) are cast
      to ``pa.string()`` since Iceberg requires concrete types for every column.
    - Geometry columns that already contain non-Shapely values (e.g. WKT
      strings from a prior serialization) are left as-is.
    - Nanosecond timestamps are downcast to microseconds since Iceberg only
      supports microsecond resolution (``pd.to_datetime()`` produces ns).
    """
    df = pd.DataFrame(gdf)
    if "geometry" in df.columns:
        if hasattr(gdf, "geometry") and gdf.geometry.dtype.name == "geometry":
            df["geometry"] = gdf["geometry"].apply(
                lambda g: to_wkt(g) if g is not None else None
            )
    # Iceberg only supports microsecond timestamps — downcast ns columns
    for col in df.columns:
        if hasattr(df[col], "dt") and "datetime64[ns" in str(df[col].dtype):
            df[col] = df[col].dt.as_unit("us")
    table = pa.Table.from_pandas(df, preserve_index=False)
    return sanitize_null_columns(table)


class IcebergStorage(BaseStorage):
    """Iceberg-backed storage for Roots MCP servers.

    Each tool call creates a separate Iceberg table, namespaced by workspace.
    Table naming: ``{workspace_ns}.{source}_{dataset_id}``

    CRS is carried inside ``fangorn.dimensions`` (``spatial.crs``), the
    single source of truth for dimensional metadata.  When PyIceberg
    ships native geometry types (Iceberg V3 spec), CRS will migrate to
    schema-level column definitions.
    """

    @property
    def supports_incremental(self) -> bool:
        """Iceberg supports incremental page-at-a-time writes."""
        return True

    def __init__(
        self,
        config: IcebergCatalogConfig,
        source_name: str = "roots",
        parquet_fallback: DatasetStorage | None = None,
    ):
        super().__init__(source_name=source_name)
        self.warehouse = config.warehouse.rstrip("/")
        # Shared catalog properties (incl. the S3 retry strategy that survives
        # transient 503 SlowDown throttles on multipart upload).
        self._catalog = SqlCatalog(config.catalog_name, **config.pyiceberg_properties())
        # Under IAM database auth (review/integ) every pooled connection after
        # the constructor's probe mints its own RDS token; no-op otherwise.
        attach_iam_auth(self._catalog.engine, config)
        self._parquet_fallback = parquet_fallback

    def get_output_location(self, workspace_id: str, dataset_id: str) -> str:
        """Generate S3 URI for companion artifacts via parquet fallback."""
        if self._parquet_fallback:
            return self._parquet_fallback.get_output_location(workspace_id, dataset_id)
        return f"{self.warehouse}/{self._namespace(workspace_id)}/{self.source_name.replace('-', '_')}_{dataset_id.replace('-', '_')}.parquet"

    def workspace_prefix(self, workspace_id: str) -> str | None:
        """The parquet fallback's workspace prefix; ``None`` without one."""
        if self._parquet_fallback:
            return self._parquet_fallback.workspace_prefix(workspace_id)
        return None

    def _namespace(self, workspace_id: str) -> str:
        """Namespace for a workspace — ensures isolation."""
        return IcebergTableNaming.namespace(workspace_id)

    def _table_id(self, workspace_id: str, dataset_id: str) -> str:
        return IcebergTableNaming.table_id(workspace_id, self.source_name, dataset_id)

    @staticmethod
    def _build_table_properties(
        *,
        dimensions: Dimensions | None = None,
        source: str | None = None,
        dataset_type: str | None = None,
    ) -> dict[str, str]:
        """Build the ``fangorn.*`` table properties dict for Iceberg tables.

        Delegates to :class:`FangornTableProperties` for serialization —
        the model is the single source of truth for property keys and
        encoding format.
        """
        return FangornTableProperties(
            dimensions=dimensions,
            source=source,
            dataset_type=dataset_type,
        ).to_iceberg()

    def _ensure_namespace(self, workspace_id: str) -> None:
        ns = self._namespace(workspace_id)
        try:
            self._catalog.create_namespace(ns)
        except NamespaceAlreadyExistsError:
            pass

    def _get_or_create_table(
        self,
        workspace_id: str,
        dataset_id: str,
        arrow_table: pa.Table,
    ) -> IcebergTable:
        """Get existing table or create from Arrow schema."""
        table_id = self._table_id(workspace_id, dataset_id)
        self._ensure_namespace(workspace_id)
        try:
            return self._catalog.load_table(table_id)
        except NoSuchTableError:
            return self._catalog.create_table(
                table_id,
                schema=arrow_table.schema,
            )

    def _table_location(self, workspace_id: str, dataset_id: str) -> str:
        """S3 location for an Iceberg table (for iceberg_scan())."""
        table_id = self._table_id(workspace_id, dataset_id)
        table = self._catalog.load_table(table_id)
        return table.location()

    def _location_to_table_id(self, location: str) -> str:
        """Reverse-map an S3 location to a fully-qualified Iceberg table identifier.

        Parses the warehouse prefix from the location to extract the
        namespace and table name. E.g.::

            s3://bucket/warehouse/ws_abc/roots_geospatial_xyz/
            → ws_abc.roots_geospatial_xyz
        """
        loc = location.rstrip("/")
        warehouse = self.warehouse.rstrip("/")

        if not loc.startswith(warehouse):
            raise ValueError(f"Location {location} is not under warehouse {warehouse}")

        relative = loc[len(warehouse) :].lstrip("/")
        parts = relative.split("/")
        if len(parts) < 2:
            raise ValueError(f"Cannot parse table identifier from location: {location}")

        namespace = parts[0]
        table_name = parts[1]
        return f"{namespace}.{table_name}"

    async def _read_catalog(self, workspace_id: str | None) -> Catalog:
        """The catalog view to load and scan tables through for a read.

        With scoped credentials off this is the shared catalog; with them on,
        a view whose metadata and data reads sign with the workspace's
        read-only credentials. Fetched on the event loop, before any thread
        hop. Never write through the view.
        """
        return scoped_catalog(
            self._catalog, await get_workspace_credentials(workspace_id)
        )

    def _read_iceberg_sync(self, catalog: Catalog, location: str) -> gpd.GeoDataFrame:
        """Synchronous: read an Iceberg table into a GeoDataFrame.

        Memory strategy: ``types_mapper=pd.ArrowDtype`` keeps non-geometry
        columns backed by Arrow buffers (zero-copy — no data duplication).
        Only the geometry column is materialised (WKT → Shapely).

        CRS is read from ``fangorn.dimensions`` (the single source of truth).
        """
        table_id = self._location_to_table_id(location)
        table = catalog.load_table(table_id)

        # CRS from dimensions — single source of truth.
        crs = None
        fangorn_props = FangornTableProperties.from_iceberg(table.properties)
        if fangorn_props.dimensions and fangorn_props.dimensions.spatial:
            crs = fangorn_props.dimensions.spatial.crs

        # Zero-copy for non-geometry columns: Arrow buffers stay in place,
        # Pandas wraps them via ArrowDtype instead of copying to NumPy.
        df = table.scan().to_arrow().to_pandas(types_mapper=pd.ArrowDtype)

        if "geometry" not in df.columns:
            return gpd.GeoDataFrame(df)

        # Only the geometry column gets materialised (WKT → Shapely).
        # Tolerate empty/invalid cells: one blank geometry must not abort the
        # whole read (and every downstream spatial tool over the dataset).
        df["geometry"] = safe_geoseries_from_wkt(df["geometry"])
        return gpd.GeoDataFrame(df, geometry="geometry", crs=crs)

    def _read_iceberg_arrow_sync(self, catalog: Catalog, location: str) -> pa.Table:
        """Synchronous: read an Iceberg table as a raw Arrow table."""
        table_id = self._location_to_table_id(location)
        table = catalog.load_table(table_id)
        return table.scan().to_arrow()

    async def _resolve_location(self, catalog: Catalog, location: str) -> str | None:
        """Resolve a location to an Iceberg warehouse path if possible.

        Returns the location unchanged if it's already under the warehouse,
        attempts reverse-mapping for parquet-style paths, or returns None
        if the location cannot be resolved to an Iceberg table.
        """
        if self._is_iceberg_location(location):
            return location

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None, self._try_resolve_iceberg, catalog, location
        )

    async def read_arrow(self, location: str, *, workspace_id: str | None) -> pa.Table:
        """Read a dataset as a raw Arrow table.

        Routes to PyIceberg scan for Iceberg tables and falls back to
        Parquet for other locations. Attempts Iceberg resolution for
        parquet-style paths before falling back.

        Args:
            location: S3 URI of the dataset.
            workspace_id: The caller's workspace, which owns ``location``.
        """
        catalog = await self._read_catalog(workspace_id)
        iceberg_loc = await self._resolve_location(catalog, location)
        if iceberg_loc:
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(
                None,
                partial(self._read_iceberg_arrow_sync, catalog, iceberg_loc),
            )

        if self._parquet_fallback:
            return await self._parquet_fallback.read_arrow(
                location, workspace_id=workspace_id
            )

        raise ValueError(
            f"Location {location} is not an Iceberg table and no "
            "Parquet fallback reader is configured."
        )

    def _is_iceberg_location(self, location: str) -> bool:
        """Check if a location is under the Iceberg warehouse."""
        return location.rstrip("/").startswith(self.warehouse)

    async def read_dataset(
        self, location: str, *, workspace_id: str | None
    ) -> gpd.GeoDataFrame:
        """Read a dataset as a GeoDataFrame.

        Routes to PyIceberg scan for Iceberg tables (locations under the
        warehouse) and falls back to Parquet/S3 for all other locations.

        Also handles the case where a parquet-style path (from
        ``get_output_location``) is passed for a dataset that was actually
        written as an Iceberg table — reverse-maps the path to a table ID.

        Args:
            location: S3 URI of the dataset.
            workspace_id: The caller's workspace, which owns ``location``.
        """
        catalog = await self._read_catalog(workspace_id)
        iceberg_loc = await self._resolve_location(catalog, location)
        if iceberg_loc:
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(
                None,
                partial(self._read_iceberg_sync, catalog, iceberg_loc),
            )

        if self._parquet_fallback:
            return await self._parquet_fallback.read_parquet(
                location, workspace_id=workspace_id
            )

        raise ValueError(
            f"Location {location} is not an Iceberg table and no "
            "Parquet fallback reader is configured."
        )

    async def persist_blob(
        self,
        ctx: Context,
        chunks: AsyncIterator[bytes],
        workspace_object: WorkspaceObject,
        summary: str,
        *,
        mime_type: str,
        max_bytes: int,
        content_length: int | None = None,
    ) -> list[TextContent]:
        """Persist a binary BLOB via the Parquet fallback.

        A blob is opaque bytes on S3, never an Iceberg table, so this always
        delegates to the Parquet backend's ``persist_blob``.
        """
        if not self._parquet_fallback:
            raise ValueError(
                "Cannot persist a blob: no Parquet fallback storage is configured."
            )
        return await self._parquet_fallback.persist_blob(
            ctx,
            chunks,
            workspace_object,
            summary,
            mime_type=mime_type,
            max_bytes=max_bytes,
            content_length=content_length,
        )

    def _try_resolve_iceberg(self, catalog: Catalog, location: str) -> str | None:
        """Try to resolve a parquet-style path to an Iceberg table location.

        Extracts workspace_id and dataset_id from paths like:
        ``s3://bucket/prefix/ws-xxx/source/dataset_id.parquet``
        and checks if a corresponding Iceberg table exists.
        """
        if not location.endswith(".parquet"):
            return None
        try:
            # Parse: s3://bucket/prefix/workspace_id/source/dataset_id.parquet
            path = location[5:]  # strip s3://
            parts = path.split("/")
            if len(parts) < 4:
                return None
            dataset_id = parts[-1].replace(".parquet", "")
            workspace_id = parts[-3]
            table_id = self._table_id(workspace_id, dataset_id)
            table = catalog.load_table(table_id)
            logger.debug(
                f"Resolved parquet path to Iceberg table: {table_id}",
                location=location,
            )
            return table.location()
        except Exception:
            logger.debug(
                "Iceberg resolution failed, falling through to parquet",
                location=location,
                exc_info=True,
            )
            return None

    async def persist_and_respond(
        self,
        ctx: Context,
        gdf: gpd.GeoDataFrame,
        workspace_id: str,
        tool_call_id: str,
        title: str,
        description: str,
        summary: str,  # nosec B110
        crs: str = "EPSG:4326",
        source: str | None = None,
        query_extent: str | None = None,
        query_time_window: list[str] | None = None,  # nosec B110
        query_timestamp: str | None = None,
        identity_column: str | None = None,
        base_dimensions: Dimensions | None = None,
        transformation: str | None = None,
        row_cap: int | None = None,
    ) -> list[TextContent]:
        """Write GeoDataFrame to Iceberg and return standard MCP response."""
        if len(gdf) == 0 and len(gdf.columns) > 0 and self._parquet_fallback:
            # An empty result with a schema needs no catalog table: one
            # zero-row Parquet file (via the fallback) is enough to read it.
            return await self._parquet_fallback.persist_and_respond(
                ctx,
                gdf,
                workspace_id,
                tool_call_id,
                title,
                description,
                summary,
                crs=crs,
                source=source or self.source_name,
                query_extent=query_extent,
                query_time_window=query_time_window,
                query_timestamp=query_timestamp,
                identity_column=identity_column,
                base_dimensions=base_dimensions,
                transformation=transformation,
                row_cap=row_cap,
            )
        effective_source = source or self.source_name
        summary += cap_notice(
            len(gdf), row_cap, workspace_id=workspace_id, dataset_id=tool_call_id
        )
        capped_cap = row_cap if is_capped(len(gdf), row_cap) else None
        timestamp = query_timestamp or datetime.now(UTC).isoformat()

        if len(gdf) == 0:
            columns, geometry_column = WorkspaceObject.schema_from_dataframe(gdf)
            obj = DatasetStorage._build_object(
                id=tool_call_id,
                workspace_id=workspace_id,
                title=title,
                description=description,
                location="",
                size=0,
                status=DatasetStatus.EMPTY,
                columns=columns,
                geometry_column=geometry_column,
                crs=crs,
                extent=None,
                source=effective_source,
                query_extent=query_extent,
                query_time_window=query_time_window,
                query_timestamp=timestamp,
                table_format=TableFormat.ICEBERG,
                identity_column=identity_column,
                base_dimensions=base_dimensions,
                transformation=transformation,
            )
            return obj.to_mcp_response(summary)

        try:
            await ctx.report_progress(0.0, None, None)
        except Exception:  # nosec B110
            pass

        arrow_table = _gdf_to_arrow(gdf)
        has_geometry = (
            gdf._geometry_column_name is not None
            and gdf._geometry_column_name in gdf.columns
        )
        extent = None
        if has_geometry and not gdf.empty:
            bounds = gdf.total_bounds
            if not any(pd.isna(b) for b in bounds):
                extent = list(bounds)
        columns, geometry_column = WorkspaceObject.schema_from_dataframe(gdf)

        # The same Dimensions feed both the Iceberg table property and the
        # returned object, so a declared identity survives catalog hydration.
        dimensions = build_dimensions(
            crs=crs,
            extent=extent,
            geometry_column=geometry_column,
            query_extent=query_extent,
            query_time_window=query_time_window,
            columns=columns,
            identity_column=identity_column,
            base=base_dimensions,
        )

        table_props = self._build_table_properties(
            dimensions=dimensions,
            source=effective_source,
            dataset_type=DataStructure.STRUCTURED.value,
        )
        loop = asyncio.get_running_loop()
        location = await loop.run_in_executor(
            None,
            partial(
                self._write_single,
                workspace_id,
                tool_call_id,
                arrow_table,
                table_props,
            ),
        )

        try:
            await ctx.report_progress(1.0, None, None)
        except Exception:  # nosec B110
            pass

        obj = DatasetStorage._build_object(
            id=tool_call_id,
            workspace_id=workspace_id,
            title=title,
            description=description,
            location=location,
            row_cap=capped_cap,
            size=len(gdf),
            status=DatasetStatus.COMPLETE,
            columns=columns,
            geometry_column=geometry_column,
            crs=crs,
            extent=extent,
            source=effective_source,
            query_extent=query_extent,
            query_time_window=query_time_window,
            query_timestamp=timestamp,
            table_format=TableFormat.ICEBERG,
            identity_column=identity_column,
            base_dimensions=base_dimensions,
            transformation=transformation,
        )
        return obj.to_mcp_response(summary)

    async def persist(
        self,
        ctx: Context,
        table: pa.Table,
        workspace_object: WorkspaceObject,
        summary: str,
    ) -> list[TextContent]:
        """Write an Arrow table to Iceberg and return a standard MCP response.

        The caller builds the WorkspaceObject with all metadata. Storage
        writes the Arrow table directly, fills location and size, and
        returns the response.
        """
        if table.num_rows == 0:
            if table.num_columns > 0 and self._parquet_fallback:
                # Same as persist_and_respond: store the schema as Parquet.
                return await self._parquet_fallback.persist(
                    ctx, table, workspace_object, summary
                )
            workspace_object.status = DatasetStatus.EMPTY
            workspace_object.location = ""
            return workspace_object.to_mcp_response(summary)

        # Stamp the written schema BEFORE building table properties so the
        # fangorn.dimensions property carries the full tabular dimension —
        # this is what makes a declared identity survive catalog hydration.
        finalize_dimensions(workspace_object, table.schema)

        table_props = self._build_table_properties(
            dimensions=workspace_object.dimensions,
            source=workspace_object.provenance.source
            if workspace_object.provenance
            else "",
            dataset_type=DataStructure.STRUCTURED.value,
        )

        loop = asyncio.get_running_loop()
        location = await loop.run_in_executor(
            None,
            partial(
                self._write_single,
                workspace_object.workspace_id,
                workspace_object.id,
                table,
                table_props,
            ),
        )

        workspace_object.location = location
        workspace_object.size = table.num_rows
        workspace_object.status = DatasetStatus.COMPLETE
        workspace_object.structure = DataStructure.STRUCTURED
        workspace_object.mime_type = "application/vnd.apache.parquet"
        workspace_object.table_format = TableFormat.ICEBERG

        return workspace_object.to_mcp_response(summary)

    def _replace_table(
        self,
        table_id: str,
        workspace_id: str,
        schema: pa.Schema,
        properties: dict[str, str] | None = None,
    ) -> IcebergTable:
        """Drop-then-create a table, tolerating a concurrent creator.

        The drop-then-create idiom races when two executions share a
        workspace and map to the same ``table_id``: a concurrent writer can
        create the table in the window between our drop and create, so the
        create raises ``TableAlreadyExistsError``. Rather than surfacing that
        to the agent (integ symptom: "Table ... already exists"), we load the
        table the winner just created and append to it.
        """
        try:
            self._catalog.drop_table(table_id)
        except NoSuchTableError:
            pass
        self._ensure_namespace(workspace_id)
        try:
            return self._catalog.create_table(
                table_id,
                schema=schema,
                properties=properties or {},
            )
        except TableAlreadyExistsError:
            # A concurrent writer won the create; append to their table.
            return self._catalog.load_table(table_id)

    def _write_single(
        self,
        workspace_id: str,
        dataset_id: str,
        arrow_table: pa.Table,
        properties: dict[str, str] | None = None,
    ) -> str:
        """Synchronous: create fresh table and write data.

        Each persist_and_respond() call is a new dataset, so any stale table
        with the same ID is dropped first to avoid schema conflicts.

        Returns:
            S3 location of the Iceberg table (for ``iceberg_scan()``).
        """
        table_id = self._table_id(workspace_id, dataset_id)
        table = self._replace_table(
            table_id, workspace_id, arrow_table.schema, properties
        )
        table.append(arrow_table)
        logger.info(
            "Wrote Iceberg table",
            table=self._table_id(workspace_id, dataset_id),
            rows=arrow_table.num_rows,
        )
        return table.location()

    async def begin_incremental(
        self,
        workspace_id: str,
        dataset_id: str,
        schema_sample: pa.Table,
        crs: str = "EPSG:4326",
    ) -> None:
        """Create Iceberg table from schema of the first page."""
        arrow_table = schema_sample
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(
            None,
            partial(
                self._begin_incremental_sync,
                workspace_id,
                dataset_id,
                arrow_table,
                crs,
            ),
        )

    def _begin_incremental_sync(
        self,
        workspace_id: str,
        dataset_id: str,
        arrow_table: pa.Table,
        crs: str = "EPSG:4326",
    ) -> None:
        """Synchronous: create fresh table and write first batch.

        Uses drop-then-create to avoid schema conflicts with stale
        tables from retried tool calls (same pattern as _write_single).

        Writes a minimal Dimensions with CRS so the read path can
        reconstruct geometry before finalization.  Full dimensions
        (extent, columns, temporal) are set in :meth:`finalize_incremental`.
        """
        table_id = self._table_id(workspace_id, dataset_id)
        initial_dims = Dimensions(spatial=SpatialInfo(crs=crs))
        table = self._replace_table(
            table_id,
            workspace_id,
            arrow_table.schema,
            self._build_table_properties(dimensions=initial_dims),
        )
        table.append(arrow_table)
        logger.info(
            "Started incremental Iceberg table",
            table=table_id,
            rows=arrow_table.num_rows,
        )

    async def append_page(
        self,
        workspace_id: str,
        dataset_id: str,
        page: pa.Table,
        writer: str | None = None,
    ) -> int:
        """Append one page of results to an existing Iceberg table.

        A ``writer`` is recorded on the snapshot the append creates
        (``_WRITER_PROPERTY``), so a rollback can tell whose it is.

        Returns:
            Number of rows appended.
        """
        arrow_table = page
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(
            None,
            partial(
                self._append_page_sync, workspace_id, dataset_id, arrow_table, writer
            ),
        )
        return arrow_table.num_rows

    def _append_page_sync(
        self,
        workspace_id: str,
        dataset_id: str,
        arrow_table: pa.Table,
        writer: str | None = None,
    ) -> None:
        """Synchronous: append to existing table.

        Reconciles the page schema against the table schema before
        appending so that columns whose type resolved differently
        (e.g. page 1 was all-null → string, page N has int64) get
        cast to match the table.
        """
        table_id = self._table_id(workspace_id, dataset_id)
        table = self._catalog.load_table(table_id)
        arrow_table = reconcile_schema(arrow_table, table.schema().as_arrow())
        table.append(
            arrow_table,
            snapshot_properties={_WRITER_PROPERTY: writer} if writer else {},
        )
        logger.debug(
            "Appended page to Iceberg table",
            table=table_id,
            rows=arrow_table.num_rows,
        )

    async def rollback_incremental(
        self,
        workspace_id: str,
        dataset_id: str,
    ) -> None:
        """Drop a partially-written Iceberg table on error."""
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(
            None,
            partial(self._rollback_incremental_sync, workspace_id, dataset_id),
        )

    def _rollback_incremental_sync(
        self,
        workspace_id: str,
        dataset_id: str,
    ) -> None:
        """Synchronous: drop partial table."""
        table_id = self._table_id(workspace_id, dataset_id)
        try:
            self._catalog.drop_table(table_id)
            logger.info("Rolled back partial Iceberg table", table=table_id)
        except NoSuchTableError:
            pass

    @property
    def supports_continuation(self) -> bool:
        """Iceberg appends to an existing table and rolls back by snapshot."""
        return True

    async def open_continuation(
        self, workspace_id: str, dataset_id: str
    ) -> ContinuationState | None:
        """Read an existing table's totals and shape from its current snapshot."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None,
            partial(self._open_continuation_sync, workspace_id, dataset_id),
        )

    def _open_continuation_sync(
        self, workspace_id: str, dataset_id: str
    ) -> ContinuationState | None:
        """Synchronous: totals from the snapshot summary, shape from properties.

        The snapshot summary's ``total-records`` and ``total-files-size`` are
        Iceberg's own account of the table, so a dataset's limits are measured
        against what is stored, not against anything a caller passed in.
        """
        table_id = self._table_id(workspace_id, dataset_id)
        try:
            table = self._catalog.load_table(table_id)
        except NoSuchTableError:
            return None
        snapshot = table.current_snapshot()
        summary = snapshot.summary if snapshot is not None else None
        rows = int((summary and summary["total-records"]) or 0)
        size = int((summary and summary["total-files-size"]) or 0)
        props = FangornTableProperties.from_iceberg(table.properties)
        spatial = props.dimensions.spatial if props.dimensions else None
        schema = table.schema().as_arrow()
        return ContinuationState(
            rows=rows,
            bytes=size,
            snapshot_id=snapshot.snapshot_id if snapshot is not None else None,
            spatial=spatial,
            columns=[
                {"name": f.name, "type": str(f.type)}
                for f in schema
                if f.name != "geometry"
            ],
            geometry_column="geometry" if "geometry" in schema.names else None,
        )

    async def rollback_continuation(
        self,
        workspace_id: str,
        dataset_id: str,
        snapshot_id: int | None,
        writer: str,
    ) -> bool:
        """Return the table to the snapshot the continuation started from.

        Only if every snapshot since then is this continuation's own append.
        """
        if snapshot_id is None:
            return True
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None,
            partial(
                self._rollback_continuation_sync,
                workspace_id,
                dataset_id,
                snapshot_id,
                writer,
            ),
        )

    def _rollback_continuation_sync(
        self, workspace_id: str, dataset_id: str, snapshot_id: int, writer: str
    ) -> bool:
        """Synchronous: roll back to ``snapshot_id`` if every append since is ours.

        Walks back from the current snapshot to ``snapshot_id``. A snapshot
        written by anyone else, or a history that no longer leads back to
        ``snapshot_id``, leaves the table untouched.
        """
        table_id = self._table_id(workspace_id, dataset_id)
        table = self._catalog.load_table(table_id)
        snapshot = table.current_snapshot()
        while snapshot is not None and snapshot.snapshot_id != snapshot_id:
            summary = snapshot.summary
            owner = (
                summary.additional_properties.get(_WRITER_PROPERTY) if summary else None
            )
            if owner != writer:
                logger.warning(
                    "Left a failed continuation's appends in place: another call "
                    "appended to the dataset since it started",
                    table=table_id,
                    snapshot=snapshot_id,
                    foreign_snapshot=snapshot.snapshot_id,
                )
                return False
            parent = snapshot.parent_snapshot_id
            snapshot = table.snapshot_by_id(parent) if parent is not None else None
        if snapshot is None:
            logger.warning(
                "Left a failed continuation's appends in place: its starting "
                "snapshot is no longer in the table's history",
                table=table_id,
                snapshot=snapshot_id,
            )
            return False
        if table.current_snapshot().snapshot_id == snapshot_id:
            return True
        table.manage_snapshots().rollback_to_snapshot(snapshot_id).commit()
        logger.info(
            "Rolled back failed continuation", table=table_id, snapshot=snapshot_id
        )
        return True

    def _finalize_table_sync(
        self,
        workspace_id: str,
        dataset_id: str,
        properties: dict[str, str],
    ) -> str:
        """Synchronous: set full table properties and return location.

        Called by :meth:`finalize_incremental` after all pages are
        appended and the final dimensions (extent, etc.) are known.

        Finalization is authoritative: a ``fangorn.*`` key it does not assert is
        removed rather than left behind. Iceberg properties are append-only, so a
        surviving key would keep the value the first page wrote, and the reader
        would report a dimension the tool response denies.
        """
        table_id = self._table_id(workspace_id, dataset_id)
        table = self._catalog.load_table(table_id)
        stale = [
            key
            for key in FangornTableProperties.property_keys() - set(properties)
            if key in table.properties
        ]
        with table.transaction() as txn:
            txn.set_properties(**properties)
            if stale:
                txn.remove_properties(*stale)
        logger.info(
            "Finalized Iceberg table properties",
            table=table_id,
            properties=list(properties.keys()),
            removed=stale,
        )
        return table.location()

    async def finalize_incremental(
        self,
        ctx: Context,
        workspace_id: str,
        dataset_id: str,
        title: str,
        description: str,
        summary: str,
        total_rows: int,
        crs: str = "EPSG:4326",
        source: str | None = None,
        extent: list[float] | None = None,
        columns: list[dict[str, str]] | None = None,  # nosec B110
        geometry_column: str | None = None,
        query_extent: str | None = None,
        query_time_window: list[str] | None = None,
        query_timestamp: str | None = None,  # nosec B110
        identity_column: str | None = None,
        base_dimensions: Dimensions | None = None,
        row_cap: int | None = None,
    ) -> list[TextContent]:
        """Build MCP response after all pages have been appended.

        Sets the full ``fangorn.*`` table properties now that extent,
        columns, and dimensions are known.
        """
        effective_source = source or self.source_name
        timestamp = query_timestamp or datetime.now(UTC).isoformat()
        summary += cap_notice(
            total_rows, row_cap, workspace_id=workspace_id, dataset_id=dataset_id
        )
        capped_cap = row_cap if is_capped(total_rows, row_cap) else None

        # The same Dimensions feed both the Iceberg table property and the
        # returned object, so a declared identity survives catalog hydration.
        dimensions = build_dimensions(
            crs=crs,
            extent=extent,
            geometry_column=geometry_column,
            query_extent=query_extent,
            query_time_window=query_time_window,
            columns=columns,
            identity_column=identity_column,
            base=base_dimensions,
        )

        final_props = self._build_table_properties(
            dimensions=dimensions,
            source=effective_source,
            dataset_type=DataStructure.STRUCTURED.value,
        )
        loop = asyncio.get_running_loop()
        location = await loop.run_in_executor(
            None,
            partial(
                self._finalize_table_sync,
                workspace_id,
                dataset_id,
                final_props,
            ),
        )

        try:
            await ctx.report_progress(1.0, None, None)
        except Exception:  # nosec B110
            pass

        obj = DatasetStorage._build_object(
            id=dataset_id,
            row_cap=capped_cap,
            workspace_id=workspace_id,
            title=title,
            description=description,
            location=location,
            size=total_rows,
            status=DatasetStatus.COMPLETE,
            columns=columns,
            geometry_column=geometry_column,
            crs=crs,
            extent=extent,
            source=effective_source,
            query_extent=query_extent,
            query_time_window=query_time_window,
            query_timestamp=timestamp,
            table_format=TableFormat.ICEBERG,
            identity_column=identity_column,
            base_dimensions=base_dimensions,
        )
        return obj.to_mcp_response(summary)
