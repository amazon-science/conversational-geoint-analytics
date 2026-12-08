"""Tests for LoadVectorAsset: format detection, geometry promotion, the handler."""

from __future__ import annotations

import io
import json
import os
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import geopandas as gpd
import pandas as pd
import pytest
from mcp.shared.exceptions import McpError
from mcp.types import Annotations, TextContent
from shapely.geometry import Point, Polygon

from fangorn.heartwood.mcp.errors import raise_tool_error

_STAC_TEST_ENVS = {
    "ROOTS_STAC_S3_BUCKET": "test-bucket",
    "ROOTS_STAC_WARDEN_URL": "http://test-warden",
    "ROOTS_STAC_CATALOG_URL": "http://test-catalog",
}
for k, v in _STAC_TEST_ENVS.items():
    os.environ.setdefault(k, v)

from fangorn.roots.geospatial.stac.services.vector_asset import (  # noqa: E402
    VectorAssetError,
    declared_crs_of,
    detect_format,
    parse_vector_asset,
)
from fangorn.roots.geospatial.stac.tools.vector_asset import register_vector_asset_tool  # noqa: E402

_SQUARE = Polygon([(0, 0), (1, 0), (1, 1), (0, 1)])


def _geojson_bytes() -> bytes:
    return json.dumps({
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"name": "a"},
                "geometry": {"type": "Point", "coordinates": [10.0, 20.0]},
            }
        ],
    }).encode()


class TestDetectFormat:
    @pytest.mark.parametrize(
        ("mime", "href", "expected"),
        [
            ("application/geo+json", "https://h/x", "ogr"),
            (
                "application/vnd.apache.parquet; application=geoparquet",
                "https://h/x",
                "parquet",
            ),
            ("text/csv; charset=utf-8", "https://h/x", "csv"),
            (None, "https://h/data.fgb?X-Amz-Signature=s", "ogr"),
            ("application/octet-stream", "https://h/t.parquet", "parquet"),
        ],
    )
    def test_detects(self, mime, href, expected):
        assert detect_format(mime, href) == expected

    def test_rejects_raster(self):
        with pytest.raises(VectorAssetError, match="DownloadAsset"):
            detect_format("image/tiff; application=geotiff", "https://h/b.tif")


class TestParse:
    def test_geojson(self):
        p = parse_vector_asset(_geojson_bytes(), fmt="ogr", filename="a.geojson")
        assert list(p.gdf.geometry) == [Point(10, 20)]
        assert p.gdf.crs.to_epsg() == 4326
        assert "name" in p.gdf.columns

    def test_geoparquet_is_reprojected(self):
        gdf = gpd.GeoDataFrame(
            {"v": [1]}, geometry=[Point(500000, 0)], crs="EPSG:32631"
        )
        buf = io.BytesIO()
        gdf.to_parquet(buf)
        p = parse_vector_asset(buf.getvalue(), fmt="parquet", filename="a.parquet")
        assert p.source_crs == "EPSG:32631"
        assert p.gdf.geometry.iloc[0].x == pytest.approx(3.0, abs=1e-6)

    @pytest.mark.parametrize(
        "encode",
        [
            lambda g: g.wkt,
            lambda g: g.wkb,
            lambda g: g.wkb_hex,
            lambda g: json.dumps(g.__geo_interface__),
        ],
        ids=["wkt", "wkb", "hexwkb", "geojson"],
    )
    def test_plain_parquet_encoded_geometry(self, encode):
        df = pd.DataFrame({"id": [1], "geom": [encode(_SQUARE)]})
        buf = io.BytesIO()
        df.to_parquet(buf)
        p = parse_vector_asset(buf.getvalue(), fmt="parquet", filename="t.parquet")
        assert p.gdf.geometry.iloc[0].equals(_SQUARE)
        assert p.geometry_source == "column 'geom'"
        assert p.crs_assumed

    def test_csv_lat_lon_by_name(self):
        data = b"Latitude,Longitude,v\n20,10,1\n21,11,2\n"
        p = parse_vector_asset(data, fmt="csv", filename="t.csv")
        assert list(p.gdf.geometry) == [Point(10, 20), Point(11, 21)]

    def test_csv_explicit_columns(self):
        data = b"north,east\n20,10\n"
        p = parse_vector_asset(
            data,
            fmt="csv",
            filename="t.csv",
            latitude_column="north",
            longitude_column="east",
        )
        assert list(p.gdf.geometry) == [Point(10, 20)]

    def test_declared_crs_used_when_file_has_none(self):
        data = b"wkt\nPOINT (500000 0)\n"
        p = parse_vector_asset(
            data, fmt="csv", filename="t.csv", declared_crs="EPSG:32631"
        )
        assert not p.crs_assumed
        assert p.gdf.geometry.iloc[0].x == pytest.approx(3.0, abs=1e-6)

    def test_projected_coords_without_crs_rejected(self):
        with pytest.raises(VectorAssetError, match="no CRS"):
            parse_vector_asset(b"wkt\nPOINT (500000 0)\n", fmt="csv", filename="t.csv")

    def test_no_geometry_lists_columns(self):
        with pytest.raises(VectorAssetError, match="Columns: a, b"):
            parse_vector_asset(b"a,b\n1,2\n", fmt="csv", filename="t.csv")


