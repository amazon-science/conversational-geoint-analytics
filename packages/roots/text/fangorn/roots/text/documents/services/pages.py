"""Split a multi-page document into single-page payloads.

The synchronous analysis API takes a PDF or TIFF only if it has one page, so a
multi-page document is cut into one payload per page and each is analysed on
its own. Bounding boxes are ratios of the page the model was sent, so a split
page must keep the original page's geometry for the boxes to land on the
original page when the UI draws them:

* PDF pages are copied whole — ``MediaBox``, ``CropBox`` and ``Rotate`` come
  along (pypdf resolves them from the page tree onto each page).
* TIFF frames are written as one-frame TIFFs with the source compression, at
  their original pixel size. Re-encoding as PNG could push a JPEG-compressed
  scan past the request size cap even though the source page is small.

Pure CPU work with no MCP plumbing; callers run it off the event loop.
"""

from __future__ import annotations

import io

from PIL import Image, ImageSequence, UnidentifiedImageError
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError

__all__ = [
    "DocumentLimitError",
    "DocumentSplitError",
    "check_page_limits",
    "split_pages",
]

_PDF = "application/pdf"
_TIFF = "image/tiff"


class DocumentSplitError(Exception):
    """The document could not be read as the type it claims to be."""


class DocumentLimitError(Exception):
    """The document is too large to extract in one call."""


def split_pages(document_bytes: bytes, mime_type: str) -> list[bytes]:
    """Return one single-page payload per page, in page order.

    A single-page document is returned untouched rather than re-encoded, and
    PNG/JPEG are always one page.

    Raises:
        DocumentSplitError: The bytes are not a readable, unencrypted
            document of ``mime_type``.
    """
    if mime_type == _PDF:
        return _split_pdf(document_bytes)
    if mime_type == _TIFF:
        return _split_tiff(document_bytes)
    return [document_bytes]


def check_page_limits(
    pages: list[bytes], *, max_page_bytes: int, max_blocks: int
) -> None:
    """Reject a split document that cannot fit the limits, before any analysis.

    One request is capped at ``max_page_bytes``. The block
    ceiling is also checked against the page count: every page yields at least
    its PAGE block, so more pages than ``max_blocks`` cannot fit. The real
    block count is only known as pages come back, and is enforced then (see
    ``analyze_pages``).

    Raises:
        DocumentLimitError: A page is over the request cap, or there are more
            pages than the block ceiling allows.
    """
    if len(pages) > max_blocks:
        raise DocumentLimitError(
            f"Document has {len(pages)} pages, more than the {max_blocks} block "
            f"limit for one extraction (every page yields at least one block)."
        )
    for number, page in enumerate(pages, start=1):
        if len(page) > max_page_bytes:
            raise DocumentLimitError(
                f"Page {number} is {len(page)} bytes, over the {max_page_bytes} "
                f"byte limit for one request."
            )


def _split_pdf(document_bytes: bytes) -> list[bytes]:
    try:
        reader = PdfReader(io.BytesIO(document_bytes))
        if reader.is_encrypted:
            raise DocumentSplitError("PDF is encrypted; upload an unprotected copy")
        page_count = len(reader.pages)
        if page_count == 0:
            raise DocumentSplitError("PDF has no pages")
        if page_count == 1:
            return [document_bytes]

        payloads: list[bytes] = []
        for page in reader.pages:
            writer = PdfWriter()
            writer.add_page(page)
            buffer = io.BytesIO()
            writer.write(buffer)
            payloads.append(buffer.getvalue())
        return payloads
    except DocumentSplitError:
        raise
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError) as e:
        # pypdf surfaces malformed files as a mix of its own errors and plain
        # lookup failures; to the caller they are all "not a readable PDF".
        raise DocumentSplitError(f"PDF could not be read: {e}") from e


def _split_tiff(document_bytes: bytes) -> list[bytes]:
    try:
        with Image.open(io.BytesIO(document_bytes)) as image:
            frame_count = getattr(image, "n_frames", 1)
            if frame_count == 1:
                return [document_bytes]

            payloads: list[bytes] = []
            for frame in ImageSequence.Iterator(image):
                buffer = io.BytesIO()
                frame.save(
                    buffer, format="TIFF", compression=frame.info.get("compression")
                )
                payloads.append(buffer.getvalue())
            return payloads
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        ValueError,
        SyntaxError,
    ) as e:
        raise DocumentSplitError(f"TIFF could not be read: {e}") from e
