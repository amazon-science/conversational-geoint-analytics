"""Real, tiny PDF and TIFF documents for the page-splitting tests."""

from __future__ import annotations

import io
import os

from PIL import Image
from pypdf import PdfWriter


def make_pdf(sizes: list[tuple[int, int]], *, rotations: dict[int, int] | None = None):
    """Build a PDF with one blank page per ``(width, height)`` in points.

    ``rotations`` maps a 0-based page index to a rotation in degrees.
    """
    writer = PdfWriter()
    for index, (width, height) in enumerate(sizes):
        page = writer.add_blank_page(width, height)
        if rotations and index in rotations:
            page.rotate(rotations[index])
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def make_tiff(
    sizes: list[tuple[int, int]],
    *,
    mode: str = "L",
    compression: str | None = None,
    noisy: bool = False,
) -> bytes:
    """Build a TIFF with one frame per ``(width, height)`` in pixels.

    ``noisy`` fills frames with random pixels, which lossless codecs cannot
    shrink but JPEG can.
    """
    frames = [
        Image.frombytes(mode, size, os.urandom(len(Image.new(mode, size).tobytes())))
        if noisy
        else Image.new(mode, size, color=index * 40)
        for index, size in enumerate(sizes)
    ]
    buffer = io.BytesIO()
    frames[0].save(
        buffer,
        format="TIFF",
        save_all=True,
        append_images=frames[1:],
        compression=compression,
    )
    return buffer.getvalue()
