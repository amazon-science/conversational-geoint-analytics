"""Tests for CSV charset handling in LoadVectorAsset."""

from __future__ import annotations

from pathlib import Path

import pytest

from fangorn.roots.geospatial.stac.services import csv_encoding
from fangorn.roots.geospatial.stac.services.csv_encoding import (
    charset_of,
    sniff_csv_encoding,
)
from fangorn.roots.geospatial.stac.services.vector_asset import (
    VectorStats,
    iter_vector_pages,
)

_ROWS = [("Bogotá", 4.7, -74.1), ("São Paulo", -23.5, -46.6), ("Zürich", 47.4, 8.5)]


def _csv_text(rows=_ROWS) -> str:
    body = "\n".join(f"{n},{lat},{lon}" for n, lat, lon in rows)
    return f"name,lat,lon\n{body}\n"


def _load(path, charset=None):
    stats = VectorStats(format="csv")
    pages = list(iter_vector_pages(path, stats=stats, charset=charset))
    names = [n for t, _ in pages for n in t.column("name").to_pylist()]
    return stats, names


class TestCharsetOf:
    @pytest.mark.parametrize(
        ("media", "expected"),
        [
            ("text/csv; charset=iso-8859-1", "iso8859-1"),
            ('text/csv; charset="UTF-8"', "utf-8"),
            ("text/csv", None),
            (None, None),
            ("text/csv; charset=bogus-9", None),
        ],
    )
    def test_parses(self, media, expected):
        assert charset_of(media) == expected


class TestLoadEncodings:
    def test_utf8_unchanged(self, tmp_path):
        path = tmp_path / "u.csv"
        path.write_text(_csv_text(), encoding="utf-8")
        stats, names = _load(path)
        assert names == ["Bogotá", "São Paulo", "Zürich"]
        assert stats.encoding == "utf-8"

    def test_latin1_sniffed(self, tmp_path):
        path = tmp_path / "l.csv"
        path.write_bytes(_csv_text().encode("latin-1"))
        stats, names = _load(path)
        assert names == ["Bogotá", "São Paulo", "Zürich"]
        assert stats.encoding == "cp1252"

    def test_declared_charset_used_directly(self, tmp_path):
        path = tmp_path / "d.csv"
        path.write_bytes(_csv_text().encode("latin-1"))
        stats, names = _load(path, charset="iso8859-1")
        assert names == ["Bogotá", "São Paulo", "Zürich"]
        assert stats.encoding == "iso8859-1"

    def test_windows_1252_smart_quote(self, tmp_path):
        path = tmp_path / "w.csv"
        path.write_bytes(_csv_text([("O’Hare", 41.9, -87.9)]).encode("cp1252"))
        _, names = _load(path)
        assert names == ["O’Hare"]

    def test_undefined_cp1252_byte_falls_back_to_latin1(self, tmp_path):
        path = tmp_path / "x.csv"
        path.write_bytes(b"name,lat,lon\nA\x81B,1.0,2.0\n")
        stats, names = _load(path)
        assert stats.encoding == "latin-1"
        assert names == ["A\x81B"]


class TestSniffWholeFile:
    def test_multibyte_char_cut_at_chunk_boundary_is_utf8(self, tmp_path, monkeypatch):
        monkeypatch.setattr(csv_encoding, "CHUNK_BYTES", 16)
        path = tmp_path / "b.csv"
        path.write_text("name,lat,lon\nxx" + "é" * 20 + ",1.0,2.0\n", encoding="utf-8")
        assert sniff_csv_encoding(path) == "utf-8"

    @pytest.mark.parametrize(
        ("text", "encoding"),
        [("Bogotá", "cp1252"), ("O’Hare", "cp1252")],
    )
    def test_late_accent_in_a_large_file_is_decoded(self, tmp_path, text, encoding):
        """Real constants: the first non-ASCII byte is ~3 MiB in."""
        line = b"abc,1.0,2.0\n"
        n = (3 * 1024 * 1024) // len(line)
        path = tmp_path / "late.csv"
        path.write_bytes(
            b"name,lat,lon\n" + line * n + text.encode("cp1252") + b",1.0,2.0\n"
        )
        assert sniff_csv_encoding(path) == encoding
        _, names = _load(path)
        assert names[-1] == text

    def test_truncated_utf8_tail_falls_back(self, tmp_path):
        path = tmp_path / "t.csv"
        path.write_bytes(b"name,lat,lon\nabc,1.0,2.0\nx\xc3")
        assert sniff_csv_encoding(path) == "cp1252"


class TestSummaryNote:
    def test_non_utf8_named_in_summary(self):
        from mcp.types import TextContent

        from fangorn.roots.geospatial.stac.tools.vector_asset import _append_notes

        stats = VectorStats(format="csv", encoding="cp1252", geometry_source="lat/lon")
        result = [TextContent(type="text", text="Loaded 3 features.")]
        _append_notes(result, stats, 100)
        assert "decoded as cp1252, not UTF-8" in result[0].text

    def test_utf8_not_mentioned(self):
        from mcp.types import TextContent

        from fangorn.roots.geospatial.stac.tools.vector_asset import _append_notes

        stats = VectorStats(format="csv", encoding="utf-8", geometry_source="lat/lon")
        result = [TextContent(type="text", text="Loaded 3 features.")]
        _append_notes(result, stats, 100)
        assert "decoded as" not in result[0].text


class TestSniffPolicy:
    def test_ascii_file_is_utf8(self, tmp_path):
        path = tmp_path / "a.csv"
        path.write_text("name,lat,lon\nabc,1.0,2.0\n")
        assert sniff_csv_encoding(path) == "utf-8"

    def test_declared_latin1_is_trusted_without_a_scan(self, tmp_path):
        path = tmp_path / "missing.csv"  # never opened
        assert sniff_csv_encoding(path, "iso8859-1") == "iso8859-1"

    def test_declared_latin1_alias_is_not_tried_as_a_second_candidate(
        self, tmp_path, monkeypatch
    ):
        made: list[str] = []
        real = csv_encoding.codecs.getincrementaldecoder

        def spy(name):
            made.append(name)
            return real(name)

        monkeypatch.setattr(csv_encoding.codecs, "getincrementaldecoder", spy)
        path = tmp_path / "x.csv"
        path.write_bytes(b"A\x81B,1\n")
        assert sniff_csv_encoding(path, "latin-1") == "iso8859-1"
        assert made == []

    def test_scan_stops_once_every_strict_decoder_has_dropped(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(csv_encoding, "CHUNK_BYTES", 8)
        path = tmp_path / "e.csv"
        # \x81 is invalid in utf-8 and undefined in cp1252: both drop in chunk 1.
        path.write_bytes(b"\x81" + b"a" * 64)
        reads: list[int] = []
        real_open = Path.open

        def counting_open(self, *a, **k):
            fh = real_open(self, *a, **k)
            real_read = fh.read

            def read(n=-1):
                reads.append(n)
                return real_read(n)

            fh.read = read
            return fh

        monkeypatch.setattr(Path, "open", counting_open)
        assert sniff_csv_encoding(path) == "latin-1"
        assert len(reads) == 1

    def test_duplicate_declared_charset_is_deduplicated(self, tmp_path):
        path = tmp_path / "u.csv"
        path.write_text("name\nabc\n")
        assert sniff_csv_encoding(path, "utf-8") == "utf-8"