def test_declared_crs_prefers_asset():
    assert (
        declared_crs_of({"proj:epsg": 3857}, {"properties": {"proj:epsg": 4326}})
        == "EPSG:3857"
    )
    assert (
        declared_crs_of({}, {"properties": {"proj:code": "EPSG:32631"}}) == "EPSG:32631"
    )
    assert declared_crs_of({}, {}) is None


# --- handler -----------------------------------------------------------------


def _get_handler():
    from fangorn.roots.geospatial.stac.app import app

    register_vector_asset_tool(app)
    return next(
        t.fn for t in app._tool_manager._tools.values() if t.name == "LoadVectorAsset"
    )


class _FakeContext:
    def __init__(
        self, stac, storage, max_bytes=1_000_000, max_rows=250_000, batch_rows=10_000
    ):
        self.stac = stac
        self.storage = storage
        self.config = MagicMock(
            max_vector_asset_bytes=max_bytes,
            max_vector_rows=max_rows,
            vector_batch_rows=batch_rows,
            vector_flush_pages=1,
            vector_page_bytes=16 * 1024 * 1024,
        )
        self.workspace_id = "ws-1"
        self.tool_call_id = "tc-1"

    def log_context(self):
        return {}

    def raise_error(self, message, error_code):
        raise_tool_error(message, error_code)


def _scope(tc):
    @asynccontextmanager
    async def _s(_ctx):
        yield tc

    return patch("fangorn.roots.geospatial.stac.app.tool_scope", _s)


def _stream(data: bytes):
    async def _iter():
        yield data

    @asynccontextmanager
    async def _cm(_href, **_kw):
        yield (_iter(), None, len(data))

    return _cm


def _storage():
    """Non-incremental storage: the sink collects pages into one GeoDataFrame."""
    storage = MagicMock()
    storage.supports_incremental = False

    async def _persist(**kw):
        # Same two annotated parts a real WorkspaceObject response carries.
        return [
            TextContent(
                type="text",
                text=kw["summary"],
                annotations=Annotations(audience=["assistant"], priority=1.0),
            ),
            TextContent(type="text", text="{}"),
        ]

    storage.persist_and_respond = AsyncMock(side_effect=_persist)
    return storage


def _item(asset):
    return {
        "id": "i1",
        "bbox": [0, 0, 1, 1],
        "properties": {},
        "assets": {"data": asset},
    }


async def _call(handler, **kw):
    args = {
        "collection_id": "c",
        "item_id": "i1",
        "asset_key": "data",
        "output_title": "T",
        "dataset_id": None,
        "geometry_column": None,
        "latitude_column": None,
        "longitude_column": None,
        "layer": None,
    }
    args.update(kw)
    return await handler(MagicMock(), **args)


