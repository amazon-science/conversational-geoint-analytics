"""Workspace object catalogue service.

Central authority for workspace object lifecycle — creation, resolution,
persistence, lineage tracking, and state transitions. Consolidates object CRUD and
the object lifecycle methods from GatewayService into a single composable
application service.

All consumers (gateway invocation, REST routes, MCP tools, scheduled execution)
use this service for object operations.
"""

from __future__ import annotations

import asyncio
from typing import Any

from pydantic import BaseModel, Field

from fangorn.heartwood.duckdb import (
    CTEQueryService,
    DuckDBResultTypes,
    sql_quote_identifier,
)
from fangorn.heartwood.enums import (
    DatasetStatus,
    DataStructure,
    FillPattern,
    TableFormat,
)
from fangorn.heartwood.iceberg import IcebergTableNaming
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models import (
    DatasetStatusUpdate,
    ToolCall,
    ToolCallMeta,
    WorkspaceObject,
    WorkspaceRef,
)
from fangorn.heartwood.models.annotation import Annotation, AnnotationPatch
from fangorn.heartwood.models.dimensions import DimensionInfo, Dimensions, TemporalInfo
from fangorn.xylem.domain.exceptions import (
    DatasetColumnsMissingException,
    ObjectLocationDeniedException,
    ObjectNotPendingException,
    ObjectOverwriteDeniedException,
)
from fangorn.xylem.domain.interfaces import (
    CatalogReader,
    ObjectHandler,
    OverwriteCheck,
    WorkspaceMetadataStore,
)
from fangorn.xylem.domain.models import ALLOWED_OBJECT_TYPES, WorkspaceObjectMeta
from fangorn.xylem.domain.objects import DatasetObject, DatasetObjectFactory
from fangorn.xylem.domain.services.catalog_hydration import CatalogHydrationService
from fangorn.xylem.domain.services.location_validation import workspace_read_expr
from fangorn.xylem.utils.pagination import KeysetKey


class DatasetGCResult(BaseModel, frozen=True):
    """Outcome of a stale-dataset GC sweep (typed result across the boundary)."""

    candidates: int = Field(description="Stale datasets found for this sweep")
    deleted: int = Field(description="Datasets deleted (metadata + S3 blob)")
    failed: int = Field(description="Datasets that could not be deleted")


