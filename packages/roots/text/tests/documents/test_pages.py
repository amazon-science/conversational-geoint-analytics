"""Tests for splitting a multi-page document into single-page payloads."""

from __future__ import annotations

import io

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, FloatObject, NameObject

from fangorn.roots.text.documents.services import (
    DocumentLimitError,
    DocumentSplitError,
    check_page_limits,
    split_pages,
)

from ._documents import make_pdf, make_tiff


class TestSplitPdf:
    def test_one_payload_per_page_in_order(self):
        pdf = make_pdf([(100, 200), (300, 400), (500, 600)])

        pages = split_pages(pdf, "application/pdf")

        assert len(pages) == 3
        sizes = []
        for payload in pages:
            reader = PdfReader(io.BytesIO(payload))
            assert len(reader.pages) == 1
            box = reader.pages[0].mediabox
            sizes.append((float(box.width), float(box.height)))
        assert sizes == [(100, 200), (300, 400), (500, 600)]

    def test_single_page_pdf_is_passed_through_untouched(self):
        pdf = make_pdf([(100, 200)])

        assert split_pages(pdf, "application/pdf") == [pdf]

    def test_page_geometry_survives_the_split(self):
        """Rotation, MediaBox and CropBox are what the boxes are relative to."""
        writer = PdfWriter()
        page = writer.add_blank_page(612, 792)
        page.rotate(90)
        page.cropbox.lower_left = (10, 20)
        page.cropbox.upper_right = (500, 700)
        writer.add_blank_page(300, 400)
        buffer = io.BytesIO()
        writer.write(buffer)

        first = PdfReader(
            io.BytesIO(split_pages(buffer.getvalue(), "application/pdf")[0])
        ).pages[0]

        assert first.get("/Rotate") == 90
        assert [float(v) for v in first.mediabox] == [0, 0, 612, 792]
        assert [float(v) for v in first.cropbox] == [10, 20, 500, 700]

    def test_inherited_page_tree_attributes_survive_the_split(self):
        """MediaBox/Rotate set on the page tree node, not on the page itself."""
        writer = PdfWriter()
        writer.add_blank_page(200, 300)
        writer.add_blank_page(200, 300)
        pages_node = writer._root_object["/Pages"]
        for page in pages_node["/Kids"]:
            page_obj = page.get_object()
            del page_obj["/MediaBox"]
        pages_node[NameObject("/MediaBox")] = ArrayObject([
            FloatObject(0),
            FloatObject(0),
            FloatObject(200),
            FloatObject(300),
        ])
        buffer = io.BytesIO()
        writer.write(buffer)

        payloads = split_pages(buffer.getvalue(), "application/pdf")

        for payload in payloads:
            box = PdfReader(io.BytesIO(payload)).pages[0].mediabox
            assert (float(box.width), float(box.height)) == (200, 300)

    def test_garbage_is_a_split_error(self):
        with pytest.raises(DocumentSplitError, match="PDF could not be read"):
            split_pages(b"definitely not a pdf", "application/pdf")

    def test_encrypted_pdf_is_a_split_error(self):
        writer = PdfWriter()
        writer.add_blank_page(100, 100)
        writer.add_blank_page(100, 100)
        writer.encrypt("secret")
        buffer = io.BytesIO()
        writer.write(buffer)

        with pytest.raises(DocumentSplitError, match="encrypted"):
            split_pages(buffer.getvalue(), "application/pdf")


class TestSplitTiff:
    def test_one_payload_per_frame_at_original_pixel_size(self):
        tiff = make_tiff([(40, 50), (60, 70), (80, 90)])

        pages = split_pages(tiff, "image/tiff")

        assert len(pages) == 3
        sizes = []
        for payload in pages:
            with Image.open(io.BytesIO(payload)) as frame:
                sizes.append(frame.size)
        assert sizes == [(40, 50), (60, 70), (80, 90)]

    def test_single_frame_tiff_is_passed_through_untouched(self):
        tiff = make_tiff([(40, 50)])

        assert split_pages(tiff, "image/tiff") == [tiff]

    def test_frames_keep_the_source_compression(self):
        tiff = make_tiff([(20, 20), (20, 20)], compression="tiff_lzw")

        pages = split_pages(tiff, "image/tiff")

        for payload in pages:
            with Image.open(io.BytesIO(payload)) as frame:
                assert frame.format == "TIFF"
                assert frame.n_frames == 1
                assert frame.info["compression"] == "tiff_lzw"

    def test_jpeg_compressed_scan_pages_stay_smaller_than_a_lossless_re_encode(self):
        """A colour scan written as JPEG-in-TIFF must not balloon past the cap."""
        tiff = make_tiff(
            [(300, 300), (300, 300)], mode="RGB", compression="jpeg", noisy=True
        )

        pages = split_pages(tiff, "image/tiff")

        assert len(pages) == 2
        for payload in pages:
            with Image.open(io.BytesIO(payload)) as frame:
                assert frame.info["compression"] == "jpeg"
                png = io.BytesIO()
                frame.save(png, format="PNG")
            assert len(payload) < len(png.getvalue())

    def test_cmyk_frames_are_kept_as_they_are(self):
        tiff = make_tiff([(10, 10), (10, 10)], mode="CMYK")

        pages = split_pages(tiff, "image/tiff")

        assert len(pages) == 2
        with Image.open(io.BytesIO(pages[0])) as frame:
            assert frame.mode == "CMYK"

    def test_garbage_is_a_split_error(self):
        with pytest.raises(DocumentSplitError, match="TIFF could not be read"):
            split_pages(b"definitely not a tiff", "image/tiff")


class TestSingleImages:
    @pytest.mark.parametrize("mime_type", ["image/png", "image/jpeg"])
    def test_png_and_jpeg_are_one_page_and_untouched(self, mime_type):
        assert split_pages(b"image bytes", mime_type) == [b"image bytes"]


class TestCheckPageLimits:
    def test_pages_within_both_limits_pass(self):
        check_page_limits([b"ab", b"cd"], max_page_bytes=2, max_blocks=2)

    def test_a_page_over_the_request_cap_is_named(self):
        with pytest.raises(DocumentLimitError, match=r"Page 2 is 3 bytes.*2 byte"):
            check_page_limits([b"ab", b"abc"], max_page_bytes=2, max_blocks=10)

    def test_more_pages_than_the_block_ceiling_cannot_fit(self):
        """Every page yields at least its PAGE block."""
        with pytest.raises(DocumentLimitError, match="3 pages.*2 block"):
            check_page_limits([b"a", b"b", b"c"], max_page_bytes=10, max_blocks=2)
