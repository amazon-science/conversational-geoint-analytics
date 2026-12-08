"""Document format support for Textract requests."""

from __future__ import annotations

__all__ = ["SUPPORTED_MIME_TYPES"]

# Formats Textract's asynchronous operations accept from S3. Anything else
# (parquet, geojson, ...) fails server-side with UnsupportedDocumentException,
# so tools reject it up front with a clearer message.
SUPPORTED_MIME_TYPES = frozenset({
    "application/pdf",
    "image/jpeg",
    "image/png",
    "image/tiff",
})