class TestHandler:
    @pytest.mark.asyncio
    async def test_persists_spatial_gdf(self):
        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value=_item({
                "href": "https://h/a.geojson",
                "type": "application/geo+json",
            })
        )
        stac.stream_asset = _stream(_geojson_bytes())
        storage = _storage()

        with _scope(_FakeContext(stac, storage)):
            result = await _call(handler)

        kwargs = storage.persist_and_respond.call_args.kwargs
        gdf = kwargs["gdf"]
        assert gdf.geometry.name == "geometry"
        assert gdf.crs.to_epsg() == 4326
        assert kwargs["crs"] == "EPSG:4326"
        assert "Loaded 1 features" in result[0].text
        assert "set_active_dataset" in result[0].text
        # Notes must not strip the part's routing annotations.
        assert result[0].annotations is not None

    @pytest.mark.asyncio
    async def test_raster_rejected_before_download(self):
        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value=_item({"href": "https://h/b.tif", "type": "image/tiff"})
        )
        stac.stream_asset = MagicMock(side_effect=AssertionError("should not fetch"))
        with (
            _scope(_FakeContext(stac, MagicMock())),
            pytest.raises(McpError, match="DownloadAsset"),
        ):
            await _call(handler)

    @pytest.mark.asyncio
    async def test_size_cap(self):
        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value=_item({
                "href": "https://h/a.geojson",
                "type": "application/geo+json",
            })
        )
        stac.stream_asset = _stream(_geojson_bytes())
        with (
            _scope(_FakeContext(stac, MagicMock(), max_bytes=10)),
            pytest.raises(McpError, match="limit for vector assets"),
        ):
            await _call(handler)


class TestAssetKeyDefault:
    @pytest.mark.asyncio
    async def test_single_vector_asset_is_picked(self):
        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value={
                "id": "i1",
                "properties": {},
                "assets": {
                    "thumb": {"href": "https://h/t.png", "type": "image/png"},
                    "data": {
                        "href": "https://h/a.geojson",
                        "type": "application/geo+json",
                    },
                },
            }
        )
        stac.stream_asset = _stream(_geojson_bytes())
        storage = _storage()
        with _scope(_FakeContext(stac, storage)):
            await _call(handler, asset_key=None, output_title=None)
        assert storage.persist_and_respond.call_args.kwargs["title"] == "i1 (data)"

    @pytest.mark.asyncio
    async def test_raster_only_item_lists_assets(self):
        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value={
                "id": "i1",
                "properties": {},
                "assets": {"B04": {"href": "https://h/b.tif", "type": "image/tiff"}},
            }
        )
        with (
            _scope(_FakeContext(stac, MagicMock())),
            pytest.raises(McpError, match=r"B04 \(image/tiff\).*DownloadAsset"),
        ):
            await _call(handler, asset_key=None)


class TestAutoPickRoles:
    @pytest.mark.asyncio
    async def test_sentinel2_like_item_points_to_download_asset(self):
        """A raster item's JSON metadata sidecar must not be auto-picked."""
        handler = _get_handler()
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value={
                "id": "S2A_1",
                "properties": {},
                "assets": {
                    "B04": {
                        "href": "https://h/B04.tif",
                        "type": "image/tiff; application=geotiff",
                        "roles": ["data"],
                    },
                    "tileinfo_metadata": {
                        "href": "https://h/tileInfo.json",
                        "type": "application/json",
                        "roles": ["metadata"],
                    },
                    "thumbnail": {
                        "href": "https://h/t.jpg",
                        "type": "image/jpeg",
                        "roles": ["thumbnail"],
                    },
                },
            }
        )
        stac.stream_asset = MagicMock(side_effect=AssertionError("must not fetch"))
        with (
            _scope(_FakeContext(stac, MagicMock())),
            pytest.raises(McpError, match="DownloadAsset"),
        ):
            await _call(handler, asset_key=None)

    @pytest.mark.parametrize(
        ("asset", "picked"),
        [
            ({"type": "application/geo+json", "roles": ["data"]}, True),
            ({"type": "application/geo+json"}, True),
            ({"type": "application/json"}, False),
            ({"type": "application/json", "roles": ["data"]}, True),
            ({"type": "application/geo+json", "roles": ["metadata"]}, False),
            ({"type": "application/geo+json", "roles": ["data", "overview"]}, False),
        ],
    )
    def test_role_rules(self, asset, picked):
        from fangorn.roots.geospatial.stac.tools.vector_asset import _pick_vector_asset

        asset = {"href": "https://h/x", **asset}
        assert (_pick_vector_asset({"a": asset}) == "a") is picked


