"""Base storage class for Roots MCP servers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pyarrow as pa
from mcp.server.fastmcp import Context
from mcp.types import TextContent

from fangorn.heartwood.models import (
    Dimensions,
    SpatialInfo,
    TabularInfo,
    TemporalInfo,
    WorkspaceObject,
    propagate_dimensions,
)

if TYPE_CHECKING:
    import geopandas as gpd

    from fangorn.roots.core.storage.continuation import ContinuationState


class BlobTooLargeError(Exception):
    """Raised when a streamed blob exceeds the configured byte cap.

    Carries the cap so the caller can surface an actionable message. The
    ``limit_bytes`` is the ceiling that was breached; ``observed_bytes`` is
    the size that triggered the breach (from ``Content-Length`` when known,
    otherwise the running byte count at the point the cap was exceeded).
    """

    def __init__(self, limit_bytes: int, observed_bytes: int | None = None) -> None:
        self.limit_bytes = limit_bytes
        self.observed_bytes = observed_bytes
        detail = f"{observed_bytes} bytes" if observed_bytes is not None else "stream"
        super().__init__(
            f"Blob {detail} exceeds the maximum download size of {limit_bytes} bytes."
        )


def build_dimensions(
    *,
    crs: str = "EPSG:4326",
    extent: list[float] | None = None,
    geometry_column: str | None = None,
    query_extent: str | None = None,
    query_time_window: list[str] | None = None,
    columns: list[dict[str, str]] | None = None,
    identity_column: str | None = None,
    base: Dimensions | None = None,
) -> Dimensions | None:
    """Assemble output Dimensions from the written data and its lineage.

    The single assembly point for every storage backend, and the ONE
    place propagation runs — here the written schema is finally known, so
    every axis can be constructed whole or not at all.  ``base`` is the
    input dataset's dimensions, passed raw by transformer tools; each
    carried axis is checked against the written columns via its own
    ``propagate``/``surviving_identity``.  Values computed from the
    written data and explicitly passed declarations win over carried
    ones.

    A tabular axis forms whenever the written schema is known. Row
    identity is optional — present when declared or carried and
    surviving, absent for aggregations and multi-dataset joins.

    Args:
        crs: Coordinate reference system of the written geometry.
        extent: Bounding box [minLon, minLat, maxLon, maxLat] of the data.
        geometry_column: Name of the geometry column, when present.
        query_extent: WKT of the query geometry that produced the data.
        query_time_window: [start_iso, end_iso] bounds of the query.
        columns: Column schema of the written data (geometry excluded).
        identity_column: Producer-declared per-row identity column.
        base: The input dataset's dimensions, when this output derives
            from one — raw, unfiltered; propagation happens here.

    Returns:
        A Dimensions instance, or None when nothing is declared.
    """
    written = {c["name"] for c in columns or []}
    if geometry_column:
        written.add(geometry_column)
    carried = propagate_dimensions(base, written) or Dimensions()

    spatial: SpatialInfo | None = None
    if geometry_column or extent or query_extent:
        spatial = SpatialInfo(
            crs=crs,
            extent=extent,
            geometry_column=geometry_column,
            query_extent=query_extent,
        )
    elif carried.spatial is not None:
        # A carried coordinate pair brings the input's OWN frame: those columns
        # hold plain numbers, so the only thing that says what they mean is
        # whatever declared them coordinates. This call's ``crs`` describes
        # geometry it wrote, and it wrote none.
        spatial = SpatialInfo(
            crs=carried.spatial.crs,
            geometry_column=carried.spatial.geometry_column,
            latitude_column=carried.spatial.latitude_column,
            longitude_column=carried.spatial.longitude_column,
            query_extent=query_extent,
        )

    temporal: TemporalInfo | None = None
    if query_time_window:
        temporal = TemporalInfo(query_time_window=query_time_window)
    elif carried.temporal is not None:
        temporal = carried.temporal

    resolved_identity = identity_column or (
        base.tabular.surviving_identity(written)
        if base is not None and base.tabular is not None
        else None
    )
    tabular: TabularInfo | None = None
    if columns:
        tabular = TabularInfo(
            columns=columns,
            identity_column=resolved_identity,
        )

    if not (tabular or spatial or temporal):
        return None
    return Dimensions(tabular=tabular, spatial=spatial, temporal=temporal)


def finalize_dimensions(
    workspace_object: WorkspaceObject,
    schema: pa.Schema,
) -> None:
    """Re-form the object's dimensions against the written Arrow schema.

    The ``persist()`` counterpart of ``build_dimensions``: the caller
    carries its input's dimensions raw on the object, and this checks
    each axis against what was actually written.  The tabular axis
    re-forms with schema always, identity when it survives;
    spatial/temporal bindings survive per their own ``propagate``.
    """
    written = set(schema.names)
    columns = [
        {"name": name, "type": str(schema.field(name).type)}
        for name in schema.names
        if name != "geometry"
    ]
    base = workspace_object.dimensions
    dims = propagate_dimensions(base, written) or Dimensions()
    identity = (
        base.tabular.surviving_identity(written)
        if base is not None and base.tabular is not None
        else None
    )
    dims.tabular = (
        TabularInfo(columns=columns, identity_column=identity) if columns else None
    )
    workspace_object.dimensions = (
        dims if (dims.tabular or dims.spatial or dims.temporal) else None
    )


class BaseStorage:
    """Base class for Roots dataset storage backends.

    Subclasses implement ``persist_and_respond()`` for their format.
    ``empty_result()`` is shared via ``WorkspaceObject.empty_result()``.
    """

    source_name: str

    def __init__(self, source_name: str = "roots"):
        self.source_name = source_name

    def get_output_location(self, workspace_id: str, dataset_id: str) -> str:
        """Generate a canonical S3 URI for companion artifacts.

        Subclasses must override to provide a storage-specific path.
        """
        raise NotImplementedError

    def workspace_prefix(self, workspace_id: str) -> str | None:
        """The ``s3://`` prefix ``get_output_location`` writes a workspace under.

        ``None`` means no boundary can be computed; callers must fail closed.
        """
        return None

    @property
    def supports_incremental(self) -> bool:
        """Whether this backend supports incremental page-at-a-time writes."""
        return False

    @property
    def supports_continuation(self) -> bool:
        """Whether a later call can append to a dataset an earlier call wrote.

        A connector issues a continuation cursor only on a backend that can
        honour it; on one that cannot, a capped result is final.
        """
        return False

    async def open_continuation(
        self, workspace_id: str, dataset_id: str
    ) -> ContinuationState | None:
        """Read what an existing dataset holds, before appending to it.

        Also used after a write to measure the dataset against its limits.

        Args:
            workspace_id: Workspace isolation boundary.
            dataset_id: The dataset a continuation appends to.

        Returns:
            Its rows, bytes, snapshot and shape, or None if it does not exist.
        """
        raise NotImplementedError("Continuation not supported by this backend")

    async def rollback_continuation(
        self,
        workspace_id: str,
        dataset_id: str,
        snapshot_id: int | None,
        writer: str,
    ) -> bool:
        """Undo a failed continuation's appends, keeping what came before.

        Only the continuation's own appends are undone. If anything else was
        appended since it started (another replica serving the same cursor),
        the table is left as it is: the extra rows make the cursor stale, which
        is refused, whereas rolling back would delete rows another call has
        already reported as held.

        Args:
            workspace_id: Workspace isolation boundary.
            dataset_id: The dataset the continuation appended to.
            snapshot_id: The snapshot it started from.
            writer: The ``writer`` the continuation passed to ``append_page``.

        Returns:
            True if the table is back at ``snapshot_id``; False if it was left
            alone because another call appended to it.
        """
        raise NotImplementedError("Continuation not supported by this backend")

    async def read_arrow(self, location: str, *, workspace_id: str | None) -> pa.Table:
        """Read a dataset from storage as a raw Arrow table.

        Unlike ``read_dataset()`` which returns a GeoDataFrame, this returns
        the Arrow table directly — useful for non-spatial data (plans, etc.)
        that need Arrow for deserialization without the GeoDataFrame overhead.

        Args:
            location: S3 URI of the dataset.
            workspace_id: The caller's workspace, which owns ``location``.
                With scoped storage credentials on, the read signs with its
                read-only credentials.

        Returns:
            Arrow table with the dataset contents.
        """
        raise NotImplementedError

    async def read_dataset(
        self, location: str, *, workspace_id: str | None
    ) -> gpd.GeoDataFrame:
        """Read a dataset from storage as a GeoDataFrame.

        This is the universal read method that works regardless of the
        storage backend (Parquet or Iceberg). Subclasses implement the
        appropriate read strategy.

        Args:
            location: S3 URI of the dataset.
            workspace_id: The caller's workspace, which owns ``location``.
                With scoped storage credentials on, the read signs with its
                read-only credentials.

        Returns:
            GeoDataFrame with the dataset contents.
        """
        raise NotImplementedError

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
        """Write a GeoDataFrame and return a standard MCP response.

        ``identity_column`` is the producer-declared per-row identity;
        ``base_dimensions`` carries hints propagated from an input dataset
        (see ``fangorn.heartwood.models.propagate_dimensions``). ``transformation``
        labels how the call's input datasets became this output; Xylem infers
        the parents themselves from the call's arguments.

        ``row_cap`` is the bound the caller fetched under, whichever of its
        parameters that was, when it had one. A result landing exactly on it is
        a slice of a larger answer, so implementations append
        ``fangorn.roots.core.truncation.cap_notice`` to the summary rather than
        letting it read as complete. A caller with no bound passes nothing.
        """
        raise NotImplementedError

    async def persist(
        self,
        ctx: Context,
        table: pa.Table,
        workspace_object: WorkspaceObject,
        summary: str,
    ) -> list[TextContent]:
        """Write an Arrow table and return a standard MCP response.

        Unlike ``persist_and_respond()``, the caller builds the full
        ``WorkspaceObject`` (dimensions, annotations, provenance).
        Storage writes the data, fills ``location`` and ``size``,
        and returns ``workspace_object.to_mcp_response(summary)``.

        Args:
            ctx: MCP request context (for progress reporting).
            table: Arrow table to write.
            workspace_object: Pre-built workspace object — storage fills
                location and size after writing.
            summary: Human-readable summary for the MCP response.

        Returns:
            Two-part MCP response (summary + JSON metadata).
        """
        raise NotImplementedError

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
        """Stream binary content to storage as a BLOB and build the response.

        Unlike ``persist()`` (which hardcodes Parquet structure/mime/format),
        this seam writes an opaque byte stream and stamps
        ``structure=BLOB`` with the caller-supplied ``mime_type`` and no
        ``table_format``. The ``chunks`` iterator is the streaming contract:
        the backend never fully buffers the payload, so a 100-800 MB COG can
        be persisted from a memory-constrained pod.

        The caller builds the full ``WorkspaceObject`` (dimensions,
        annotations, provenance); storage writes the bytes and fills
        ``location`` and ``size`` (byte count).

        Args:
            ctx: MCP request context (for progress reporting).
            chunks: Async iterator yielding the object's bytes in order.
            workspace_object: Pre-built workspace object — storage fills
                location and size after writing.
            summary: Human-readable summary for the MCP response.
            mime_type: Content MIME type recorded on the object and used as
                the S3 ``ContentType``.
            max_bytes: Hard ceiling on the written byte count. Enforced against
                ``content_length`` up front (when provided) and again as bytes
                accumulate. A breach raises ``BlobTooLargeError`` and aborts
                any partial upload.
            content_length: The source's declared size, if known — used for a
                pre-flight cap check before a single byte is streamed.

        Returns:
            Two-part MCP response (summary + JSON metadata).

        Raises:
            BlobTooLargeError: If the content exceeds ``max_bytes``.
        """
        raise NotImplementedError

    def empty_result(
        self,
        workspace_id: str,
        tool_call_id: str,
        title: str,
        description: str,
        summary: str,
        source: str | None = None,
        query_extent: str | None = None,
        query_time_window: list[str] | None = None,
        query_timestamp: str | None = None,
    ) -> list[TextContent]:
        """Build a structured empty-result response with query provenance."""
        obj = WorkspaceObject.empty_result(
            id=tool_call_id,
            workspace_id=workspace_id,
            source=source or self.source_name,
            title=title,
            description=description,
            query_extent=query_extent,
            query_time_window=query_time_window,
            query_timestamp=query_timestamp or datetime.now(UTC).isoformat(),
        )
        return obj.to_mcp_response(summary)

    async def begin_incremental(
        self,
        workspace_id: str,
        dataset_id: str,
        schema_sample: pa.Table,
        crs: str = "EPSG:4326",
    ) -> None:
        """Start an incremental write session from the first page.

        Creates the backing table and writes the first batch of data.
        Subclasses that support incremental writes must override this.

        Args:
            workspace_id: Workspace isolation boundary.
            dataset_id: Unique dataset identifier (typically tool_call_id).
            schema_sample: First page as an Arrow table.
            crs: Coordinate reference system (stored as table metadata).
        """
        raise NotImplementedError("Incremental writes not supported by this backend")

    async def append_page(
        self,
        workspace_id: str,
        dataset_id: str,
        page: pa.Table,
        writer: str | None = None,
    ) -> int:
        """Append one page of results to an existing incremental session.

        Args:
            workspace_id: Workspace isolation boundary.
            dataset_id: Dataset identifier from begin_incremental().
            page: Page of data as an Arrow table.
            writer: Identifies the call making the append, so that call's
                rollback can tell its own appends from another call's.

        Returns:
            Number of rows appended.
        """
        raise NotImplementedError("Incremental writes not supported by this backend")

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
        columns: list[dict[str, str]] | None = None,
        geometry_column: str | None = None,
        query_extent: str | None = None,
        query_time_window: list[str] | None = None,
        query_timestamp: str | None = None,
        identity_column: str | None = None,
        base_dimensions: Dimensions | None = None,
        row_cap: int | None = None,
    ) -> list[TextContent]:
        """Finalize incremental write and build MCP response.

        Args:
            ctx: MCP request context.
            workspace_id: Workspace isolation boundary.
            dataset_id: Dataset identifier from begin_incremental().
            title: Human-readable dataset title.
            description: Dataset description.
            summary: Summary for the MCP response.
            total_rows: Total rows written across all pages.
            row_cap: The bound the caller fetched under, if it had one. As with
                ``persist_and_respond``, a total equal to it is reported as
                truncated — so this and that method are the only two places the
                notice is appended.
            crs: Coordinate reference system.
            source: Source identifier.
            extent: Bounding box [minLon, minLat, maxLon, maxLat].
            columns: Column schema metadata.
            geometry_column: Name of the geometry column.
            query_extent: Original query extent (WKT).
            query_time_window: Original temporal filter.
            query_timestamp: Timestamp of the query.
            identity_column: Producer-declared per-row identity column.
            base_dimensions: Hints propagated from an input dataset.

        Returns:
            MCP TextContent response with dataset metadata.
        """
        raise NotImplementedError("Incremental writes not supported by this backend")

    async def rollback_incremental(
        self,
        workspace_id: str,
        dataset_id: str,
    ) -> None:
        """Clean up a partial incremental write on error.

        Called when pagination fails mid-stream to remove orphaned tables.
        Default is a no-op; Iceberg backend drops the partial table.

        Args:
            workspace_id: Workspace isolation boundary.
            dataset_id: Dataset identifier from begin_incremental().
        """
        pass
