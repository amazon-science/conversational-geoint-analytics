"""Shared Arrow utilities for Roots MCP servers.

Provides lightweight helpers for the Arrow-based data-motion paths
used by paginated servers (ESRI, OGC WFS) when streaming to Iceberg.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING
from uuid import uuid4

import httpx
import pyarrow as pa
import shapely
from mcp.server.fastmcp import Context
from mcp.types import TextContent

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.roots.core.paging import ResponseTooLargeError

if TYPE_CHECKING:
    from fangorn.roots.core.storage.base import BaseStorage
    from fangorn.roots.core.storage.continuation import ContinuationState


def sanitize_null_columns(table: pa.Table) -> pa.Table:
    """Cast ``pa.null()``-typed columns to ``pa.string()``.

    Handles both top-level null columns and ``list<null>`` columns
    (from empty lists where PyArrow can't infer the element type).

    Stopgap for PyIceberg <0.12: ``pa.null()`` has no Iceberg mapping yet.
    Once PyIceberg ships ``UnknownType`` (v3 spec), replace this with
    ``UnknownType`` on create → ``update_schema()`` when real values appear.
    """
    new_fields: list[pa.Field] = []
    new_columns: list[pa.ChunkedArray] = []
    needs_rebuild = False

    for field in table.schema:
        if field.type == pa.null():
            new_fields.append(pa.field(field.name, pa.string()))
            new_columns.append(table.column(field.name).cast(pa.string()))
            needs_rebuild = True
        elif pa.types.is_list(field.type) and field.type.value_type == pa.null():
            new_type = pa.list_(pa.string())
            new_fields.append(pa.field(field.name, new_type))
            new_columns.append(table.column(field.name).cast(new_type))
            needs_rebuild = True
        else:
            new_fields.append(field)
            new_columns.append(table.column(field.name))

    if not needs_rebuild:
        return table

    return pa.table(new_columns, schema=pa.schema(new_fields))


def reconcile_schema(page: pa.Table, table_schema: pa.Schema) -> pa.Table:
    """Cast *page* columns to match an existing Iceberg table schema.

    When the first page had all-null columns (cast to ``string`` by
    ``sanitize_null_columns``), later pages may infer a different type
    for those columns.  Iceberg only allows widening promotions, so
    ``string→int`` is rejected.  This function casts every mismatched
    column in the incoming page to the type the table already has,
    keeping the append valid.

    Uses safe casts: if a column cannot be converted to the target type
    (e.g. non-numeric strings → int64), the column is filled with nulls
    and a warning is logged rather than crashing the entire write.

    Once PyIceberg ships ``UnknownType`` (v3), this becomes unnecessary:
    create with ``UnknownType``, then ``update_schema()`` to the real
    type when it first appears — no lossy casts.
    """
    if page.schema.equals(table_schema):
        return page

    new_columns: list[pa.ChunkedArray] = []
    for field in table_schema:
        if field.name not in page.column_names:
            new_columns.append(pa.nulls(page.num_rows, type=field.type))
            continue
        col = page.column(field.name)
        if col.type != field.type:
            try:
                col = col.cast(field.type)
            except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
                logger.warning(
                    "Cannot cast column to table type, filling with nulls",
                    column=field.name,
                    from_type=str(col.type),
                    to_type=str(field.type),
                )
                col = pa.nulls(page.num_rows, type=field.type)
        new_columns.append(col)

    return pa.table(new_columns, schema=table_schema)


def merge_bounds(
    extent: list[float] | None,
    page_bounds: list[float] | None,
) -> list[float] | None:
    """Merge a page's bounding box into an accumulated extent.

    Both arguments use ``[minLon, minLat, maxLon, maxLat]`` order.
    Returns ``None`` only when both inputs are ``None``.
    """
    if page_bounds is None:
        return extent
    if extent is None:
        return list(page_bounds)
    return [
        min(extent[0], page_bounds[0]),
        min(extent[1], page_bounds[1]),
        max(extent[2], page_bounds[2]),
        max(extent[3], page_bounds[3]),
    ]


def geojson_features_to_arrow(
    features: list[dict],
    materialize_feature_id: bool = False,
) -> tuple[pa.Table, list[float] | None]:
    """Convert raw GeoJSON feature dicts to an Arrow table with WKT geometry.

    Accepts raw feature dicts (not Pydantic models) to avoid validation
    overhead.  Bounds are computed from the Shapely geometry created for
    WKT serialisation — no WKT re-parse needed.

    Args:
        features: Raw GeoJSON feature dicts.
        materialize_feature_id: When True, the top-level GeoJSON
            ``feature["id"]`` (where WFS servers put gml:id/fid) is written
            to a ``feature_id`` column so the identity survives persistence.
            The verified id always occupies ``feature_id``: a source
            property that already carries a ``feature_id`` key is renamed
            to ``source_feature_id`` (same rule on every page — the
            property schema is per-layer, so provenance never mixes).

    Returns:
        ``(arrow_table, page_bounds)`` — page_bounds is
        ``[minLon, minLat, maxLon, maxLat]`` or ``None``.

    Raises:
        ValueError: When identity materialization is requested and a
            feature's properties carry both ``feature_id`` and
            ``source_feature_id`` — the rename target is occupied, so
            there is no deterministic column for the source property.
    """
    if not features:
        return pa.table({"geometry": pa.array([], type=pa.string())}), None

    rows: list[dict] = []
    min_x = float("inf")
    min_y = float("inf")
    max_x = float("-inf")
    max_y = float("-inf")
    has_bounds = False

    for feature in features:
        row: dict = {}
        props = dict(feature.get("properties") or {})
        if materialize_feature_id:
            if "feature_id" in props:
                if "source_feature_id" in props:
                    raise ValueError(
                        "Cannot materialize verified feature id: source "
                        "properties carry both 'feature_id' and "
                        "'source_feature_id', so the source 'feature_id' "
                        "property has no collision-free column to move to"
                    )
                props["source_feature_id"] = props.pop("feature_id")
            raw_id = feature.get("id")
            row["feature_id"] = str(raw_id) if raw_id is not None else None
        geom = feature.get("geometry")
        if geom is not None:
            shapely_geom = shapely.geometry.shape(geom)
            row["geometry"] = shapely.to_wkt(shapely_geom)
            b = shapely_geom.bounds
            min_x = min(min_x, b[0])
            min_y = min(min_y, b[1])
            max_x = max(max_x, b[2])
            max_y = max(max_y, b[3])
            has_bounds = True
        else:
            row["geometry"] = None

        row.update(props)
        rows.append(row)

    arrow_table = pa.Table.from_pylist(rows)
    arrow_table = sanitize_null_columns(arrow_table)

    page_bounds = [min_x, min_y, max_x, max_y] if has_bounds else None
    return arrow_table, page_bounds


def classify_external_error(e: Exception) -> ErrorCode:
    """Classify an external service exception into an ``ErrorCode``.

    Checks exception types first (httpx hierarchy), then falls back to
    string matching for wrapped or re-raised exceptions.
    """
    if isinstance(e, ResponseTooLargeError):
        return ErrorCode.UPSTREAM_TOO_LARGE
    if isinstance(e, httpx.TimeoutException):
        return ErrorCode.TIMEOUT
    if isinstance(e, httpx.ConnectError):
        return ErrorCode.CONNECTION_ERROR
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        if code == 429:
            return ErrorCode.RATE_LIMITED
        if code == 503:
            return ErrorCode.SERVICE_UNAVAILABLE

    error_str = str(e).lower()
    if "timeout" in error_str:
        return ErrorCode.TIMEOUT
    if "429" in error_str or "rate limit" in error_str:
        return ErrorCode.RATE_LIMITED
    if "connection" in error_str or "connect" in error_str:
        return ErrorCode.CONNECTION_ERROR
    if "503" in error_str or "unavailable" in error_str:
        return ErrorCode.SERVICE_UNAVAILABLE
    return ErrorCode.INVOCATION_ERROR


def describe_external_error(e: Exception) -> str:
    """Render an external service exception as a tool-error message.

    httpx timeouts often stringify to ``""``, which leaves the caller with an
    error code and no message. httpx errors are described by exception type and
    the endpoint called — scheme, host and path only, never the query string,
    which can carry tokens.

    Args:
        e: The exception raised while calling the external service.

    Returns:
        A non-empty, query-free description of the failure.
    """
    error_type = type(e).__name__
    if isinstance(e, httpx.HTTPError):
        try:
            url = e.request.url
        except RuntimeError:
            return f"{error_type}: {e}" if str(e) else error_type
        endpoint = f"{url.scheme}://{url.host}{url.path}"
        if isinstance(e, httpx.HTTPStatusError):
            status = e.response.status_code
            reason = e.response.reason_phrase
            return f"{error_type} calling {endpoint}: HTTP {status} {reason}".rstrip()
        detail = str(e)
        return f"{error_type} calling {endpoint}" + (f": {detail}" if detail else "")
    return str(e) or error_type


async def stream_pages_to_storage(
    storage: BaseStorage,
    pages: AsyncIterator[tuple[pa.Table, list[float] | None]],
    ctx: Context,
    workspace_id: str,
    dataset_id: str,
    title: str,
    description: str,
    summary_template: str,
    crs: str = "EPSG:4326",
    query_extent: str | None = None,
    identity_column: str | None = None,
    row_cap: int | None = None,
    continuation: ContinuationState | None = None,
    flush_page_count: int = 10,
) -> list[TextContent]:
    """Stream Arrow pages into storage and return an MCP response.

    When the storage backend supports incremental writes (Iceberg), pages
    are appended one at a time via begin/append/finalize.  When it does
    not (Parquet), all pages are collected in memory, converted to a
    GeoDataFrame, and written in a single ``persist_and_respond`` call.

    Args:
        storage: Storage backend (Iceberg or Parquet).
        pages: Async iterator yielding ``(pa.Table, bounds)`` per page.
        ctx: MCP request context (for progress reporting).
        workspace_id: Workspace isolation boundary.
        dataset_id: Unique dataset identifier (typically tool_call_id).
        title: Human-readable dataset title.
        description: Dataset description.
        summary_template: Summary with ``{total_rows}`` placeholder.
        crs: Coordinate reference system.
        query_extent: Original query extent (WKT).
        identity_column: Producer-declared per-row identity column.
        row_cap: The producer's per-query row ceiling, when it has one. Handed
            to storage, which is the single boundary that appends the truncation
            notice — see :func:`fangorn.roots.core.truncation.cap_notice`.
        continuation: The existing dataset ``dataset_id`` names, when this call
            resumes an earlier one. Pages are appended to it rather than
            replacing it; the response describes the whole dataset; a failure
            rolls back only this call's appends.
        flush_page_count: Pages buffered per Iceberg append. Each append is a
            snapshot (~1s), so batching helps throughput; but the buffer is
            held in memory, so producers with large pages (wide WKT polygons)
            should flush more often.

    Returns:
        MCP ``TextContent`` response list.

    Raises:
        NotImplementedError: For a continuation on a backend without
            ``supports_continuation``.
    """
    if continuation is not None and not storage.supports_continuation:
        raise NotImplementedError("This storage backend cannot append to a dataset")
    if not storage.supports_incremental:
        return await _collect_and_persist(
            storage,
            pages,
            ctx,
            workspace_id,
            dataset_id,
            title,
            description,
            summary_template,
            crs,
            query_extent,
            identity_column,
            row_cap,
        )

    return await _stream_incremental(
        storage,
        pages,
        ctx,
        workspace_id,
        dataset_id,
        title,
        description,
        summary_template,
        crs,
        query_extent,
        identity_column,
        row_cap,
        flush_page_count=flush_page_count,
        continuation=continuation,
    )


async def _collect_and_persist(
    storage: BaseStorage,
    pages: AsyncIterator[tuple[pa.Table, list[float] | None]],
    ctx: Context,
    workspace_id: str,
    dataset_id: str,
    title: str,
    description: str,
    summary_template: str,
    crs: str,
    query_extent: str | None,
    identity_column: str | None = None,
    row_cap: int | None = None,
) -> list[TextContent]:
    """Parquet fallback: collect all pages into a GeoDataFrame and write."""
    import geopandas as gpd  # noqa: PLC0415

    from fangorn.roots.core.geometry import safe_geoseries_from_wkt  # noqa: PLC0415

    tables: list[pa.Table] = []
    async for arrow_page, _page_bounds in pages:
        if tables:
            arrow_page = reconcile_schema(arrow_page, tables[0].schema)
        tables.append(arrow_page)

    if not tables:
        return storage.empty_result(
            workspace_id=workspace_id,
            tool_call_id=dataset_id,
            title=title,
            description=f"{description} - no results",
            summary=f"No features found. {description}",
            query_extent=query_extent,
        )

    combined = pa.concat_tables(tables)
    df = combined.to_pandas()

    if "geometry" in df.columns:
        df["geometry"] = safe_geoseries_from_wkt(df["geometry"])
        gdf = gpd.GeoDataFrame(df, geometry="geometry", crs=crs)
    else:
        gdf = gpd.GeoDataFrame(df)

    return await storage.persist_and_respond(
        ctx=ctx,
        gdf=gdf,
        workspace_id=workspace_id,
        tool_call_id=dataset_id,
        title=title,
        description=description,
        summary=summary_template.format(total_rows=len(gdf)),
        crs=crs,
        query_extent=query_extent,
        identity_column=identity_column,
        row_cap=row_cap,
    )


async def _stream_incremental(
    storage: BaseStorage,
    pages: AsyncIterator[tuple[pa.Table, list[float] | None]],
    ctx: Context,
    workspace_id: str,
    dataset_id: str,
    title: str,
    description: str,
    summary_template: str,
    crs: str,
    query_extent: str | None,
    identity_column: str | None = None,
    row_cap: int | None = None,
    flush_page_count: int = 10,
    continuation: ContinuationState | None = None,
) -> list[TextContent]:
    """Iceberg path: stream pages via begin/append/finalize.

    Pages are buffered and flushed as a single Iceberg append every
    ``flush_page_count`` pages.  Each append creates a snapshot, so
    batching avoids per-page snapshot overhead (~1s each).

    A continuation starts from the existing table: every page is appended
    (``append_page`` reconciles it to the table's schema), the totals and
    extent include what was already there, and a failure rolls the table back
    to the snapshot it started from instead of dropping it — unless another
    call appended to the table meanwhile, whose rows the rollback must not
    remove. The rollback also runs when the call is cancelled (a timeout or a
    disconnect), shielded so the cancellation cannot interrupt it.
    """
    writer = uuid4().hex if continuation is not None else None
    incremental_started = continuation is not None
    total_rows = continuation.rows if continuation else 0
    spatial = continuation.spatial if continuation else None
    extent_bounds = spatial.extent if spatial else None
    columns = continuation.columns if continuation else None
    geometry_column = continuation.geometry_column if continuation else None
    if spatial is not None:
        crs = spatial.crs
    page_buffer: list[pa.Table] = []
    canonical_schema: pa.Schema | None = None

    async def _flush_buffer() -> int:
        """Concatenate buffered pages and append as a single batch."""
        if not page_buffer:
            return 0
        combined = pa.concat_tables(page_buffer)
        page_buffer.clear()
        rows = await storage.append_page(
            workspace_id, dataset_id, combined, writer=writer
        )
        return rows

    try:
        async for arrow_page, page_bounds in pages:
            if not incremental_started:
                await storage.begin_incremental(
                    workspace_id,
                    dataset_id,
                    arrow_page,
                    crs=crs,
                )
                total_rows += arrow_page.num_rows
                canonical_schema = arrow_page.schema
                columns = [
                    {"name": f.name, "type": str(f.type)}
                    for f in arrow_page.schema
                    if f.name != "geometry"
                ]
                geometry_column = (
                    "geometry" if "geometry" in arrow_page.column_names else None
                )
                incremental_started = True
            else:
                if canonical_schema is not None:
                    arrow_page = reconcile_schema(arrow_page, canonical_schema)
                elif page_buffer:
                    arrow_page = reconcile_schema(arrow_page, page_buffer[0].schema)
                page_buffer.append(arrow_page)
                if len(page_buffer) >= flush_page_count:
                    total_rows += await _flush_buffer()

            extent_bounds = merge_bounds(extent_bounds, page_bounds)

        total_rows += await _flush_buffer()

        if total_rows == 0:
            return storage.empty_result(
                workspace_id=workspace_id,
                tool_call_id=dataset_id,
                title=title,
                description=f"{description} - no results",
                summary=f"No features found. {description}",
                query_extent=query_extent,
            )

        return await storage.finalize_incremental(
            ctx=ctx,
            workspace_id=workspace_id,
            dataset_id=dataset_id,
            title=title,
            description=description,
            summary=summary_template.format(total_rows=total_rows),
            total_rows=total_rows,
            crs=crs,
            extent=extent_bounds,
            columns=columns,
            geometry_column=geometry_column,
            query_extent=query_extent,
            identity_column=identity_column,
            row_cap=row_cap,
        )

    except (Exception, asyncio.CancelledError):
        if continuation is not None and writer is not None:
            try:
                await asyncio.shield(
                    storage.rollback_continuation(
                        workspace_id, dataset_id, continuation.snapshot_id, writer
                    )
                )
            except Exception as rollback_err:
                logger.warning(
                    f"Continuation rollback failed for {dataset_id}: {rollback_err}"
                )
        elif incremental_started:
            try:
                await asyncio.shield(
                    storage.rollback_incremental(workspace_id, dataset_id)
                )
            except Exception as rollback_err:
                logger.warning(f"Rollback failed for {dataset_id}: {rollback_err}")
        raise