@pytest.mark.asyncio
async def test_parse_runs_off_the_event_loop():
    """Parsing is CPU-bound; it must not run on the loop thread."""
    import threading

    import fangorn.roots.geospatial.stac.tools.vector_asset as tool_mod
    from fangorn.roots.geospatial.stac.services.vector_asset import (
        iter_vector_pages as real_pages,
    )

    loop_thread = threading.get_ident()
    seen = {}

    def _spy(*args, **kwargs):
        for page in real_pages(*args, **kwargs):
            seen["thread"] = threading.get_ident()  # recorded where pages are made
            yield page

    handler = _get_handler()
    stac = AsyncMock()
    stac.get_item = AsyncMock(
        return_value=_item({
            "href": "https://h/a.geojson",
            "type": "application/geo+json",
        })
    )
    stac.stream_asset = _stream(_geojson_bytes())
    storage = _storage()
    with (
        patch.object(tool_mod, "iter_vector_pages", _spy),
        _scope(_FakeContext(stac, storage)),
    ):
        await _call(handler)
    assert seen["thread"] != loop_thread


class TestStreaming:
    """The reader pages through files instead of materialising them."""

    @staticmethod
    def _points_csv(n: int) -> bytes:
        rows = "\n".join(f"{39 + i * 1e-5},{-105 + i * 1e-5},{i}" for i in range(n))
        return f"lat,lon,v\n{rows}\n".encode()

    def _pages(self, tmp_path, data, name, **kw):
        from fangorn.roots.geospatial.stac.services.vector_asset import (
            VectorStats,
            iter_vector_pages,
        )

        path = tmp_path / name
        path.write_bytes(data)
        stats = VectorStats(format=kw.pop("fmt"))
        pages = list(iter_vector_pages(path, stats=stats, **kw))
        return pages, stats

    def test_parquet_is_read_in_batches(self, tmp_path):
        df = pd.DataFrame({"lat": [39.0] * 2500, "lon": [-105.0] * 2500})
        buf = io.BytesIO()
        df.to_parquet(buf)
        pages, stats = self._pages(
            tmp_path, buf.getvalue(), "t.parquet", fmt="parquet", batch_rows=1000
        )
        assert [p.num_rows for p, _ in pages] == [1000, 1000, 500]
        assert stats.rows == 2500 and not stats.truncated

    def test_ogr_is_read_in_batches(self, tmp_path):
        gdf = gpd.GeoDataFrame(
            {"v": range(250)}, geometry=[Point(1, 2)] * 250, crs="EPSG:4326"
        )
        path = tmp_path / "a.fgb"
        gdf.to_file(path, driver="FlatGeobuf")
        pages, stats = self._pages(
            tmp_path, path.read_bytes(), "b.fgb", fmt="ogr", batch_rows=100
        )
        assert [p.num_rows for p, _ in pages] == [100, 100, 50]
        assert stats.geometry_source == "native"

    def test_row_cap_truncates_and_says_so(self, tmp_path):
        pages, stats = self._pages(
            tmp_path, self._points_csv(5000), "t.csv", fmt="csv", row_cap=1234
        )
        assert sum(p.num_rows for p, _ in pages) == 1234
        assert stats.truncated

    def test_row_cap_exactly_met_is_not_truncation(self, tmp_path):
        pages, stats = self._pages(
            tmp_path, self._points_csv(300), "t.csv", fmt="csv", row_cap=300
        )
        assert stats.rows == 300 and not stats.truncated

    def test_pages_are_wkt_with_bounds(self, tmp_path):
        pages, _ = self._pages(tmp_path, self._points_csv(3), "t.csv", fmt="csv")
        table, bounds = pages[0]
        assert table.column("geometry").to_pylist()[0].startswith("POINT")
        assert bounds == pytest.approx([-105.0, 39.0, -105.0 + 2e-5, 39.0 + 2e-5])

    def test_geoparquet_crs_key_rules(self, tmp_path):
        """Absent "crs" means OGC:CRS84; an explicit null means unknown."""
        import json as _json

        import pyarrow.parquet as _pq

        gdf = gpd.GeoDataFrame({"v": [1]}, geometry=[Point(10, 20)], crs=None)
        buf = io.BytesIO()
        gdf.to_parquet(buf)
        buf.seek(0)
        table = _pq.read_table(buf)
        geo = _json.loads(table.schema.metadata[b"geo"])
        assert geo["columns"]["geometry"].get("crs", "absent") is None  # explicit null
        p = parse_vector_asset(
            _parquet_bytes(table), fmt="parquet", filename="a.parquet"
        )
        assert p.crs_assumed

        del geo["columns"]["geometry"]["crs"]
        table = table.replace_schema_metadata({b"geo": _json.dumps(geo).encode()})
        p = parse_vector_asset(
            _parquet_bytes(table), fmt="parquet", filename="a.parquet"
        )
        assert not p.crs_assumed and p.source_crs == "OGC:CRS84"
        assert list(p.gdf.geometry) == [Point(10, 20)]


