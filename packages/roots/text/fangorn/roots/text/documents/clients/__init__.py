"""Clients for AWS text-analysis services."""

from fangorn.roots.text.documents.clients.s3 import (
    ObjectTooLargeError,
    read_object_bytes,
)
from fangorn.roots.text.documents.clients.textract import TextractClient
from fangorn.roots.text.documents.clients.textract_blocks import blocks_to_records

__all__ = [
    "ObjectTooLargeError",
    "TextractClient",
    "blocks_to_records",
    "read_object_bytes",
]
