"""Read a vector STAC asset from disk as EPSG:4326 Arrow pages.

Two shapes of asset are handled:

* **Vector files** — GeoJSON, FlatGeobuf, GeoPackage, KML, GML, zipped
  Shapefile (GDAL via ``pyogrio.raw.open_arrow``) and GeoParquet. These carry
  geometry and usually a CRS.
* **Tabular files with spatial columns** — CSV or plain Parquet whose
  geometry lives in a WKT, WKB or GeoJSON column, or in a lat/lon pair.

The file is read in batches (``iter_vector_pages``), never whole: each batch
has its geometry decoded, is reprojected to EPSG:4326 and is yielded as
``(pa.Table, bounds)`` with geometry as WKT in a ``geometry`` column — the
page shape ``fangorn.roots.core.arrow.stream_pages_to_storage`` persists
incrementally. Memory is bounded by the batch size, not the file size.

How geometry and CRS are resolved is decided once, on the first batch, and
applied to every later batch so a dataset never mixes interpretations.
Anything that cannot be resolved raises ``VectorAssetError`` with a message
fit for the model, rather than persisting a dataset the map would refuse.

Pure functions over a local path, so the rules are unit-testable without a
STAC server.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import geopandas as gpd
import pandas as pd
import pyarrow as pa
import pyarrow.csv as pacsv
import pyarrow.parquet as pq
import pyogrio
from pydantic import BaseModel, Field
from pyogrio.raw import open_arrow
from pyproj import CRS
from pyproj.exceptions import CRSError
from shapely import wkb as shapely_wkb
from shapely import wkt as shapely_wkt
from shapely.geometry import shape

from fangorn.roots.geospatial.stac.services.csv_encoding import sniff_csv_encoding

TARGET_CRS = "EPSG:4326"
DEFAULT_BATCH_ROWS = 10_000
DEFAULT_PAGE_BYTES = 16 * 1024 * 1024
# CSV is batched by bytes, not rows. Measured on a 600 MiB point CSV: 8 MiB
# blocks decode to ~200k rows and, with threaded read-ahead, peak ~650 MiB RSS
# in the reader alone; 1 MiB single-threaded blocks peak ~80 MiB above the
# import baseline. Batches are then sliced to ``batch_rows`` like every format.
_CSV_BLOCK_BYTES = 1024 * 1024


class VectorAssetError(ValueError):
    """The asset cannot be turned into a spatial dataset; message is user-safe."""


# Media type → reader family. Values: "ogr" (GDAL vector), "parquet", "csv".
_MIME_FORMATS: dict[str, str] = {
    "application/geo+json": "ogr",
    "application/geojson": "ogr",
    "application/json": "ogr",
    "application/vnd.flatgeobuf": "ogr",
    "application/flatgeobuf": "ogr",
    "application/geopackage+sqlite3": "ogr",
    "application/vnd.google-earth.kml+xml": "ogr",
    "application/gml+xml": "ogr",
    "application/x-shapefile": "ogr",
    "application/zip": "ogr",
    "application/x-zip-compressed": "ogr",
    "application/vnd.apache.parquet": "parquet",
    "application/x-parquet": "parquet",
    "application/parquet": "parquet",
    "text/csv": "csv",
    "application/csv": "csv",
}

_EXT_FORMATS: dict[str, str] = {
    ".geojson": "ogr",
    ".json": "ogr",
    ".fgb": "ogr",
    ".gpkg": "ogr",
    ".kml": "ogr",
    ".gml": "ogr",
    ".zip": "ogr",
    ".shp": "ogr",
    ".parquet": "parquet",
    ".geoparquet": "parquet",
    ".csv": "csv",
}

_LAT_NAMES = ("lat", "latitude", "y", "lat_dd", "decimallatitude")
_LON_NAMES = ("lon", "lng", "long", "longitude", "x", "lon_dd", "decimallongitude")
_GEOM_NAMES = ("geometry", "geom", "wkt", "wkb", "the_geom", "shape", "geojson")


class VectorStats(BaseModel):
    """Filled in while pages are read; drives the tool's summary."""

    format: str
    layer: str | None = None
    geometry_source: str = ""
    source_crs: str | None = None
    crs_assumed: bool = False
    rows: int = 0
    truncated: bool = False
    encoding: str | None = None
    geom_types: set[str] = Field(default_factory=set)


@dataclass(frozen=True)
class _Plan:
    """How every batch's geometry is built — fixed by the first batch."""

    kind: str  # "wkb" | "encoded" | "latlon"
    column: str | None = None
    lat: str | None = None
    lon: str | None = None
    description: str = ""


