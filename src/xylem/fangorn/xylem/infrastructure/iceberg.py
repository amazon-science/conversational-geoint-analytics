"""Iceberg catalog reader — read-only access for hydration.

Wraps PyIceberg's ``SqlCatalog`` to extract data metadata (row count,
schema, dimensions) from Iceberg table snapshots and properties.
Used by :class:`~fangorn.xylem.domain.services.catalog_hydration.CatalogHydrationService`.

Table reads (metadata and data files) sign with the owning workspace's read
credentials via :func:`fangorn.heartwood.iceberg.scoped_catalog`; the platform role
while ``FANGORN_STORAGE_SCOPED_CREDENTIALS`` is off. Property writes go
through the shared catalog, on the platform role.
"""

from __future__ import annotations

import asyncio
from functools import partial
from typing import TYPE_CHECKING

from pyiceberg.catalog.sql import SqlCatalog

from fangorn.heartwood.aws import get_workspace_credentials
from fangorn.heartwood.iceberg import (
    FangornTableProperties,
    IcebergCatalogConfig,
    attach_iam_auth,
    scoped_catalog,
)
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models.dimensions import Dimensions
from fangorn.xylem.domain.models.table_info import IcebergTableInfo  # noqa: F401 — re-export

if TYPE_CHECKING:
    from fangorn.heartwood.aws import ScopedCredentials


class IcebergCatalogReader:
    """Read-only wrapper around PyIceberg's ``SqlCatalog``.

    ``load_table_info`` and ``update_dimensions`` are **synchronous** —
    callers should use ``loop.run_in_executor()`` to avoid blocking the event
    loop. ``read_table_info`` does that itself, after fetching the owning
    workspace's credentials.
    """

    def __init__(self, config: IcebergCatalogConfig) -> None:
        # Shared catalog properties (incl. the S3 retry strategy so reads
        # survive transient 503 SlowDown throttles just like the write path).
        self._catalog = SqlCatalog(config.catalog_name, **config.pyiceberg_properties())
        # Under IAM database auth (review/integ) every pooled connection after
        # the constructor's probe mints its own RDS token; no-op otherwise.
        attach_iam_auth(self._catalog.engine, config)

    async def read_table_info(
        self, table_id: str, *, workspace_id: str
    ) -> IcebergTableInfo:
        """Load a table's metadata, reading storage as its owning workspace.

        Args:
            table_id: Fully-qualified table identifier.
            workspace_id: The workspace that owns the table.

        Returns:
            Hydrated :class:`IcebergTableInfo`.

        Raises:
            ScopedStorageUnavailableError: If scoped credentials are on and the
                workspace's cannot be issued.
            NoSuchTableError: If the table does not exist.
        """
        credentials = await get_workspace_credentials(workspace_id)
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None, partial(self.load_table_info, table_id, credentials=credentials)
        )

    def load_table_info(
        self,
        table_id: str,
        *,
        credentials: ScopedCredentials | None = None,
    ) -> IcebergTableInfo:
        """Load metadata for a single Iceberg table.

        Args:
            table_id: Fully-qualified table identifier
                (e.g. ``ws_abc.roots_geospatial_xyz``).
            credentials: The owning workspace's read credentials; None reads
                as the platform role (scoped credentials off).

        Returns:
            Hydrated :class:`IcebergTableInfo`.

        Raises:
            NoSuchTableError: If the table does not exist.
        """
        catalog = scoped_catalog(self._catalog, credentials)
        table = catalog.load_table(table_id)
        props = table.properties

        row_count = None
        snapshot = table.current_snapshot()
        if snapshot and snapshot.summary:
            raw = snapshot.summary.get("total-records")
            if raw is not None:
                try:
                    row_count = int(raw)
                except (ValueError, TypeError):
                    pass

        columns = None
        try:
            iceberg_schema = table.schema()
            columns = [
                {"name": field.name, "type": str(field.field_type)}
                for field in iceberg_schema.fields
            ]
        except Exception:
            logger.debug("Could not read schema from Iceberg table", table=table_id)

        fangorn_props = FangornTableProperties.from_iceberg(props)

        return IcebergTableInfo(
            location=table.location(),
            row_count=row_count,
            columns=columns,
            dimensions=fangorn_props.dimensions,
            source=fangorn_props.source,
            dataset_type=fangorn_props.dataset_type,
        )

    def update_dimensions(self, table_id: str, dimensions: Dimensions) -> None:
        """Update fangorn.dimensions property on an Iceberg table.

        Synchronous — callers should use ``loop.run_in_executor()``.
        """
        table = self._catalog.load_table(table_id)
        props = FangornTableProperties(dimensions=dimensions)
        with table.transaction() as txn:
            txn.set_properties(**props.to_iceberg())
        logger.info("Updated Iceberg dimensions", table=table_id)
