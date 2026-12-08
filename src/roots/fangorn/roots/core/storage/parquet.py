"""Parquet/S3 storage backend for Roots MCP servers."""

from __future__ import annotations

import asyncio
import mimetypes
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from io import BytesIO

import duckdb
import geopandas as gpd
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from mcp.server.fastmcp import Context
from mcp.types import TextContent

from fangorn.heartwood.aws import (
    aws_client,
    get_aws_session,
    get_workspace_credentials,
    workspace_s3_client,
)
from fangorn.heartwood.duckdb import build_read_expr, extension_connect_config
from fangorn.heartwood.duckdb.storage_secret import (
    SCOPED_CONNECT_CONFIG,
    prepare_scoped_connection,
    workspace_secret_sql,
)
from fangorn.heartwood.enums import DatasetStatus, DataStructure, TableFormat
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import WorkspaceObject
from fangorn.heartwood.models.annotation import Annotation
from fangorn.heartwood.models.dimensions import Dimensions
from fangorn.heartwood.models.provenance import ObjectProvenance
from fangorn.roots.core.storage.base import (
    BaseStorage,
    BlobTooLargeError,
    build_dimensions,
    finalize_dimensions,
)
from fangorn.roots.core.storage.paths import format_workspace_data_prefix
from fangorn.roots.core.truncation import cap_notice, is_capped

# S3 requires every multipart part except the last to be >= 5 MiB. We buffer
# incoming chunks up to this size before flushing a part, so a large asset is
# uploaded in bounded-memory slices rather than held whole.
_MULTIPART_PART_BYTES = 8 * 1024 * 1024  # 8 MiB


def _extension_for_mime(mime_type: str) -> str:
    """Derive a file extension from a MIME type for the S3 key.

    STAC assets commonly declare parameterized media types such as
    ``image/tiff; application=geotiff``; ``mimetypes.guess_extension`` returns
    ``None`` for those, so strip parameters before guessing and fall back to
    ``.bin``. The extension is cosmetic — reads use the stored ``location`` —
    but a clean key keeps S3 listings legible.
    """
    base = mime_type.split(";", 1)[0].strip()
    return mimetypes.guess_extension(base) or ".bin"


_UUID_RE = re.compile(r"^[0-9a-f]{8}-", re.IGNORECASE)

# Deprecated: heuristic fallback for tools that don't emit explicit annotations.
# Tools should emit system:column:<name>:semantic annotations directly using the
# canonical renderer vocabulary. This mapping will be removed once all
# tools annotate their output columns explicitly.
_NAME_SEMANTICS: dict[str, str] = {
    "cron_schedule": "cron",
    "cron": "cron",
    "schedule": "cron",
    "url": "url",
    "href": "url",
    "link": "url",
    "email": "email",
    "created_at": "datetime",
    "updated_at": "datetime",
    "timestamp": "datetime",
    "time": "datetime",
    "date": "datetime",
    "plan_id": "uuid",
    "execution_id": "uuid",
    "dataset_id": "uuid",
    "workspace_id": "uuid",
    "session_id": "uuid",
    "conversation_id": "uuid",
    "trace_id": "uuid",
    "tags": "tags",
    "labels": "tags",
    "output_nodes": "tags",
    "nodes": "nodes",
    "edges": "edges",
    "parameters": "json",
    "provenance": "provenance",
    "metadata": "json",
    "lat": "coordinate",
    "lon": "coordinate",
    "latitude": "coordinate",
    "longitude": "coordinate",
    "speed": "measurement",
    "bearing": "measurement",
    "heading": "measurement",
    "altitude": "measurement",
    "depth": "measurement",
    "temperature": "measurement",
    "anomaly_score": "measurement",
    "avg_speed": "measurement",
    "speed_variance": "measurement",
    "dwell_minutes": "duration",
    "total_dwell_minutes": "duration",
    "duration_minutes": "duration",
    "duration": "duration",
    "visit_count": "count",
    "unique_hotspots": "count",
    "ping_count": "count",
    "count": "count",
    "mmsi": "entity_id",
    "imo": "entity_id",
    "vessel_id": "entity_id",
    "track_id": "entity_id",
    "hotspot_id": "entity_id",
    "segment_id": "entity_id",
}