def _parquet_bytes(table) -> bytes:
    import pyarrow.parquet as _pq

    buf = io.BytesIO()
    _pq.write_table(table, buf)
    return buf.getvalue()


class TestLayers:
    @staticmethod
    def _two_layer_gpkg(tmp_path) -> bytes:
        path = tmp_path / "two.gpkg"
        gpd.GeoDataFrame({"v": [1]}, geometry=[Point(1, 2)], crs="EPSG:4326").to_file(
            path, layer="roads"
        )
        gpd.GeoDataFrame(
            {"w": [1, 2]}, geometry=[Point(3, 4)] * 2, crs="EPSG:4326"
        ).to_file(path, layer="parcels")
        return path.read_bytes()

    def test_multi_layer_without_layer_lists_them(self, tmp_path):
        with pytest.raises(VectorAssetError, match="2 layers: roads, parcels"):
            parse_vector_asset(
                self._two_layer_gpkg(tmp_path), fmt="ogr", filename="t.gpkg"
            )

    def test_named_layer_is_loaded(self, tmp_path):
        p = parse_vector_asset(
            self._two_layer_gpkg(tmp_path),
            fmt="ogr",
            filename="t.gpkg",
            layer="parcels",
        )
        assert len(p.gdf) == 2 and "w" in p.gdf.columns

    def test_unknown_layer_is_rejected(self, tmp_path):
        with pytest.raises(VectorAssetError, match="Layer 'nope' not found"):
            parse_vector_asset(
                self._two_layer_gpkg(tmp_path),
                fmt="ogr",
                filename="t.gpkg",
                layer="nope",
            )


@pytest.mark.asyncio
async def test_handler_reports_truncation():
    handler = _get_handler()
    rows = "\n".join(f"{39 + i * 1e-5},{-105 + i * 1e-5}" for i in range(500))
    stac = AsyncMock()
    stac.get_item = AsyncMock(
        return_value=_item({"href": "https://h/p.csv", "type": "text/csv"})
    )
    stac.stream_asset = _stream(f"lat,lon\n{rows}\n".encode())
    storage = _storage()
    with _scope(_FakeContext(stac, storage, max_rows=100, batch_rows=100)):
        result = await _call(handler)
    assert len(storage.persist_and_respond.call_args.kwargs["gdf"]) == 100
    assert "more than 100 features" in result[0].text