class ObjectCatalogueService:
    """Workspace object lifecycle service.

    Single authority for object creation, resolution, persistence, lineage,
    and state transitions. Used by InvocationService (atomicity contract),
    REST routes, MCP tools, and any future consumer.
    """

    def __init__(
        self,
        handler: ObjectHandler,
        metadata_store: WorkspaceMetadataStore,
        query_service: CTEQueryService | None = None,
        catalog_hydration: CatalogHydrationService | None = None,
        catalog_reader: CatalogReader | None = None,
    ):
        """Initialize the catalogue service.

        Args:
            handler: Object storage handler (S3)
            metadata_store: Metadata storage backend (PostgreSQL)
            query_service: Query service for SQL operations. Required by the
                methods that read data (schema previews, keyed row reads);
                there is no unconfigured fallback pool.
            catalog_hydration: Iceberg catalog hydration (optional)
            catalog_reader: Iceberg catalog for dimension writes (optional)
        """
        self.handler = handler
        self.metadata = metadata_store
        self._query_service = query_service
        self._catalog_hydration = catalog_hydration or CatalogHydrationService(None)
        self._catalog_reader = catalog_reader

    @property
    def query_service(self) -> CTEQueryService:
        """The injected query service.

        Raises:
            RuntimeError: If none was injected. A pool built here would skip
                the configured S3 endpoint and storage credentials.
        """
        if self._query_service is None:
            raise RuntimeError("ObjectCatalogueService has no query_service")
        return self._query_service

    # ------------------------------------------------------------------
    # Object CRUD
    # ------------------------------------------------------------------

    async def list(
        self,
        workspace_id: str,
        *,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[WorkspaceObjectMeta]:
        """List datasets in a workspace, newest first.

        Expired/EMPTY datasets are filtered in SQL (include_hidden=False), and
        limit/offset paginate in SQL — so a large workspace no longer fetches
        and deserializes every row.
        """
        return await self.metadata.list_datasets(
            workspace_id, limit=limit, offset=offset
        )

    async def list_keyset(
        self,
        workspace_id: str,
        *,
        limit: int,
        after: KeysetKey | None = None,
        source: str | None = None,
        structure: str | None = None,
    ) -> tuple[list[WorkspaceObjectMeta], KeysetKey | None]:
        """One keyset page of a workspace's datasets, newest first."""
        return await self.metadata.list_datasets_keyset(
            [workspace_id],
            limit=limit,
            after=after,
            source=source,
            structure=structure,
        )

    async def count(self, workspace_id: str) -> int:
        """Total visible datasets in a workspace.

        Lets callers report a pagination total without fetching rows.
        """
        return await self.metadata.count_datasets([workspace_id])

    async def get_meta_hydrated(
        self,
        workspace_id: str,
        dataset_id: str,
    ) -> WorkspaceObjectMeta | None:
        """Get metadata with Iceberg hydration."""
        meta = await self.get_meta(workspace_id, dataset_id)
        if meta is None:
            return None
        return await self._catalog_hydration.hydrate(meta)

    async def get_streaming_schemas(
        self,
        datasets: list[WorkspaceObjectMeta],
    ) -> dict[str, list[str]]:
        """Get streaming schemas for the given datasets.

        Accepts datasets already fetched by the caller (e.g. via
        ``list``) instead of re-listing. This avoids a redundant
        query and closes a bug where callers passed a dataset *list* into the
        old ``workspace_id`` string parameter, which reached a scalar SQL bind
        and failed with "expected str, got list" whenever a workspace had
        datasets to describe.
        """
        candidates = [
            ds
            for ds in datasets
            if ds.fill_pattern == FillPattern.STREAMING
            and ds.is_queryable
            and ds.location
        ]
        if not candidates:
            return {}

        sem = asyncio.Semaphore(5)

        async def _fetch_one(
            ds: WorkspaceObjectMeta,
        ) -> tuple[str, list[str]] | None:
            async with sem:
                try:
                    rp = workspace_read_expr(
                        ds,
                        expected_bucket=self.handler.bucket,
                        data_prefix=self.handler.prefix,
                    )
                    df = await self.query_service.pool.query(
                        f"DESCRIBE SELECT * FROM {rp}",  # nosec B608 -- rp from workspace_read_expr (scope-checked, sql_quote()d)
                        workspace_id=ds.workspace_id,
                    )
                    if hasattr(df, "iterrows"):
                        cols = [
                            str(row.get("column_name", "")) for _, row in df.iterrows()
                        ]
                        return ds.id, cols
                except ObjectLocationDeniedException as e:
                    logger.warning(f"Refused schema preview for {ds.id}: {e}")
                except Exception as e:
                    # Best-effort preview: a failure (including a refused
                    # credential) omits this dataset's columns, never the list.
                    logger.warning(
                        "Could not fetch schema preview",
                        dataset_id=ds.id,
                        error_type=type(e).__name__,
                    )
            return None

        try:
            results = await asyncio.wait_for(
                asyncio.gather(*(_fetch_one(ds) for ds in candidates)),
                timeout=10.0,
            )
        except TimeoutError:
            logger.warning(
                "Streaming schema fetch timed out after "
                f"10s ({len(candidates)} datasets)"
            )
            return {}

        return {ds_id: cols for r in results if r is not None for ds_id, cols in [r]}

    async def read_rows_by_key(
        self,
        meta: WorkspaceObjectMeta,
        *,
        key_column: str,
        keys: list[str],
        columns: list[str],
        required: frozenset[str] = frozenset(),
    ) -> list[dict[str, Any]]:
        """Read the rows of a tabular object whose ``key_column`` is in ``keys``.

        The scope-checked point lookup: the read expression comes from
        ``workspace_read_expr`` (so a stored location outside the owning
        workspace is refused), the object's columns are described first, and
        only identifiers from ``columns`` that exist are selected, quoted. The
        keys are bound as a parameter, never spliced into the SQL.

        Args:
            meta: The object to read (already access-checked by the caller)
            key_column: Column the keys match; must exist
            keys: Key values to look up
            columns: Columns to return; those the object lacks are omitted
            required: Columns that must exist, or the read is refused

        Returns:
            One dict per matching row, keyed by column name. Order is the
            object's, not ``keys``'; absent keys simply have no row.

        Raises:
            ObjectLocationDeniedException: If the stored location escapes the
                owning workspace's namespace.
            DatasetColumnsMissingException: If ``key_column`` or any of
                ``required`` is not a column of the object.
        """
        read_expr = workspace_read_expr(
            meta,
            expected_bucket=self.handler.bucket,
            data_prefix=self.handler.prefix,
        )
        pool = self.query_service.pool
        described = await pool.query(
            f"DESCRIBE SELECT * FROM {read_expr}",  # nosec B608 -- read_expr from workspace_read_expr (scope-checked, sql_quote()d)
            workspace_id=meta.workspace_id,
        )
        present = set(described["column_name"])
        missing = ({key_column} | required) - present
        if missing:
            raise DatasetColumnsMissingException(meta.id, sorted(missing))

        selected = [c for c in dict.fromkeys([key_column, *columns]) if c in present]
        projection = ", ".join(sql_quote_identifier(c) for c in selected)
        rows = await pool.query(
            f"SELECT {projection} FROM {read_expr} "  # nosec B608 -- identifiers quoted by sql_quote_identifier, read_expr from workspace_read_expr
            f"WHERE {sql_quote_identifier(key_column)} IN (SELECT UNNEST($keys))",
            params={"keys": keys},
            result_type=DuckDBResultTypes.ITEMS,
            workspace_id=meta.workspace_id,
        )
        return [dict(zip(selected, values)) for values in rows]

    async def describe(self, workspace_id: str, *, limit: int = 50) -> str:
        """Describe the most recent datasets in a workspace.

        Bounded to `limit`: this concatenates each dataset's info into a
        single string, so on a large workspace an unbounded version is both a
        latency hit and an agent-context/token blowup. Returns the newest
        `limit` with an "N of M" indicator when truncated.
        """
        total = await self.count(workspace_id)
        datasets = await self.list(workspace_id, limit=limit)
        logger.trace(f"Describing {len(datasets)} of {total} datasets")
        parts = [f"<dataset>\n\t{ds.info}\n</dataset>" for ds in datasets]
        description = "\n\n".join(parts)
        if total > len(datasets):
            description += (
                f"\n\n<note>Showing {len(datasets)} most recent of {total} "
                f"datasets. Use ListWorkspaceDatasets with pagination to see "
                f"more.</note>"
            )
        return description.strip()

    async def get_meta(
        self, workspace_id: str, dataset_id: str
    ) -> WorkspaceObjectMeta | None:
        """Get metadata for a single dataset."""
        return await self.metadata.get_dataset(workspace_id, dataset_id)

    async def put(
        self,
        workspace_id: str,
        dataset_id: str,
        source: str,
        data: ALLOWED_OBJECT_TYPES,
        tool_call: ToolCall | None = None,
        title: str | None = None,
        description: str | None = None,
        table_format: TableFormat = TableFormat.PARQUET,
        **kwargs,
    ) -> DatasetObject:
        """Store a dataset in the workspace."""
        if isinstance(data, (str, bytes)):
            structure = DataStructure.UNSTRUCTURED
        else:
            structure = DataStructure.STRUCTURED

        logger.trace(
            f"Detected structure: {structure.value}",
            dataset_id=dataset_id,
            workspace_id=workspace_id,
        )

        meta = WorkspaceObjectMeta(
            id=dataset_id,
            workspace_id=workspace_id,
            source=source,
            structure=structure,
            table_format=table_format,
            tool_call=tool_call,
            title=title,
            description=description,
            **kwargs,
        )
        logger.trace(f"Metadata created for {meta}")

        obj: DatasetObject = DatasetObjectFactory.create(data, meta=meta)
        logger.trace(
            "Dataset created",
            dataset_id=dataset_id,
            workspace_id=workspace_id,
        )

        if obj.empty:
            logger.trace(
                "Dataset is empty, not storing",
                dataset_id=dataset_id,
                workspace_id=workspace_id,
            )
            return obj

        logger.trace(
            "Storing Dataset",
            dataset_id=dataset_id,
            workspace_id=workspace_id,
            structure=structure.value,
        )
        await self.handler.put(obj)
        logger.trace(
            "Dataset Stored",
            dataset_id=dataset_id,
            workspace_id=workspace_id,
            location=obj.meta.location,
        )

        obj.meta.status = DatasetStatus.COMPLETE
        obj.meta.progress = 1.0

        logger.trace(
            "Storing metadata",
            dataset_id=dataset_id,
            workspace_id=workspace_id,
        )
        await self.metadata.put_dataset(workspace_id, obj.meta)
        logger.trace(
            "Metadata stored",
            dataset_id=dataset_id,
            workspace_id=workspace_id,
        )

        return obj

    async def get(
        self,
        workspace_id: str,
        dataset_id: str,
    ) -> DatasetObject | None:
        """Get a dataset object (metadata + data)."""
        meta = await self.get_meta(workspace_id, dataset_id)

        if not meta:
            logger.warning(
                "Dataset metadata not found",
                dataset_id=dataset_id,
                workspace_id=workspace_id,
            )
            return None

        if meta.data_expired:
            logger.info(
                "Dataset expired",
                dataset_id=dataset_id,
                workspace_id=workspace_id,
            )
            return None

        logger.trace(
            "Getting dataset object",
            dataset_id=dataset_id,
            workspace_id=workspace_id,
            structure=meta.structure.value,
        )
        ds_object: ALLOWED_OBJECT_TYPES | None = await self.handler.get(dataset=meta)

        if ds_object is None:
            logger.warning(
                "Dataset object not found. Setting expired.",
                dataset_id=dataset_id,
                workspace_id=workspace_id,
            )
            await self.set_expired(workspace_id, dataset_id)
            return None

        return DatasetObjectFactory.create(data=ds_object, meta=meta)

    async def exists(self, workspace_id: str, dataset_id: str) -> bool:
        """Check if a dataset exists."""
        meta = await self.get_meta(workspace_id, dataset_id)
        if not meta:
            return False
        return await self.handler.exists(meta)

    async def delete(self, workspace_id: str, dataset_id: str) -> bool:
        """Delete a dataset: its stored object, then its metadata row.

        Lineage is cleaned by the database, not here: ``dataset_lineage`` and
        ``dataset_reads`` reference ``dataset_metadata`` with ``ON DELETE
        CASCADE`` (``20261026001402``), so removing the row drops every edge and
        read that names this dataset — in any workspace that drew on it — in the
        same statement. ``tool_invocations`` is deliberately kept: it is the
        execution audit record, and a call happened whether or not what it
        produced still exists.

        Args:
            workspace_id: Workspace holding the dataset.
            dataset_id: Dataset to delete.

        Returns:
            True when both the object and the metadata row were deleted.
        """
        meta = await self.get_meta(workspace_id, dataset_id)
        if not meta:
            logger.warning(
                "Dataset to delete not found",
                dataset_id=dataset_id,
                workspace_id=workspace_id,
            )
            return False

        deleted_object = False
        try:
            await self.handler.delete(dataset=meta)
            deleted_object = True
        except Exception as e:
            logger.warning(
                f"Unable to delete dataset object. Error: {e}",
                workspace_id=workspace_id,
                dataset_id=dataset_id,
            )

        deleted_meta = False
        if deleted_object:
            try:
                deleted_meta = await self.metadata.delete_dataset(
                    workspace_id, dataset_id
                )
            except Exception as e:
                logger.warning(
                    f"Unable to delete dataset metadata. Error: {e}",
                    dataset_id=dataset_id,
                    workspace_id=workspace_id,
                )

        return deleted_object and deleted_meta

    async def set_expired(
        self, workspace_id: str, dataset_id: str, reason: str = ""
    ) -> WorkspaceObjectMeta | None:
        """Mark a dataset as expired atomically.

        Returns:
            The updated metadata, or ``None`` if the dataset does not exist.
        """

        async def _expire(meta: WorkspaceObjectMeta) -> WorkspaceObjectMeta:
            meta.data_expired = True
            return meta

        return await self.metadata.atomic_update(workspace_id, dataset_id, _expire)

    async def is_expired(self, workspace_id: str, dataset_id: str) -> bool:
        """Check if a dataset is expired."""
        meta = await self.get_meta(workspace_id, dataset_id)
        return meta.data_expired if meta else False

    async def gc_stale_datasets(
        self, older_than_days: int, limit: int = 1000
    ) -> DatasetGCResult:
        """Delete tool-result datasets older than a cutoff, S3 blob included.

        Tool executions persist a ``dataset_metadata`` row (and S3 parquet blob)
        for every output — Aspen plans, ESRI/OGC fetches, SQL results — but no
        consumer owns them, so they accumulate without bound. This
        sweep reaps the old ones through the normal ``delete()`` path so the S3
        object is removed too; a raw ``DELETE FROM dataset_metadata`` (as the CI
        cleanup does) would leave the S3 blob orphaned.

        Args:
            older_than_days: Delete datasets created strictly before this cutoff.
            limit: Max datasets to delete in one sweep (keeps a run bounded).

        Returns:
            A ``DatasetGCResult`` with candidate/deleted/failed counts.
        """
        pairs = await self.metadata.list_stale_dataset_ids(
            older_than_days=older_than_days, limit=limit
        )
        deleted = 0
        failed = 0
        for workspace_id, dataset_id in pairs:
            try:
                if await self.delete(workspace_id, dataset_id):
                    deleted += 1
                else:
                    failed += 1
            except Exception as e:  # noqa: BLE001 — best-effort sweep, keep going
                failed += 1
                logger.warning(
                    f"GC failed to delete dataset {dataset_id}: {e}",
                    workspace_id=workspace_id,
                    dataset_id=dataset_id,
                )
        logger.info(
            f"Dataset GC swept datasets older than {older_than_days}d: "
            f"{deleted} deleted, {failed} failed of {len(pairs)} candidates"
        )
        return DatasetGCResult(candidates=len(pairs), deleted=deleted, failed=failed)

    async def put_document(
        self,
        workspace_id: str,
        document_id: str,
        source: str,
        content: str,
        title: str = "",
        description: str = "",
        mime_type: str | None = None,
        language: str | None = None,
        parent_dataset_ids: list[str] | None = None,
        execution_id: str | None = None,
        version: int = 1,
    ) -> WorkspaceObjectMeta:
        """Store a document (unstructured content)."""
        from fangorn.xylem.domain.objects import DocumentObject  # noqa: PLC0415

        meta = WorkspaceObjectMeta(
            id=document_id,
            workspace_id=workspace_id,
            source=source,
            structure=DataStructure.UNSTRUCTURED,
            title=title,
            description=description,
            mime_type=mime_type,
            language=language,
            parent_dataset_ids=parent_dataset_ids or [],
            execution_id=execution_id,
            status=DatasetStatus.COMPLETE,
            progress=1.0,
        )

        obj = DocumentObject(data=content, meta=meta)
        meta.size = len(obj.write())

        await self.handler.put(obj)
        meta.location = self.handler.get_location(meta)
        await self.metadata.put_dataset(workspace_id, meta)

        logger.info(
            "Stored document",
            document_id=document_id,
            workspace_id=workspace_id,
            mime_type=mime_type,
        )

        return meta

    async def get_document_content(
        self, workspace_id: str, document_id: str
    ) -> str | None:
        """Get UTF-8 text content for an UNSTRUCTURED object.

        BLOB objects are deliberately excluded: they are opaque binary
        (imagery, archives) with no meaningful UTF-8 decoding — decoding a
        GeoTIFF here raised ``UnicodeDecodeError`` as an unhandled 500, and
        there is no viewer for binary content anyway. Routes serving BLOBs
        should return 415 (see the REST layer) rather than call this. Returns
        None for a missing object or one whose structure is not UNSTRUCTURED.
        """
        meta = await self.get_meta(workspace_id, document_id)
        if not meta or meta.structure != DataStructure.UNSTRUCTURED:
            return None

        raw = await self.handler.get_raw(meta)
        if raw is None:
            return None
        return raw.decode("utf-8")

    async def register_external(
        self,
        workspace_id: str,
        dataset_id: str,
        source: str,
        location: str,
        table_format: TableFormat,
        structure: DataStructure = DataStructure.STRUCTURED,
        title: str | None = None,
        description: str | None = None,
        size: int | None = None,
        fill_pattern: FillPattern = FillPattern.SNAPSHOT,
        dimensions: Dimensions | None = None,
        annotations: list[Annotation] | None = None,
    ) -> WorkspaceObjectMeta:
        """Register an external dataset (already in S3).

        Column schema and identity travel inside ``dimensions.tabular`` —
        callers with a bare column list build a ``TabularInfo`` first.
        """
        if fill_pattern == FillPattern.STREAMING:
            initial_status = DatasetStatus.COLLECTING
        else:
            initial_status = DatasetStatus.COMPLETE

        meta = WorkspaceObjectMeta(
            id=dataset_id,
            workspace_id=workspace_id,
            source=source,
            structure=structure,
            table_format=table_format,
            title=title or f"{source}_{dataset_id[:8]}",
            description=description,
            status=initial_status,
            progress=1.0,
            location=location,
            size=size,
            fill_pattern=fill_pattern,
            dimensions=dimensions,
            annotations=annotations,
        )

        await self.metadata.put_dataset(workspace_id, meta)

        logger.info(
            "Registered external dataset",
            dataset_id=dataset_id,
            workspace_id=workspace_id,
            source=source,
            location=location,
            table_format=table_format.value,
        )

        return meta

    @staticmethod
    def _meta_from_object(
        obj: WorkspaceObject,
        workspace_id: str,
        *,
        status: DatasetStatus,
        tool_call: ToolCall | None = None,
        tool_call_meta: ToolCallMeta | None = None,
        parent_dataset_ids: list[str] | None = None,
    ) -> WorkspaceObjectMeta:
        """Map a producer's WorkspaceObject to its catalogue entry.

        The single mapping behind every door into the catalogue —
        ``register_output`` and ``create_pending`` both call it, overriding
        only ``status`` — so an object's catalogued shape cannot depend on
        which one it came through. A field added to WorkspaceObject is mapped
        here, once, or by neither.

        Iceberg tables persist only structural dimension hints: the tabular
        axis is whole (both fields are hints — never partial at rest), its
        columns refresh from the live catalog on detail reads, and dense
        spatial/temporal values (extent, time_range) hydrate from Iceberg. Their
        size is the live catalog's to report, so none is stored. Everything
        else persists its dimensions and size whole: the row is the only record.

        Args:
            obj: The producer's declaration or output
            workspace_id: The workspace the object is catalogued in
            status: The lifecycle state to record; progress follows from it
            tool_call: Invocation context, when a tool call produced this
            tool_call_meta: Execution and agent context from the gateway
            parent_dataset_ids: Lineage override; defaults to the object's own
                provenance

        Returns:
            The catalogue entry, not yet persisted.
        """
        if obj.table_format == TableFormat.ICEBERG:
            dims = obj.dimensions.to_hints() if obj.dimensions else None
            persisted_size = 0
        else:
            dims = obj.dimensions
            persisted_size = obj.size

        return WorkspaceObjectMeta(
            id=obj.id,
            workspace_id=workspace_id,
            source=obj.provenance.source,
            title=obj.title,
            description=obj.description,
            structure=obj.structure,
            table_format=obj.table_format,
            mime_type=obj.mime_type,
            language=obj.language,
            fill_pattern=obj.fill_pattern,
            status=status,
            progress=0.0 if status == DatasetStatus.PENDING else 1.0,
            location=obj.location or None,
            size=persisted_size,
            current_count=persisted_size,
            dimensions=dims,
            annotations=obj.annotations,
            parent_dataset_ids=parent_dataset_ids or obj.provenance.parent_ids,
            execution_id=(
                (tool_call_meta.execution_id if tool_call_meta else None)
                or obj.provenance.execution_id
            ),
            agent_id=tool_call_meta.agent_id if tool_call_meta else None,
            transformation=obj.provenance.transformation,
            query_timestamp=obj.provenance.query_timestamp,
            tool_call=tool_call,
        )

    async def ensure_may_overwrite(
        self,
        workspace_id: str,
        dataset_id: str,
        may_overwrite: OverwriteCheck | None,
    ) -> None:
        """Refuse to let a caller without write replace a catalogued object.

        A new id needs no grant; an existing one needs the caller's write
        grant, which only the API layer can check.

        Args:
            workspace_id: The workspace the id would be written in
            dataset_id: The id about to be written
            may_overwrite: Whether the caller may write the existing object
                with the given id. ``None`` refuses every overwrite.

        Raises:
            ObjectOverwriteDeniedException: If the id is already catalogued in
                the workspace and ``may_overwrite`` does not allow it.
        """
        if await self.metadata.get_dataset(workspace_id, dataset_id) is not None and (
            may_overwrite is None or not await may_overwrite(dataset_id)
        ):
            raise ObjectOverwriteDeniedException(
                f"No write grant to replace existing object {dataset_id}",
                {"dataset_id": dataset_id, "workspace_id": workspace_id},
            )

    async def register_output(
        self,
        workspace_object: WorkspaceObject,
        workspace_id: str,
        tool_call_meta: ToolCallMeta | None = None,
        parent_dataset_ids: list[str] | None = None,
        may_overwrite: OverwriteCheck | None = None,
    ) -> WorkspaceObjectMeta:
        """Register a WorkspaceObject output from a roots server.

        The write is an upsert, so an output reusing a catalogued id replaces
        that row; ``ensure_may_overwrite`` gates it. The check and the upsert
        are not atomic: two registrations of the same *new* id racing each
        other both skip the grant. Output ids come from the caller's
        ``tool_call_id``, so that race is open only to a caller who already
        knows another call's in-flight id.

        Args:
            workspace_object: The output the roots server wrote
            workspace_id: The workspace to register it in
            tool_call_meta: Execution and agent context from the gateway
            parent_dataset_ids: Lineage override
            may_overwrite: Whether the caller may write the existing object
                with the given id. ``None`` refuses every overwrite.

        Raises:
            ObjectOverwriteDeniedException: If the id is already catalogued in
                the workspace and ``may_overwrite`` does not allow it.
        """
        ws = workspace_id or workspace_object.workspace_id

        await self.ensure_may_overwrite(ws, workspace_object.id, may_overwrite)

        if workspace_object.status and workspace_object.status != DatasetStatus.PENDING:
            status = workspace_object.status
        elif workspace_object.size == 0 or not workspace_object.location:
            status = DatasetStatus.EMPTY
        else:
            status = DatasetStatus.COMPLETE

        meta = self._meta_from_object(
            workspace_object,
            ws,
            status=status,
            tool_call_meta=tool_call_meta,
            parent_dataset_ids=parent_dataset_ids,
        )

        await self.metadata.put_dataset(ws, meta)

        logger.debug(
            "Registered worker output",
            dataset_id=workspace_object.id,
            title=workspace_object.title,
            status=status.value,
            table_format=(
                workspace_object.table_format.value
                if workspace_object.table_format
                else "none"
            ),
            location=workspace_object.location or "(empty)",
            size=workspace_object.size,
            workspace_id=ws,
        )

        return meta

    async def create_pending(
        self,
        workspace_id: str,
        declaration: WorkspaceObject,
        tool_call: ToolCall | None = None,
    ) -> WorkspaceObjectMeta:
        """Open a PENDING object from a producer's declaration.

        The "open" half of the object lifecycle, paired with ``complete`` /
        ``fail``. Every producer declares what it is about to write as a
        ``WorkspaceObject`` — the same type ``register_output`` takes when a
        producer has already written its bytes — so the shape of a catalogued
        object does not depend on which door it came in through.

        Takes the declared ``structure``, ``mime_type`` and ``table_format``; it
        never imposes a shape. An object catalogued under a shape it does not
        have — a BLOB recorded as an Iceberg table — is read wrongly by every
        consumer that branches on the format.

        Resolves and stores ``location`` when the declaration leaves it empty,
        so the key is derived once, by the layer that owns storage, and is on
        the row from the moment it exists. A producer that already knows where
        its bytes will land keeps its own.

        Args:
            workspace_id: The workspace to create the object in
            declaration: What the producer is about to write
            tool_call: Invocation context, when a tool call produced this

        Returns:
            The stored PENDING metadata, with ``location`` resolved.
        """
        meta = self._meta_from_object(
            declaration,
            workspace_id,
            status=DatasetStatus.PENDING,
            tool_call=tool_call,
        )
        if not meta.location:
            meta.location = self.handler.get_location(meta)

        await self.metadata.put_dataset(workspace_id, meta)

        logger.info(
            "Created pending dataset",
            dataset_id=meta.id,
            workspace_id=workspace_id,
            source=meta.source,
            structure=meta.structure.value,
            location=meta.location,
        )

        return meta

    def ref_for(self, meta: WorkspaceObjectMeta) -> WorkspaceRef:
        """Project the consumer view of a catalogued object.

        Delegates to ``WorkspaceRef.from_metadata`` so there is exactly one
        derivation of a ref in the platform. Notably it passes ``title`` and
        lets that classmethod derive the table name: ``DatasetMetadata``'s own
        ``table_name`` is a *different* derivation (PascalCase), so forwarding
        it would hand clients a different name for the same object than the
        MCP and gateway paths do.
        """
        return WorkspaceRef.from_metadata(
            dataset_id=meta.id,
            structure=meta.structure,
            mime_type=meta.mime_type or "application/octet-stream",
            table_format=meta.table_format,
            title=meta.title,
            dimensions=meta.dimensions,
            annotations=meta.annotations,
            parent_dataset_ids=meta.parent_dataset_ids,
            size=meta.size,
        )

    async def update_status(
        self,
        workspace_id: str,
        dataset_id: str,
        update: DatasetStatusUpdate,
    ) -> WorkspaceObjectMeta | None:
        """Update dataset status (progress notifications).

        Returns:
            The updated metadata, or ``None`` if the dataset does not exist.
        """
        result = await self.metadata.update_status(workspace_id, dataset_id, update)

        if result:
            logger.info(
                "Updated dataset status",
                dataset_id=dataset_id,
                workspace_id=workspace_id,
                status=update.status.value,
                progress=update.progress,
            )
        return result

    async def update_annotations(
        self,
        workspace_id: str,
        dataset_id: str,
        annotations: list[Annotation],
    ) -> WorkspaceObjectMeta:
        """Replace dataset annotations (full list)."""
        result = await self.metadata.update_annotations(
            workspace_id, dataset_id, annotations
        )
        if result:
            logger.info(
                "Updated annotations",
                dataset_id=dataset_id,
                workspace_id=workspace_id,
                count=len(annotations),
            )
        return result

    async def merge_annotations(
        self,
        workspace_id: str,
        dataset_id: str,
        patches: list[AnnotationPatch],
    ) -> WorkspaceObjectMeta | None:
        """Atomically merge annotation patches (upsert/delete) into a dataset."""
        result = await self.metadata.merge_annotations(
            workspace_id, dataset_id, patches
        )
        if result:
            logger.info(
                "Merged annotations",
                dataset_id=dataset_id,
                workspace_id=workspace_id,
                ops=len(patches),
            )
        return result

    async def update_dimensions(
        self,
        workspace_id: str,
        dataset_id: str,
        dimensions: Dimensions,
    ) -> WorkspaceObjectMeta:
        """Update dataset dimensions atomically.

        For Iceberg datasets, hydrates dimensions from the catalog before
        patching so the patch base is catalog truth (not stale JSONB cache).
        The lock is held only across the pure-compute patch + write, not the
        catalog read.
        """
        # Hydrate outside the lock — catalog read is I/O we don't want to
        # hold a row lock across.
        hydrated_dims = await self._hydrate_dimensions(workspace_id, dataset_id)

        async def _apply_patch(meta: WorkspaceObjectMeta) -> WorkspaceObjectMeta:
            current_dims = (
                hydrated_dims if hydrated_dims is not None else meta.dimensions
            )
            if not current_dims:
                raise ValueError(f"Dataset {dataset_id} has no dimensions to patch")

            merged_data = current_dims.model_dump()
            for axis_name in Dimensions.model_fields:
                patch_axis = getattr(dimensions, axis_name)
                if patch_axis is None:
                    continue
                current_axis = getattr(current_dims, axis_name)
                if current_axis is None:
                    current_axis = _declarable_axis(axis_name, patch_axis, dataset_id)
                result_axis = current_axis.apply_mutable_patch(patch_axis)
                merged_data[axis_name] = result_axis.model_dump()

            merged = Dimensions(**merged_data)
            _require_timestamp_column_in_schema(merged, dimensions, dataset_id)
            meta.dimensions = merged
            return meta

        meta = await self.metadata.atomic_update(workspace_id, dataset_id, _apply_patch)
        if not meta:
            return None

        updated_dims = meta.dimensions

        if (
            meta.table_format == TableFormat.ICEBERG
            and self._catalog_reader
            and meta.source
        ):
            table_id = IcebergTableNaming.table_id(
                workspace_id, meta.source, dataset_id
            )
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(
                None,
                self._catalog_reader.update_dimensions,
                table_id,
                updated_dims,
            )

        logger.info(
            "Updated dimensions",
            dataset_id=dataset_id,
            workspace_id=workspace_id,
            axes=[
                a for a in Dimensions.model_fields if getattr(dimensions, a) is not None
            ],
        )
        return meta

    async def _hydrate_dimensions(
        self, workspace_id: str, dataset_id: str
    ) -> Dimensions | None:
        """Fetch live catalog dimensions for Iceberg datasets, or None."""
        meta = await self.metadata.get_dataset(workspace_id, dataset_id)
        if meta is None:
            return None
        if getattr(meta, "table_format", None) != TableFormat.ICEBERG:
            return None
        if meta.status != DatasetStatus.COMPLETE:
            return None
        if not self._catalog_reader or not meta.source:
            return None

        hydrated = await self._catalog_hydration.hydrate(meta)
        return hydrated.dimensions

    async def complete(
        self,
        workspace_id: str,
        dataset_id: str,
        *,
        size: int | None = None,
        location: str | None = None,
        require_pending: bool = False,
    ) -> WorkspaceObjectMeta | None:
        """Close an object: mark it COMPLETE, optionally recording what landed.

        Args:
            workspace_id: The workspace identifier
            dataset_id: The object identifier
            size: Row count or byte size to record. Pass the value storage
                reports rather than a producer's claim about it.
            location: Storage location to record, when it was not known at open
                time.
            require_pending: Refuse unless the object is still PENDING. Off by
                default so a producer re-reporting completion stays idempotent;
                on for a caller that must know it is the one making the
                transition.

        Returns:
            The updated metadata, or None if the object does not exist.

        Raises:
            ObjectNotPendingException: ``require_pending`` and the object had
                already left PENDING. The row is not modified.
        """
        update = DatasetStatusUpdate(
            status=DatasetStatus.COMPLETE,
            progress=1.0,
            progress_message="Complete",
            size=size,
            location=location,
        )

        async def _close(meta: WorkspaceObjectMeta) -> WorkspaceObjectMeta:
            # Raising rolls the transaction back, so an object that left
            # PENDING between a caller's read and this lock is untouched.
            if require_pending and meta.status != DatasetStatus.PENDING:
                raise ObjectNotPendingException(
                    f"Object '{dataset_id}' is {meta.status.value}, not pending"
                )
            return meta.apply_status_update(update)

        result = await self.metadata.atomic_update(workspace_id, dataset_id, _close)
        if result is None:
            logger.warning(
                "Object not found for completion",
                dataset_id=dataset_id,
                workspace_id=workspace_id,
            )
        return result

    async def expire_pending(
        self,
        workspace_id: str,
        dataset_id: str,
    ) -> bool:
        """Move a still-PENDING object to EXPIRED, leaving any other state alone.

        The guarded counterpart to ``set_expired``, which flags ``data_expired``
        on an object whose bytes have gone. Here the object never got its bytes,
        so PENDING is itself the terminal condition being closed out.

        Returns:
            True if this call made the transition, False if the object was gone
            or had already left PENDING.
        """

        async def _expire(meta: WorkspaceObjectMeta) -> WorkspaceObjectMeta:
            if meta.status != DatasetStatus.PENDING:
                raise ObjectNotPendingException(
                    f"Object '{dataset_id}' is {meta.status.value}, not pending"
                )
            meta.status = DatasetStatus.EXPIRED
            meta.data_expired = True
            return meta

        try:
            result = await self.metadata.atomic_update(
                workspace_id, dataset_id, _expire
            )
        except ObjectNotPendingException:
            return False
        return result is not None

    async def fail(
        self,
        workspace_id: str,
        dataset_id: str,
        error: str | None = None,
    ) -> None:
        """Mark a dataset as FAILED."""
        update = DatasetStatusUpdate(
            status=DatasetStatus.FAILED,
            error_message=error,
        )
        await self.update_status(workspace_id, dataset_id, update)


def _declarable_axis(
    axis_name: str, patch_axis: DimensionInfo, dataset_id: str
) -> DimensionInfo:
    """Return an empty axis to patch onto when the patch declares a new one.

    Only the temporal axis can be declared after creation, and only by naming
    its ``timestamp_column``: producers rarely declare it, so users must be
    able to. Every other missing axis stays an error.

    Args:
        axis_name: Name of the axis the dataset lacks.
        patch_axis: The requested patch for that axis.
        dataset_id: Dataset being patched, for the error message.

    Returns:
        A default ``TemporalInfo`` for ``apply_mutable_patch`` to merge onto.

    Raises:
        ValueError: The axis can't be declared by a patch.
    """
    if (
        isinstance(patch_axis, TemporalInfo)
        and "timestamp_column" in patch_axis.model_fields_set
        and patch_axis.timestamp_column
    ):
        return TemporalInfo()
    raise ValueError(
        f"Cannot patch {axis_name} dimension: "
        f"dataset {dataset_id} has no {axis_name} dimension"
    )


def _require_timestamp_column_in_schema(
    merged: Dimensions, patch: Dimensions, dataset_id: str
) -> None:
    """Reject a patched ``timestamp_column`` the dataset's schema doesn't have.

    Args:
        merged: Dimensions after the patch was applied.
        patch: The requested patch.
        dataset_id: Dataset being patched, for the error message.

    Raises:
        ValueError: The patch names a column missing from the schema, or the
            dataset has no column schema to check it against.
    """
    if patch.temporal is None or not patch.temporal.timestamp_column:
        return
    column = patch.temporal.timestamp_column
    if merged.tabular is None:
        raise ValueError(
            f"Cannot set timestamp_column on dataset {dataset_id}: "
            "it has no column schema"
        )
    names = {c["name"] for c in merged.tabular.columns}
    if column not in names:
        raise ValueError(
            f"Cannot set timestamp_column on dataset {dataset_id}: "
            f"no column named {column!r}"
        )