def _infer_column_annotations(
    gdf: gpd.GeoDataFrame,
    columns: list[dict[str, str]],
) -> list[Annotation]:
    """Infer semantic type annotations from column names and dtypes."""
    annotations: list[Annotation] = []

    for col_info in columns:
        name = col_info["name"]
        dtype = col_info["type"]
        semantic: str | None = None

        name_lower = name.lower()
        if name_lower in _NAME_SEMANTICS:
            semantic = _NAME_SEMANTICS[name_lower]
        elif name_lower.endswith("_id") or name_lower.endswith("_uuid"):
            semantic = "uuid"
        elif name_lower.endswith("_at") or name_lower.endswith("_time"):
            semantic = "datetime"
        elif name_lower.endswith("_url") or name_lower.endswith("_link"):
            semantic = "url"

        if not semantic:
            if "datetime" in dtype:
                semantic = "datetime"
            elif dtype == "bool":
                semantic = "boolean"

        if not semantic and dtype == "object" and not gdf.empty and name in gdf.columns:
            sample = gdf[name].dropna().head(5)
            if not sample.empty:
                first = str(sample.iloc[0])
                if _UUID_RE.match(first) and len(first) == 36:
                    semantic = "uuid"
                elif first.startswith("{") or first.startswith("["):
                    semantic = "json"
                elif first.startswith("http://") or first.startswith("https://"):
                    semantic = "url"

        if semantic:
            annotations.append(
                Annotation(key=f"system:column:{name}:semantic", value=semantic)
            )

    return annotations