@dataclass(frozen=True)
class ParsedVector:
    """A fully materialised asset — test and small-file convenience only."""

    gdf: gpd.GeoDataFrame
    format: str
    geometry_source: str
    source_crs: str | None
    crs_assumed: bool


def detect_format(media_type: str | None, href: str) -> str:
    """Pick a reader family from the declared media type, then the extension.

    Media type wins because STAC requires it be accurate while hrefs are often
    presigned or extension-less. Parameters (``; charset=…``,
    ``; application=geoparquet``) are stripped before lookup.
    """
    if media_type:
        base = media_type.split(";", 1)[0].strip().lower()
        if base in _MIME_FORMATS:
            return _MIME_FORMATS[base]
    suffix = PurePosixPath(urlsplit(href).path).suffix.lower()
    if suffix in _EXT_FORMATS:
        return _EXT_FORMATS[suffix]
    raise VectorAssetError(
        f"Asset media type '{media_type or 'unknown'}' / extension '{suffix or 'none'}' "
        "is not a supported vector or tabular format. Supported: GeoJSON, "
        "FlatGeobuf, GeoPackage, KML, GML, zipped Shapefile, (Geo)Parquet, CSV. "
        "Rasters (GeoTIFF/COG) belong to DownloadAsset."
    )


def ogr_source(path: Path) -> str:
    """GDAL path for a local asset file (zipped Shapefiles go through /vsizip/)."""
    return f"/vsizip/{path}" if path.suffix.lower() == ".zip" else str(path)


def list_vector_layers(path: Path) -> list[str]:
    """Layer names of a GDAL-readable file, in file order."""
    try:
        return [str(row[0]) for row in pyogrio.list_layers(ogr_source(path))]
    except Exception as e:  # pyogrio raises several DataSource* errors
        raise VectorAssetError(
            f"Could not read the asset as a vector file: {type(e).__name__}."
        ) from e


def iter_vector_pages(
    path: Path,
    *,
    stats: VectorStats,
    declared_crs: str | None = None,
    geometry_column: str | None = None,
    latitude_column: str | None = None,
    longitude_column: str | None = None,
    layer: str | None = None,
    batch_rows: int = DEFAULT_BATCH_ROWS,
    row_cap: int | None = None,
    page_bytes: int = DEFAULT_PAGE_BYTES,
    charset: str | None = None,
) -> Iterator[tuple[pa.Table, list[float] | None]]:
    """Yield ``(table, bounds)`` pages in EPSG:4326 from an asset on disk.

    Stops once ``row_cap`` rows have been yielded (setting
    ``stats.truncated`` when rows remained). Raises ``VectorAssetError`` when
    the asset holds no usable geometry at all.

    Args:
        path: Local asset file; its suffix drives GDAL driver choice.
        stats: Mutated with format/geometry/CRS facts and running totals.
        declared_crs: CRS from STAC metadata, used only when the file has none.
        geometry_column / latitude_column / longitude_column: explicit
            geometry for tabular assets (override auto-detection).
        layer: Layer to read from a multi-layer GDAL file. Required when the
            file has more than one layer.
        batch_rows: Rows per batch read from the file (bounds decode memory).
        row_cap: Stop after this many output rows.
        page_bytes: Target Arrow size of each yielded page (bounds the
            Iceberg append, which copies its input).
        charset: Text encoding the asset's media type declares; CSV only.
    """
    if (latitude_column is None) != (longitude_column is None):
        raise VectorAssetError(
            "Pass both latitude_column and longitude_column, or neither."
        )

    explicit = bool(geometry_column or latitude_column)
    if stats.format == "ogr":
        batches, plan, file_crs = _ogr_batches(path, layer, batch_rows, stats)
    elif stats.format == "parquet":
        batches, plan, file_crs = _parquet_batches(path, batch_rows, explicit)
    elif stats.format == "csv":
        batches, plan, file_crs = _csv_batches(path, stats, charset), None, None
    else:  # pragma: no cover - detect_format only yields the three above
        raise VectorAssetError(f"Unknown reader family '{stats.format}'.")

    crs: str | None = None
    sliced = _sliced(batches, batch_rows)
    for batch in sliced:
        if batch.num_rows == 0:
            continue
        df = batch.to_pandas()
        if plan is None:
            plan = _plan_tabular(df, geometry_column, latitude_column, longitude_column)
        if crs is None:
            crs = file_crs or declared_crs
            stats.crs_assumed = crs is None
            crs = crs or TARGET_CRS
            try:
                # PROJJSON / WKT → "EPSG:32631" so summaries stay readable.
                stats.source_crs = CRS.from_user_input(crs).to_string()
            except CRSError as e:
                raise VectorAssetError(
                    f"The asset's CRS is not recognised: {str(crs)[:80]}"
                ) from e
            stats.geometry_source = plan.description

        gdf = _apply_plan(df, plan).set_crs(crs, allow_override=True)
        gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty]
        if gdf.empty:
            continue
        if stats.crs_assumed:
            _reject_non_lonlat(gdf)
        elif not gdf.crs.equals(TARGET_CRS):
            gdf = gdf.to_crs(TARGET_CRS)

        if row_cap is not None and stats.rows + len(gdf) > row_cap:
            gdf = gdf.iloc[: row_cap - stats.rows]
            stats.truncated = True
        if gdf.empty:
            break
        stats.rows += len(gdf)
        stats.geom_types.update(gdf.geom_type.dropna().unique())
        yield from _to_pages(gdf, page_bytes)
        if stats.truncated or (row_cap is not None and stats.rows >= row_cap):
            # Peek a single batch — never drain the file to learn this.
            stats.truncated = stats.truncated or _peek_has_rows(sliced)
            break

    if stats.rows == 0:
        if plan is None and stats.format != "ogr":
            raise VectorAssetError("The asset contains no rows.")
        raise VectorAssetError("The asset contains no non-empty geometries.")


