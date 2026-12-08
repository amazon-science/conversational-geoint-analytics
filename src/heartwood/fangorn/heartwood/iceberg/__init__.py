"""Iceberg catalog contracts for Fangorn services.

Shared naming conventions, typed table-property model, URI helpers, and the IAM
database-auth hook used by both Roots (write path) and Xylem (read/hydration
path).
"""

from fangorn.heartwood.iceberg.catalog import (
    FangornTableProperties,
    IcebergCatalogConfig,
    IcebergTableNaming,
)
from fangorn.heartwood.iceberg.iam import attach_iam_auth
from fangorn.heartwood.iceberg.scoped import scoped_catalog

__all__ = [
    "FangornTableProperties",
    "IcebergCatalogConfig",
    "IcebergTableNaming",
    "attach_iam_auth",
    "scoped_catalog",
]