class DatasetStorage(BaseStorage):
    """Handles reading and writing geospatial datasets to S3 as Parquet.

    This service provides direct S3 access for Roots workers,
    following the Spark-like model where workers access shared storage directly.
    """

    def __init__(
        self,
        bucket: str,
        prefix: str = "xylem",
        source_name: str = "roots",
    ):
        super().__init__(source_name=source_name)
        self.bucket = bucket
        self.prefix = prefix.rstrip("/")

    def get_output_location(self, workspace_id: str, dataset_id: str) -> str:
        """Generate S3 URI for an output dataset."""
        key = f"{self.prefix}/{workspace_id}/{self.source_name}/{dataset_id}.parquet"
        return f"s3://{self.bucket}/{key}"

    def workspace_prefix(self, workspace_id: str) -> str | None:
        """``s3://{bucket}/{prefix}/{workspace_id}/{source_name}/``, or ``None``.

        ``None`` when no bucket is configured or the bucket or workspace id is
        malformed, so there is no boundary.
        """
        data_prefix = format_workspace_data_prefix(
            self.bucket, self.prefix, workspace_id
        )
        if data_prefix is None:
            return None
        return f"{data_prefix}/{self.source_name}/"

    def get_blob_location(
        self, workspace_id: str, dataset_id: str, mime_type: str
    ) -> str:
        """Generate an S3 URI for a binary BLOB.

        Uses a mime-derived extension instead of ``.parquet``. The key layout
        (``{prefix}/{workspace_id}/{source_name}/{dataset_id}{ext}``) matches
        xylem's ``S3ObjectHandler`` reconstruction so a registered BLOB is
        readable through the gateway.
        """
        ext = _extension_for_mime(mime_type)
        key = f"{self.prefix}/{workspace_id}/{self.source_name}/{dataset_id}{ext}"
        return f"s3://{self.bucket}/{key}"

    def _parse_s3_uri(self, uri: str) -> tuple[str, str]:
        """Parse S3 URI into bucket and key."""
        if not uri.startswith("s3://"):
            raise ValueError(f"Invalid S3 URI: {uri}")
        path = uri[5:]  # Remove 's3://'
        parts = path.split("/", 1)
        if len(parts) != 2:
            raise ValueError(f"Invalid S3 URI: {uri}")
        return parts[0], parts[1]

    async def read_arrow(self, location: str, *, workspace_id: str | None) -> pa.Table:
        """Read a parquet dataset from S3 as a raw Arrow table.

        Args:
            location: S3 URI of the dataset.
            workspace_id: The caller's workspace, which owns ``location``.
        """
        bucket, key = self._parse_s3_uri(location)
        logger.debug(f"Reading arrow from s3://{bucket}/{key}")

        async with workspace_s3_client(workspace_id) as s3:
            response = await s3.get_object(Bucket=bucket, Key=key)
            body = await response["Body"].read()

        return pq.read_table(BytesIO(body))

    async def read_dataset(
        self, location: str, *, workspace_id: str | None
    ) -> gpd.GeoDataFrame:
        """Read a dataset from S3 as a GeoDataFrame.

        Delegates to read_parquet() for the Parquet backend.
        """
        return await self.read_parquet(location, workspace_id=workspace_id)

    async def read_parquet(
        self, location: str, *, workspace_id: str | None
    ) -> gpd.GeoDataFrame:
        """Read a parquet dataset from S3.

        Supports single files and glob/Hive-partitioned paths. Single-file
        reads use ``s3.get_object()`` for simplicity. Glob patterns (``*``)
        are delegated to DuckDB's ``read_parquet()`` with Hive partitioning.

        Args:
            location: S3 URI of the dataset.
            workspace_id: The caller's workspace, which owns ``location``.
        """
        if "*" in location:
            return await self._read_parquet_glob(location, workspace_id)

        bucket, key = self._parse_s3_uri(location)
        logger.debug(f"Reading parquet from s3://{bucket}/{key}")

        async with workspace_s3_client(workspace_id) as s3:
            response = await s3.get_object(Bucket=bucket, Key=key)
            body = await response["Body"].read()

        buffer = BytesIO(body)
        try:
            gdf = gpd.read_parquet(buffer)
        except Exception:
            buffer.seek(0)
            df = pd.read_parquet(buffer)
            if "geometry" in df.columns:
                gdf = gpd.GeoDataFrame(df, geometry="geometry")
            else:
                gdf = gpd.GeoDataFrame(df)

        logger.debug(f"Read {len(gdf)} features from {location}")
        return gdf

    async def _read_parquet_glob(
        self, location: str, workspace_id: str | None
    ) -> gpd.GeoDataFrame:
        """Read a glob/Hive-partitioned parquet dataset via DuckDB.

        With scoped credentials off the connection loads the process's AWS
        credentials, as before. With them on it can sign only with the
        workspace's: persistent secrets are off, the ``s3_*`` fallbacks are
        blank, and the one S3 secret holds the workspace's credentials.
        """
        expr = build_read_expr(location)
        # Fetched here, on the event loop: the provider caches per loop.
        credentials = await get_workspace_credentials(workspace_id)
        region = get_aws_session().get_config_variable("region")

        def _read() -> pd.DataFrame:
            if credentials is None:
                con = duckdb.connect(config=extension_connect_config())
            else:
                con = duckdb.connect(
                    config={**extension_connect_config(), **SCOPED_CONNECT_CONFIG}
                )
            try:
                if credentials is None:
                    con.execute("LOAD httpfs; LOAD aws;")
                    con.execute("CALL load_aws_credentials();")
                else:
                    con.execute("LOAD httpfs;")
                    prepare_scoped_connection(con)
                    # Embeds key material: never log this statement.
                    con.execute(workspace_secret_sql(credentials, region=region))
                return con.execute(f"SELECT * FROM {expr}").fetchdf()  # nosec B608, nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query, python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
            finally:
                con.close()

        loop = asyncio.get_running_loop()
        df = await loop.run_in_executor(None, _read)
        logger.debug(f"Read {len(df)} rows from glob {location}")

        if "geometry" in df.columns:
            return gpd.GeoDataFrame(df, geometry="geometry")
        return gpd.GeoDataFrame(df)

    async def write_parquet(
        self,
        gdf: gpd.GeoDataFrame,
        location: str,
    ) -> None:
        """Write a GeoDataFrame to S3 as parquet."""
        bucket, key = self._parse_s3_uri(location)
        logger.debug(f"Writing {len(gdf)} features to s3://{bucket}/{key}")

        buffer = BytesIO()
        gdf.to_parquet(buffer, index=False)
        buffer.seek(0)

        async with aws_client("s3") as s3:
            await s3.put_object(
                Bucket=bucket,
                Key=key,
                Body=buffer.getvalue(),
                ContentType="application/vnd.apache.parquet",
            )

        logger.debug(f"Successfully wrote parquet to {location}")

    async def delete_parquet(self, location: str) -> None:
        """Delete a parquet file from S3."""
        bucket, key = self._parse_s3_uri(location)
        logger.debug(f"Deleting s3://{bucket}/{key}")

        async with aws_client("s3") as s3:
            await s3.delete_object(Bucket=bucket, Key=key)

    async def persist_and_respond(
        self,
        ctx: Context,
        gdf: gpd.GeoDataFrame,
        workspace_id: str,
        tool_call_id: str,
        title: str,
        description: str,
        summary: str,
        crs: str = "EPSG:4326",
        source: str | None = None,
        query_extent: str | None = None,
        query_time_window: list[str] | None = None,
        query_timestamp: str | None = None,
        identity_column: str | None = None,
        base_dimensions: Dimensions | None = None,
        transformation: str | None = None,
        row_cap: int | None = None,
    ) -> list[TextContent]:
        """Write a GeoDataFrame to S3 and return a standard MCP response."""
        effective_source = source or self.source_name
        summary += cap_notice(
            len(gdf), row_cap, workspace_id=workspace_id, dataset_id=tool_call_id
        )
        capped_cap = row_cap if is_capped(len(gdf), row_cap) else None
        timestamp = query_timestamp or datetime.now(UTC).isoformat()

        if len(gdf) == 0 and len(gdf.columns) == 0:
            # Nothing to store: no rows and no schema (a zero-column Parquet
            # file is unreadable). A zero-row frame WITH columns takes the
            # write path below, so downstream tools read it as an empty table.
            columns, geometry_column = WorkspaceObject.schema_from_dataframe(gdf)
            obj = self._build_object(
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
                table_format=TableFormat.PARQUET,
                identity_column=identity_column,
                base_dimensions=base_dimensions,
                transformation=transformation,
            )
            return obj.to_mcp_response(summary)

        try:
            await ctx.report_progress(0.0, None, None)
        except Exception:  # nosec B110
            pass

        output_location = self.get_output_location(workspace_id, tool_call_id)
        await self.write_parquet(gdf, output_location)

        try:
            await ctx.report_progress(1.0, None, None)
        except Exception:  # nosec B110
            pass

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
        annotations = _infer_column_annotations(gdf, columns) if columns else None

        obj = self._build_object(
            id=tool_call_id,
            workspace_id=workspace_id,
            title=title,
            description=description,
            location=output_location,
            row_cap=capped_cap,
            size=len(gdf),
            status=DatasetStatus.COMPLETE if len(gdf) else DatasetStatus.EMPTY,
            columns=columns,
            geometry_column=geometry_column,
            crs=crs,
            extent=extent,
            source=effective_source,
            query_extent=query_extent,
            query_time_window=query_time_window,
            query_timestamp=timestamp,
            table_format=TableFormat.PARQUET,
            annotations=annotations,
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
        """Write an Arrow table and return a standard MCP response.

        The caller builds the WorkspaceObject with all metadata (dimensions,
        annotations, provenance). Storage writes the Arrow table directly,
        fills location and size, and returns the MCP response.
        """
        if table.num_rows == 0 and table.num_columns == 0:
            # Nothing to store: no rows and no schema (a zero-column Parquet
            # file is unreadable). A zero-row table WITH columns is written
            # below so downstream tools can read it as an empty table.
            workspace_object.status = DatasetStatus.EMPTY
            workspace_object.location = ""
            return workspace_object.to_mcp_response(summary)

        location = self.get_output_location(
            workspace_object.workspace_id, workspace_object.id
        )

        bucket, key = self._parse_s3_uri(location)
        s3_path = f"{bucket}/{key}"
        s3fs = pa.fs.S3FileSystem()
        await asyncio.to_thread(pq.write_table, table, s3_path, filesystem=s3fs)

        workspace_object.location = location
        workspace_object.size = table.num_rows
        workspace_object.status = (
            DatasetStatus.COMPLETE if table.num_rows else DatasetStatus.EMPTY
        )
        workspace_object.structure = DataStructure.STRUCTURED
        workspace_object.mime_type = "application/vnd.apache.parquet"
        workspace_object.table_format = TableFormat.PARQUET

        finalize_dimensions(workspace_object, table.schema)

        return workspace_object.to_mcp_response(summary)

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
        """Stream binary content to S3 via multipart upload as a BLOB.

        Enforces ``max_bytes`` twice: against ``content_length`` up front (a
        source may declare an oversized asset before we stream a byte) and
        again as bytes accumulate (a source may under-declare or omit the
        header). On any failure — cap breach or transport error — the
        multipart upload is aborted so no orphaned parts are billed.
        """
        # Pre-flight: reject a declared-oversized asset before opening the upload.
        if content_length is not None and content_length > max_bytes:
            raise BlobTooLargeError(max_bytes, content_length)

        location = self.get_blob_location(
            workspace_object.workspace_id, workspace_object.id, mime_type
        )
        bucket, key = self._parse_s3_uri(location)
        logger.debug(f"Streaming blob to s3://{bucket}/{key}")

        try:
            await ctx.report_progress(0.0, None, None)
        except Exception:  # nosec B110
            pass

        total_bytes = 0
        async with aws_client("s3") as s3:
            create = await s3.create_multipart_upload(
                Bucket=bucket, Key=key, ContentType=mime_type
            )
            upload_id = create["UploadId"]
            parts: list[dict] = []
            buffer = bytearray()
            part_number = 1

            async def _flush_part(body: bytes) -> None:
                nonlocal part_number
                resp = await s3.upload_part(
                    Bucket=bucket,
                    Key=key,
                    PartNumber=part_number,
                    UploadId=upload_id,
                    Body=body,
                )
                parts.append({"ETag": resp["ETag"], "PartNumber": part_number})
                part_number += 1

            try:
                async for chunk in chunks:
                    if not chunk:
                        continue
                    total_bytes += len(chunk)
                    # Re-check against the running total: a source that omits or
                    # lies about Content-Length is caught here mid-stream.
                    if total_bytes > max_bytes:
                        raise BlobTooLargeError(max_bytes, total_bytes)
                    buffer.extend(chunk)
                    while len(buffer) >= _MULTIPART_PART_BYTES:
                        await _flush_part(bytes(buffer[:_MULTIPART_PART_BYTES]))
                        del buffer[:_MULTIPART_PART_BYTES]

                # Final part: S3 forbids a zero-length part unless it is the only
                # one, so always flush the remainder (even if empty) when it is
                # the sole part; otherwise flush only non-empty remainders.
                if buffer or not parts:
                    await _flush_part(bytes(buffer))

                await s3.complete_multipart_upload(
                    Bucket=bucket,
                    Key=key,
                    UploadId=upload_id,
                    MultipartUpload={"Parts": parts},
                )
            except BaseException:
                # Cap breach, transport error, or cancellation — drop the
                # partial upload so no orphaned parts accrue storage cost.
                try:
                    await s3.abort_multipart_upload(
                        Bucket=bucket, Key=key, UploadId=upload_id
                    )
                except Exception:
                    logger.warning(
                        "Failed to abort multipart upload after error",
                        bucket=bucket,
                        key=key,
                        upload_id=upload_id,
                    )
                raise

        try:
            await ctx.report_progress(1.0, None, None)
        except Exception:  # nosec B110
            pass

        logger.debug(f"Wrote {total_bytes} bytes to {location}")

        workspace_object.location = location
        workspace_object.size = total_bytes
        workspace_object.status = DatasetStatus.COMPLETE
        workspace_object.structure = DataStructure.BLOB
        workspace_object.mime_type = mime_type
        workspace_object.table_format = None

        return workspace_object.to_mcp_response(summary)

    @staticmethod
    def _build_object(
        *,
        id: str,
        workspace_id: str,
        title: str,
        description: str,
        location: str,
        size: int,
        status: DatasetStatus,
        columns: list[dict[str, str]] | None,
        geometry_column: str | None,
        crs: str,
        extent: list[float] | None,
        source: str,
        query_extent: str | None,
        query_time_window: list[str] | None,
        query_timestamp: str | None,
        table_format: TableFormat,
        annotations: list[Annotation] | None = None,
        identity_column: str | None = None,
        base_dimensions: Dimensions | None = None,
        transformation: str | None = None,
        row_cap: int | None = None,
    ) -> WorkspaceObject:
        """Build a WorkspaceObject from persist parameters.

        ``row_cap`` is set only when the result landed on its cap: the object
        is then marked truncated.
        """
        return WorkspaceObject(
            id=id,
            workspace_id=workspace_id,
            title=title,
            description=description,
            structure=DataStructure.STRUCTURED,
            mime_type="application/vnd.apache.parquet",
            table_format=table_format,
            location=location,
            size=size,
            status=status,
            dimensions=build_dimensions(
                crs=crs,
                extent=extent,
                geometry_column=geometry_column,
                query_extent=query_extent,
                query_time_window=query_time_window,
                columns=columns,
                identity_column=identity_column,
                base=base_dimensions,
            ),
            annotations=annotations,
            truncated=row_cap is not None,
            row_cap=row_cap,
            provenance=ObjectProvenance(
                source=source,
                query_timestamp=query_timestamp,
                transformation=transformation,
            ),
        )