def parse_vector_asset(
    data: bytes,
    *,
    fmt: str,
    filename: str,
    declared_crs: str | None = None,
    geometry_column: str | None = None,
    latitude_column: str | None = None,
    longitude_column: str | None = None,
    layer: str | None = None,
) -> ParsedVector:
    """Materialise asset bytes as one GeoDataFrame via the paged reader.

    Same rules as the tool path; for tests and small inputs only — the tool
    streams pages straight to storage instead.
    """
    stats = VectorStats(format=fmt)
    with tempfile.TemporaryDirectory(prefix="stac-vector-") as tmp:
        path = Path(tmp) / (Path(filename).name or "asset")
        path.write_bytes(data)
        tables = [
            t
            for t, _ in iter_vector_pages(
                path,
                stats=stats,
                declared_crs=declared_crs,
                geometry_column=geometry_column,
                latitude_column=latitude_column,
                longitude_column=longitude_column,
                layer=layer,
            )
        ]
    df = pa.concat_tables(tables, promote_options="permissive").to_pandas()
    gdf = gpd.GeoDataFrame(
        df.drop(columns=["geometry"]),
        geometry=gpd.GeoSeries.from_wkt(df["geometry"]),
        crs=TARGET_CRS,
    )
    return ParsedVector(
        gdf=gdf,
        format=fmt,
        geometry_source=stats.geometry_source,
        source_crs=stats.source_crs,
        crs_assumed=stats.crs_assumed,
    )


def declared_crs_of(asset: dict, item: dict) -> str | None:
    """CRS from the STAC projection extension (asset first, then item)."""
    for src in (asset, item.get("properties") or {}):
        code = src.get("proj:code")
        if isinstance(code, str) and code:
            return code
        epsg = src.get("proj:epsg")
        if isinstance(epsg, int):
            return f"EPSG:{epsg}"
    return None


# --- readers -----------------------------------------------------------------


def _ogr_batches(
    path: Path, layer: str | None, batch_rows: int, stats: VectorStats
) -> tuple[Iterator[pa.RecordBatch], _Plan, str | None]:
    layers = list_vector_layers(path)
    if not layers:
        raise VectorAssetError("The vector file contains no layers.")
    if layer is None:
        if len(layers) > 1:
            raise VectorAssetError(
                f"The file has {len(layers)} layers: {', '.join(layers)}. "
                "Re-run with layer set to one of them."
            )
        layer = layers[0]
    elif layer not in layers:
        raise VectorAssetError(
            f"Layer '{layer}' not found. Layers: {', '.join(layers)}."
        )
    stats.layer = layer

    def _gen() -> Iterator[pa.RecordBatch]:
        try:
            with open_arrow(
                ogr_source(path), layer=layer, batch_size=batch_rows, use_pyarrow=True
            ) as (meta, reader):
                state["geom"] = meta.get("geometry_name") or "wkb_geometry"
                state["crs"] = meta.get("crs")
                yield from reader
        except VectorAssetError:
            raise
        except Exception as e:
            raise VectorAssetError(
                f"Could not read the asset as a vector file: {type(e).__name__}."
            ) from e

    # The reader's metadata (geometry column, CRS) is only known once it is
    # opened, so peek the first batch before building the plan.
    state: dict[str, str | None] = {}
    gen = _gen()
    first = next(gen, None)
    plan = _Plan(kind="wkb", column=state.get("geom"), description="native")
    return _chain(first, gen), plan, state.get("crs")