class TestTruncationReachesStorage:
    """The cap is handed to storage, which marks the dataset ``truncated``.

    Storage derives ``WorkspaceObject.truncated`` / ``row_cap`` from it; the
    SDK handle prints the cap note from those fields (not from summary text).
    """

    @staticmethod
    async def _load(rows: int, cap: int):
        handler = _get_handler()
        body = "\n".join(f"{39 + i * 1e-5},{-105 + i * 1e-5}" for i in range(rows))
        stac = AsyncMock()
        stac.get_item = AsyncMock(
            return_value=_item({
                "href": "https://h/p.csv",
                "type": "text/csv; charset=iso-8859-1",
            })
        )
        stac.stream_asset = _stream(f"lat,lon\n{body}\n".encode("latin-1"))
        storage = _storage()
        with _scope(_FakeContext(stac, storage, max_rows=cap, batch_rows=100)):
            result = await _call(handler)
        return storage, result

    @pytest.mark.asyncio
    async def test_over_cap_load_passes_the_cap_and_names_it(self):
        storage, result = await self._load(rows=500, cap=100)
        assert storage.persist_and_respond.call_args.kwargs["row_cap"] == 100
        assert "only the first 100 were loaded" in result[0].text
        assert "decoded as iso8859-1" in result[0].text

    @pytest.mark.asyncio
    async def test_under_cap_load_is_not_marked(self):
        _, result = await self._load(rows=50, cap=100)
        assert "only the first" not in result[0].text


def test_csv_batches_are_sliced_to_batch_rows(tmp_path):
    """CSV blocks are byte-sized; output pages must still respect batch_rows."""
    from fangorn.roots.geospatial.stac.services.vector_asset import (
        VectorStats,
        iter_vector_pages,
    )

    rows = "\n".join(f"{39 + i * 1e-6},{-105 + i * 1e-6}" for i in range(30_000))
    path = tmp_path / "t.csv"
    path.write_text(f"lat,lon\n{rows}\n")
    stats = VectorStats(format="csv")
    sizes = [
        t.num_rows for t, _ in iter_vector_pages(path, stats=stats, batch_rows=4000)
    ]
    assert max(sizes) <= 4000 and sum(sizes) == 30_000


def test_truncation_seen_within_one_sliced_batch(tmp_path):
    """Cap reached mid-batch: the remaining slices still count as 'more'."""
    from fangorn.roots.geospatial.stac.services.vector_asset import (
        VectorStats,
        iter_vector_pages,
    )

    rows = "\n".join(f"{39 + i * 1e-6},{-105 + i * 1e-6}" for i in range(1000))
    path = tmp_path / "t.csv"
    path.write_text(f"lat,lon\n{rows}\n")
    stats = VectorStats(format="csv")
    list(iter_vector_pages(path, stats=stats, batch_rows=100, row_cap=300))
    assert stats.rows == 300 and stats.truncated


def test_pages_are_split_by_bytes(tmp_path):
    """Complex geometry: pages stay under the byte target, rows all kept."""
    import numpy as np
    from shapely.geometry import Polygon

    from fangorn.roots.geospatial.stac.services.vector_asset import (
        VectorStats,
        iter_vector_pages,
    )

    ang = np.linspace(0, 2 * np.pi, 200, endpoint=False)
    polys = [
        Polygon(np.c_[i * 0.001 + 0.0004 * np.cos(ang), 0.0004 * np.sin(ang)])
        for i in range(2000)
    ]
    path = tmp_path / "p.fgb"
    gpd.GeoDataFrame({"i": range(2000)}, geometry=polys, crs="EPSG:4326").to_file(
        path, driver="FlatGeobuf"
    )
    stats = VectorStats(format="ogr")
    target = 512 * 1024
    pages = list(iter_vector_pages(path, stats=stats, page_bytes=target))
    assert len(pages) > 1
    assert all(t.nbytes <= target * 1.1 for t, _ in pages)
    assert sum(t.num_rows for t, _ in pages) == 2000
