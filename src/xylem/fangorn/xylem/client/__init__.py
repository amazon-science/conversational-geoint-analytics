"""Xylem client library for workers and external services."""

from fangorn.xylem.client.datastore import (
    DatastoreClient,
    setup_datastore_client,
)

__all__ = [
    "DatastoreClient",
    "setup_datastore_client",
]