def _parquet_batches(
    path: Path, batch_rows: int, explicit: bool
) -> tuple[Iterator[pa.RecordBatch], _Plan | None, str | None]:
    try:
        pf = pq.ParquetFile(path)
    except Exception as e:
        raise VectorAssetError(
            f"Could not read the asset as Parquet: {type(e).__name__}."
        ) from e
    plan: _Plan | None = None
    crs: str | None = None
    geo_raw = (pf.schema_arrow.metadata or {}).get(b"geo")
    if geo_raw and not explicit:
        geo = json.loads(geo_raw)
        column = geo.get("primary_column", "geometry")
        spec = (geo.get("columns") or {}).get(column, {})
        if spec.get("encoding", "WKB").upper() != "WKB":
            raise VectorAssetError(
                f"GeoParquet geometry encoding '{spec.get('encoding')}' is not "
                "supported; only WKB is."
            )
        # GeoParquet: an absent "crs" means OGC:CRS84 (lon/lat); an explicit
        # null means unknown, which falls through to declared / assumed.
        if "crs" not in spec:
            crs = "OGC:CRS84"
        elif spec["crs"] is None:
            crs = None
        else:
            crs_spec = spec["crs"]
            crs = crs_spec if isinstance(crs_spec, str) else json.dumps(crs_spec)
        plan = _Plan(kind="wkb", column=column, description="native (GeoParquet)")
    return pf.iter_batches(batch_size=batch_rows), plan, crs


def _csv_batches(
    path: Path, stats: VectorStats, charset: str | None = None
) -> Iterator[pa.RecordBatch]:
    encoding = sniff_csv_encoding(path, charset)
    stats.encoding = encoding
    try:
        reader = pacsv.open_csv(
            path,
            read_options=pacsv.ReadOptions(
                block_size=_CSV_BLOCK_BYTES, use_threads=False, encoding=encoding
            ),
        )
    except Exception as e:
        raise VectorAssetError(
            f"Could not read the asset as CSV: {type(e).__name__}."
        ) from e

    def _gen() -> Iterator[pa.RecordBatch]:
        try:
            yield from reader
        except pa.ArrowInvalid as e:
            # Types are inferred from the first block; a later block that
            # disagrees (e.g. text in a numeric column) cannot be appended.
            raise VectorAssetError(
                f"The CSV changes column types partway through: {str(e)[:160]}"
            ) from e

    return _gen()


def _sliced(batches: Iterator[pa.RecordBatch], rows: int) -> Iterator[pa.RecordBatch]:
    """Re-cut batches to at most ``rows`` rows so decode memory is bounded."""
    for batch in batches:
        for start in range(0, batch.num_rows, rows):
            yield batch.slice(start, rows)


def _chain(first, rest: Iterator) -> Iterator:
    if first is not None:
        yield first
    yield from rest


def _peek_has_rows(batches: Iterator[pa.RecordBatch]) -> bool:
    nxt = next(batches, None)
    return nxt is not None and nxt.num_rows > 0


# --- geometry ----------------------------------------------------------------


def _plan_tabular(
    df: pd.DataFrame,
    geometry_column: str | None,
    latitude_column: str | None,
    longitude_column: str | None,
) -> _Plan:
    """Choose how a plain table's geometry is built, from its first batch.

    Order: explicit lat/lon → explicit geometry column → a well-known
    geometry column name → a lat/lon pair found by name.
    """
    if latitude_column and longitude_column:
        _require_columns(df, latitude_column, longitude_column)
        _check_numeric(df, latitude_column, longitude_column)
        return _latlon_plan(latitude_column, longitude_column)

    if geometry_column:
        _require_columns(df, geometry_column)
        _decode_series(df[geometry_column], geometry_column)
        return _Plan(
            kind="encoded",
            column=geometry_column,
            description=f"column '{geometry_column}'",
        )

    lowered = {str(c).lower(): c for c in df.columns}
    for name in _GEOM_NAMES:
        if name in lowered:
            col = lowered[name]
            try:
                _decode_series(df[col], col)
            except VectorAssetError:
                continue  # e.g. a 'shape' column holding area — keep looking
            return _Plan(kind="encoded", column=col, description=f"column '{col}'")

    lat = next((lowered[n] for n in _LAT_NAMES if n in lowered), None)
    lon = next((lowered[n] for n in _LON_NAMES if n in lowered), None)
    if lat is not None and lon is not None:
        _check_numeric(df, lat, lon)
        return _latlon_plan(lat, lon)

    raise VectorAssetError(
        "No geometry found. The table has no recognisable WKT/WKB/GeoJSON "
        "column or lat/lon pair. Re-run with geometry_column, or with "
        f"latitude_column and longitude_column. Columns: {_cols(df)}."
    )


