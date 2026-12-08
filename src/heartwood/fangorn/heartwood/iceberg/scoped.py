"""Read Iceberg tables with a workspace's storage credentials.

A PyIceberg ``SqlCatalog`` reads ``metadata.json`` and builds each table's
``FileIO`` from its own ``properties``, fixed when the catalog is built. One
catalog (and one SQL engine) per workspace would multiply database pools, so
:func:`scoped_catalog` returns a shallow copy that shares the engine and adds
the workspace's credentials to the properties. Both the metadata read in
``load_table`` and the table's data reads then sign with them.
"""

from __future__ import annotations

import copy
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from pyiceberg.catalog import Catalog

    from fangorn.heartwood.aws.scoped_credentials import ScopedCredentials

__all__ = ["scoped_catalog"]

CatalogT = TypeVar("CatalogT", bound="Catalog")


def scoped_catalog(
    catalog: CatalogT, credentials: ScopedCredentials | None
) -> CatalogT:
    """A view of ``catalog`` whose S3 reads use ``credentials``.

    Use the view only to load and read tables; write through the original,
    because scoped credentials are read-only.

    Args:
        catalog: The process's shared catalog.
        credentials: The workspace's read credentials, or None when scoped
            credentials are off.

    Returns:
        ``catalog`` itself when ``credentials`` is None, otherwise a copy that
        shares its engine and signs S3 reads with ``credentials``.
    """
    if credentials is None:
        return catalog
    view = copy.copy(catalog)
    view.properties = {**catalog.properties, **credentials.pyiceberg_properties()}
    return view
