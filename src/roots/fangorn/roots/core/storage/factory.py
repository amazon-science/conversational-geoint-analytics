"""Storage factory for Roots MCP servers."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from fangorn.heartwood.iceberg import IcebergCatalogConfig
from fangorn.roots.core.storage.base import BaseStorage
from fangorn.roots.core.storage.iceberg import IcebergStorage
from fangorn.roots.core.storage.parquet import DatasetStorage


@runtime_checkable
class StorageConfigProtocol(Protocol):
    """Minimum contract for configs passed to ``StorageFactory.from_config``."""

    s3_bucket: str
    s3_prefix: str

    def iceberg_config(self) -> IcebergCatalogConfig | None: ...


class StorageFactory:
    """Builder for storage backends.

    Returns ``IcebergStorage`` when catalog credentials are configured
    (the expected default), falling back to ``DatasetStorage`` (Parquet)
    when they are absent.
    """

    @staticmethod
    def create(
        *,
        bucket: str,
        prefix: str,
        source_name: str,
        iceberg_config: IcebergCatalogConfig | None = None,
    ) -> BaseStorage:
        """Create the appropriate storage backend.

        Args:
            bucket: S3 bucket for Parquet output.
            prefix: S3 key prefix.
            source_name: Source identifier (e.g. ``roots-geospatial-esri``).
            iceberg_config: Catalog connection config.  When provided,
                selects Iceberg; otherwise falls back to Parquet.

        Returns:
            An ``IcebergStorage`` or ``DatasetStorage`` instance.
        """
        if iceberg_config:
            parquet_reader = DatasetStorage(
                bucket=bucket,
                prefix=prefix,
                source_name=source_name,
            )
            return IcebergStorage(
                config=iceberg_config,
                source_name=source_name,
                parquet_fallback=parquet_reader,
            )
        return DatasetStorage(
            bucket=bucket,
            prefix=prefix,
            source_name=source_name,
        )

    @staticmethod
    def from_config(config: StorageConfigProtocol, *, source_name: str) -> BaseStorage:
        """Create storage backend from an ``MCPServerSettings`` instance."""
        return StorageFactory.create(
            bucket=config.s3_bucket,
            prefix=config.s3_prefix,
            source_name=source_name,
            iceberg_config=config.iceberg_config(),
        )