def _latlon_plan(lat: str, lon: str) -> _Plan:
    return _Plan(
        kind="latlon", lat=lat, lon=lon, description=f"lat/lon columns '{lat}'/'{lon}'"
    )


def _apply_plan(df: pd.DataFrame, plan: _Plan) -> gpd.GeoDataFrame:
    if plan.kind == "latlon":
        lat = pd.to_numeric(df[plan.lat], errors="coerce")
        lon = pd.to_numeric(df[plan.lon], errors="coerce")
        return gpd.GeoDataFrame(df, geometry=gpd.points_from_xy(lon, lat))
    if plan.column not in df.columns:
        raise VectorAssetError(f"Geometry column '{plan.column}' disappeared mid-file.")
    if plan.kind == "wkb":
        geoms = gpd.GeoSeries.from_wkb(
            [bytes(v) if v is not None else None for v in df[plan.column]],
            index=df.index,
        )
    else:
        geoms = gpd.GeoSeries(
            _decode_series(df[plan.column], plan.column), index=df.index
        )
    rest = df.drop(columns=[plan.column])
    # 'geometry' is reserved for THE spatial column; drop a same-named attribute.
    rest = rest.drop(columns=["geometry"], errors="ignore")
    return gpd.GeoDataFrame(rest, geometry=geoms)


def _decode_series(values: pd.Series, col: str) -> list:
    try:
        geoms = [_decode_one(v) for v in values]
    except Exception as e:
        raise VectorAssetError(
            f"Column '{col}' does not hold WKT, WKB or GeoJSON geometry."
        ) from e
    if all(g is None for g in geoms):
        raise VectorAssetError(f"Column '{col}' is empty.")
    return geoms


def _decode_one(value: object):
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        return shapely_wkb.loads(bytes(value))
    if isinstance(value, dict):
        return shape(value)
    text = str(value).strip()
    if not text:
        return None
    if text[0] in "{[":
        return shape(json.loads(text))
    if all(c in "0123456789abcdefABCDEF" for c in text) and len(text) % 2 == 0:
        return shapely_wkb.loads(bytes.fromhex(text))
    if ";" in text and text.upper().startswith("SRID="):
        text = text.split(";", 1)[1]  # EWKT
    return shapely_wkt.loads(text)


def _reject_non_lonlat(gdf: gpd.GeoDataFrame) -> None:
    minx, miny, maxx, maxy = gdf.total_bounds
    if abs(minx) > 180 or abs(maxx) > 180 or abs(miny) > 90 or abs(maxy) > 90:
        raise VectorAssetError(
            "The asset declares no CRS and its coordinates are not longitude/"
            "latitude (they exceed ±180/±90), so it cannot be placed on the map."
        )


def _to_pages(
    gdf: gpd.GeoDataFrame, page_bytes: int
) -> Iterator[tuple[pa.Table, list[float] | None]]:
    """Emit a decoded batch as WKT pages of at most ~``page_bytes`` each.

    Row count alone does not bound memory: 10k 48-vertex polygons are ~120 MB
    of WKT, and the Iceberg append copies each page again. Splitting by bytes
    keeps every append small whatever the geometry complexity.
    """
    df = pd.DataFrame(gdf.drop(columns=[gdf.geometry.name]))
    df["geometry"] = gdf.geometry.to_wkt()
    table = pa.Table.from_pandas(df, preserve_index=False)
    del df
    chunks = max(1, -(-table.nbytes // page_bytes))  # ceil division
    step = -(-table.num_rows // chunks)
    for start in range(0, table.num_rows, step):
        part = gdf.iloc[start : start + step]
        yield table.slice(start, step), [float(b) for b in part.total_bounds]


def _require_columns(df: pd.DataFrame, *cols: str) -> None:
    for c in cols:
        if c not in df.columns:
            raise VectorAssetError(f"Column '{c}' not found. Columns: {_cols(df)}.")


def _check_numeric(df: pd.DataFrame, lat: str, lon: str) -> None:
    if (
        pd.to_numeric(df[lat], errors="coerce").isna().all()
        or pd.to_numeric(df[lon], errors="coerce").isna().all()
    ):
        raise VectorAssetError(f"Columns '{lat}'/'{lon}' are not numeric coordinates.")


def _cols(df: pd.DataFrame) -> str:
    names = [str(c) for c in df.columns]
    return ", ".join(names[:20]) + (" …" if len(names) > 20 else "")
