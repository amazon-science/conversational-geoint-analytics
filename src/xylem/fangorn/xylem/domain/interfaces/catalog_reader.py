"""Catalog reader protocol for loading and updating table metadata."""

from typing import Protocol

from fangorn.heartwood.models.dimensions import Dimensions
from fangorn.xylem.domain.models.table_info import IcebergTableInfo


class CatalogReader(Protocol):
    """Protocol for reading and writing table metadata from a catalog.

    ``load_table_info`` and ``update_dimensions`` are synchronous — callers
    should use ``loop.run_in_executor()`` to avoid blocking the event loop.
    """

    async def read_table_info(
        self, table_id: str, *, workspace_id: str
    ) -> IcebergTableInfo:
        """Load table metadata, reading storage as the owning workspace.

        Args:
            table_id: Fully-qualified table identifier.
            workspace_id: The workspace that owns the table; its read
                credentials sign the storage reads.

        Returns:
            The table's metadata.
        """
        ...

    def load_table_info(self, table_id: str) -> IcebergTableInfo: ...

    def update_dimensions(self, table_id: str, dimensions: Dimensions) -> None:
        """Update dimension properties on an Iceberg table.

        Raises:
            NotImplementedError: If the backend doesn't support writes.
        """
        raise NotImplementedError
