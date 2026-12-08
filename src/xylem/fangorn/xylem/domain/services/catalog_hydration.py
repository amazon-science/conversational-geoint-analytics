"""Catalog hydration service — enriches metadata from Iceberg catalog.

Used by detail endpoints (REST and MCP) to replace cached JSONB values
with live data from the Iceberg catalog: row count, schema, and
dimensions (spatial extent/CRS, temporal range).

List endpoints bypass this entirely to avoid N+1 lookups.
"""

from __future__ import annotations

from fangorn.heartwood.enums import DatasetStatus, TableFormat
from fangorn.heartwood.iceberg import IcebergTableNaming
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models.dimensions import Dimensions, TabularInfo
from fangorn.xylem.domain.interfaces import CatalogReader
from fangorn.xylem.domain.models.dataset import WorkspaceObjectMeta


class CatalogHydrationService:
    """Hydrates data metadata from the Iceberg catalog on demand."""

    def __init__(self, catalog_reader: CatalogReader | None) -> None:
        self._reader = catalog_reader

    @property
    def available(self) -> bool:
        """Whether catalog hydration is configured."""
        return self._reader is not None

    async def hydrate(self, meta: WorkspaceObjectMeta) -> WorkspaceObjectMeta:
        """Enrich metadata with live data from the Iceberg catalog.

        Only applies to Iceberg-managed datasets with COMPLETE status.
        Non-Iceberg datasets and incomplete datasets are returned unchanged.

        Fields hydrated from catalog:
        - size (row count from snapshot summary)
        - columns (schema from table.schema())
        - dimensions (deserialized from fangorn.dimensions property)
        """
        if not self.available:
            return meta
        if getattr(meta, "table_format", None) != TableFormat.ICEBERG:
            return meta
        if meta.status != DatasetStatus.COMPLETE:
            return meta
        if not meta.source or not meta.workspace_id:
            return meta

        table_id = IcebergTableNaming.table_id(meta.workspace_id, meta.source, meta.id)

        # Read as the owning workspace. Any failure (a refused credential
        # included) reads nothing and serves the cached metadata.
        try:
            info = await self._reader.read_table_info(
                table_id, workspace_id=meta.workspace_id
            )
        except Exception:
            logger.warning(
                "Catalog hydration failed, returning cached metadata",
                table_id=table_id,
            )
            return meta

        # Overwrite data fields with catalog truth
        if info.row_count is not None:
            meta.size = info.row_count
            meta.current_count = info.row_count

        # Dimensions: Iceberg's fangorn.dimensions property is truth. The
        # tabular axis re-forms against the live table schema. Identity
        # survives only when its column is still present; otherwise the
        # axis keeps the schema but drops the row key.
        jsonb_tabular = meta.dimensions.tabular if meta.dimensions else None
        if info.dimensions is not None:
            meta.dimensions = info.dimensions
        if info.columns is not None:
            if meta.dimensions is None:
                meta.dimensions = Dimensions()
            carried = meta.dimensions.tabular or jsonb_tabular
            live_names = {c.get("name") for c in info.columns}
            identity = carried.surviving_identity(live_names) if carried else None
            meta.dimensions.tabular = TabularInfo(
                columns=info.columns, identity_column=identity
            )
        if not meta.location and info.location:
            meta.location = info.location

        return meta
