"""LoadVectorAsset tool — load a vector STAC asset as a mappable dataset.

Counterpart to ``DownloadAsset``: where that tool stores an asset as an opaque
BLOB for a raster processor, this one parses a vector or spatial-tabular asset
(GeoJSON, FlatGeobuf, GeoPackage, KML, zipped Shapefile, GeoParquet, or a
CSV/Parquet table with WKT/WKB/GeoJSON or lat/lon columns) and persists it as
a spatial dataset in EPSG:4326, so the agent can put it on the map with
``set_active_dataset`` like any other layer.

Memory stays bounded regardless of asset size: the download streams to a
temp file (capped by ``max_vector_asset_bytes``), the file is read in batches
on a worker thread, and pages go through ``stream_pages_to_storage`` — the
same incremental Iceberg sink the ESRI and OGC connectors use — with
``max_vector_rows`` as the row cap.

``dataset_id`` keeps that exact name for the reason given in ``download.py``:
the gateway leaves it alone and reads it for lineage.
"""

from __future__ import annotations

import asyncio
import tempfile
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import httpx
import pyarrow as pa
from mcp.server.fastmcp import Context
from mcp.types import TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import FangornMCP
from fangorn.roots.core.arrow import stream_pages_to_storage
from fangorn.roots.geospatial.stac.clients.stac import AssetUrlNotAllowed
from fangorn.roots.geospatial.stac.services.csv_encoding import charset_of
from fangorn.roots.geospatial.stac.services.vector_asset import (
    VectorAssetError,
    VectorStats,
    declared_crs_of,
    detect_format,
    iter_vector_pages,
)
from fangorn.roots.geospatial.stac.tools.download import _safe_http_error, _safe_url

# The map's GeoJSON path draws this many features; say so when exceeded.
_MAP_FEATURE_LIMIT = 10_000


def register_vector_asset_tool(app: FangornMCP) -> None:
    """Register the LoadVectorAsset tool on the MCP server."""

    @app.tool(
        name="LoadVectorAsset",
        description=(
            "Load a VECTOR or spatial-TABULAR asset from a STAC item as a "
            "spatial workspace dataset that can be shown on the map.\n\n"
            "Use this instead of DownloadAsset when the asset's media type "
            "(the asset_<key>_type column, or GetItem) is GeoJSON, FlatGeobuf, "
            "GeoPackage, KML, GML, zipped Shapefile, (Geo)Parquet or CSV. "
            "Tables are made spatial from a WKT/WKB/GeoJSON column or a "
            "lat/lon column pair, detected automatically by name; pass "
            "geometry_column or latitude_column + longitude_column when "
            "detection fails. Output is reprojected to EPSG:4326. After it "
            "succeeds, show it with set_active_dataset. Rasters (GeoTIFF/COG) "
            "are not supported here — use DownloadAsset."
        ),
        annotations=MCPToolAnnotations(readOnlyHint=False, idempotentHint=False),
    )
    async def load_vector_asset(
        ctx: Context,
        collection_id: str = Field(description="Collection ID the item belongs to"),
        item_id: str = Field(description="Item ID whose asset should be loaded"),
        asset_key: str | None = Field(
            default=None,
            description=(
                "Key of the asset in the item's assets map (e.g. 'data'). "
                "Omit it when the item has exactly one vector/tabular asset."
            ),
        ),
        output_title: str | None = Field(
            default=None,
            description="Human-readable title for the dataset (default: item and asset)",
        ),
        dataset_id: str | None = Field(
            default=None,
            description=(
                "ID of the discovery dataset that surfaced this item, recorded "
                "as lineage. Optional but recommended."
            ),
        ),
        geometry_column: str | None = Field(
            default=None,
            description="Tabular assets only: column holding WKT, WKB or GeoJSON",
        ),
        latitude_column: str | None = Field(
            default=None, description="Tabular assets only: latitude column"
        ),
        longitude_column: str | None = Field(
            default=None, description="Tabular assets only: longitude column"
        ),
        layer: str | None = Field(
            default=None,
            description=(
                "Layer to load from a multi-layer file (GeoPackage, KML, ...). "
                "Required when the file has more than one; the error lists them."
            ),
        ),
    ) -> list[TextContent]:
        """Fetch, parse and persist a vector STAC asset."""
        from fangorn.roots.geospatial.stac.app import tool_scope  # noqa: PLC0415

        async with tool_scope(ctx) as tc:
            with logger.contextualize(**tc.log_context()):
                logger.info(
                    f"LoadVectorAsset: {collection_id}/{item_id} asset={asset_key}"
                )
                try:
                    item = await tc.stac.get_item(collection_id, item_id)
                except httpx.HTTPStatusError as e:
                    tc.raise_error(
                        f"Item '{item_id}' not found in collection "
                        f"'{collection_id}': {_safe_http_error(e)}",
                        ErrorCode.DATA_UNAVAILABLE,
                    )

                assets = item.get("assets", {})
                if asset_key is None:
                    asset_key = _pick_vector_asset(assets)
                    if asset_key is None:
                        listing = (
                            ", ".join(
                                f"{k} ({v.get('type') or 'unknown type'})"
                                for k, v in sorted(assets.items())
                            )
                            or "none"
                        )
                        tc.raise_error(
                            f"Item '{item_id}' does not have exactly one vector "
                            f"or tabular asset; pass asset_key. Assets: {listing}. "
                            "Raster assets (GeoTIFF/COG) belong to DownloadAsset.",
                            ErrorCode.INVOCATION_ERROR,
                        )
                asset = assets.get(asset_key)
                if not asset:
                    available = ", ".join(sorted(assets)) or "none"
                    tc.raise_error(
                        f"Asset '{asset_key}' not found on item '{item_id}'. "
                        f"Available assets: {available}.",
                        ErrorCode.INVOCATION_ERROR,
                    )
                href = asset.get("href")
                if not href:
                    tc.raise_error(
                        f"Asset '{asset_key}' on item '{item_id}' has no href.",
                        ErrorCode.DATA_UNAVAILABLE,
                    )

                try:
                    fmt = detect_format(asset.get("type"), href)
                except VectorAssetError as e:
                    tc.raise_error(str(e), ErrorCode.INVOCATION_ERROR)

                cfg = tc.config
                filename = PurePosixPath(urlsplit(href).path).name or asset_key
                with tempfile.TemporaryDirectory(prefix="stac-vector-") as tmp:
                    path = Path(tmp) / Path(filename).name
                    try:
                        await _download_to_file(
                            tc.stac, href, path, cfg.max_vector_asset_bytes
                        )
                    except _TooLarge:
                        tc.raise_error(
                            f"Asset '{asset_key}' exceeds the "
                            f"{cfg.max_vector_asset_bytes:,}-byte limit for "
                            "vector assets.",
                            ErrorCode.INVOCATION_ERROR,
                        )
                    except AssetUrlNotAllowed as e:
                        tc.raise_error(str(e), ErrorCode.INVOCATION_ERROR)
                    except httpx.HTTPError as e:
                        tc.raise_error(
                            f"Failed to download asset '{asset_key}' from "
                            f"{_safe_url(href)}: {_safe_http_error(e)}",
                            ErrorCode.SERVER_UNREACHABLE,
                        )

                    stats = VectorStats(format=fmt)
                    pages = iter_vector_pages(
                        path,
                        stats=stats,
                        declared_crs=declared_crs_of(asset, item),
                        geometry_column=geometry_column,
                        latitude_column=latitude_column,
                        longitude_column=longitude_column,
                        layer=layer,
                        batch_rows=cfg.vector_batch_rows,
                        row_cap=cfg.max_vector_rows,
                        page_bytes=cfg.vector_page_bytes,
                        charset=charset_of(asset.get("type")),
                    )
                    try:
                        # Lineage: Xylem infers parents from the call's
                        # ``dataset_id`` argument (see module docstring).
                        result = await stream_pages_to_storage(
                            storage=tc.storage,
                            pages=_pages_off_loop(pages),
                            ctx=ctx,
                            workspace_id=tc.workspace_id,
                            dataset_id=tc.tool_call_id,
                            title=output_title or f"{item_id} ({asset_key})",
                            description=(
                                f"Vector asset '{asset_key}' loaded from "
                                f"{collection_id}/{item_id}"
                            ),
                            summary_template=(
                                f"Loaded {{total_rows}} features from asset "
                                f"'{asset_key}' of {collection_id}/{item_id} as a "
                                "spatial dataset in EPSG:4326."
                            ),
                            crs="EPSG:4326",
                            row_cap=cfg.max_vector_rows,
                            flush_page_count=cfg.vector_flush_pages,
                        )
                    except VectorAssetError as e:
                        tc.raise_error(str(e), ErrorCode.INVOCATION_ERROR)

                _append_notes(result, stats, cfg.max_vector_rows)
                return result

    logger.debug("Registered LoadVectorAsset tool")


class _TooLarge(Exception):
    pass


_NON_DATA_ROLES = frozenset({"metadata", "thumbnail", "overview", "visual"})


def _is_data_asset(asset: dict) -> bool:
    """Whether an asset can be the item's data, judged by its STAC roles.

    Raster items routinely carry ``application/json`` sidecars (Sentinel-2's
    ``tileinfo_metadata``) that a vector reader would accept; picking one
    yields a misleading parse error instead of "use DownloadAsset". With
    roles declared, require ``data`` and no non-data role. Without roles,
    accept everything but bare ``application/json``, which is too generic to
    be taken as vector data unprompted.
    """
    roles = {str(r).lower() for r in asset.get("roles") or []}
    if roles:
        return "data" in roles and not roles & _NON_DATA_ROLES
    media = (asset.get("type") or "").split(";", 1)[0].strip().lower()
    return media != "application/json"


def _pick_vector_asset(assets: dict) -> str | None:
    """The only data asset a vector reader accepts, else None (caller lists all)."""
    readable = []
    for key, asset in assets.items():
        if not _is_data_asset(asset):
            continue
        try:
            detect_format(asset.get("type"), asset.get("href") or "")
        except VectorAssetError:
            continue
        readable.append(key)
    return readable[0] if len(readable) == 1 else None


async def _download_to_file(stac, href: str, path: Path, max_bytes: int) -> None:
    """Stream an asset through the SSRF-checked client to disk, enforcing the cap.

    Bytes go straight to the file, so memory holds one chunk at a time no
    matter the asset size; the cap bounds ephemeral disk and the transfer.
    """
    written = 0
    async with stac.stream_asset(href) as (chunks, _mime, content_length):
        if content_length is not None and content_length > max_bytes:
            raise _TooLarge
        with path.open("wb") as fh:
            async for chunk in chunks:
                written += len(chunk)
                if written > max_bytes:
                    raise _TooLarge
                fh.write(chunk)


async def _pages_off_loop(
    pages: Iterator[tuple[pa.Table, list[float] | None]],
) -> AsyncIterator[tuple[pa.Table, list[float] | None]]:
    """Drive a blocking page generator from a worker thread, one page at a time.

    GDAL/pandas decoding is CPU-bound; running it on the event loop would
    stall every other session and the /mcp probe on this single-process pod.
    A dedicated one-thread executor keeps the GDAL reader on a single thread
    for its whole life (handles are not safe to hop between threads).
    """
    loop = asyncio.get_running_loop()
    done = object()
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="vector-asset") as pool:
        try:
            while True:
                page = await loop.run_in_executor(pool, next, pages, done)
                if page is done:
                    return
                yield page
        finally:
            # Close the generator (and the open reader) on its own thread.
            await loop.run_in_executor(pool, pages.close)


def _append_notes(result: list[TextContent], stats: VectorStats, row_cap: int) -> None:
    """Add how the asset was read to the summary the model sees."""
    if not result or not isinstance(result[0], TextContent):
        return
    types = ", ".join(sorted(stats.geom_types)) or "no"
    notes = [f"Geometry: {types} from {stats.geometry_source}."]
    if stats.layer:
        notes.append(f"Layer: '{stats.layer}'.")
    if stats.encoding and stats.encoding != "utf-8":
        notes.append(f"The CSV was decoded as {stats.encoding}, not UTF-8.")
    if stats.crs_assumed:
        notes.append("The asset declared no CRS; EPSG:4326 was assumed.")
    elif stats.source_crs and stats.source_crs not in ("EPSG:4326", "OGC:CRS84"):
        notes.append(f"Reprojected from {stats.source_crs}.")
    if stats.truncated:
        notes.append(
            f"The asset has more than {row_cap:,} features; only the first "
            f"{row_cap:,} were loaded."
        )
    if stats.rows > _MAP_FEATURE_LIMIT and not stats.geom_types <= {"Point"}:
        notes.append(
            f"The map draws at most {_MAP_FEATURE_LIMIT:,} features of a "
            "non-point layer; filter or aggregate with RunSQLQuery first if "
            "the whole layer must be visible."
        )
    notes.append("Show it on the map with set_active_dataset.")
    # model_copy keeps the part's annotations (PREVIEW audience), which Xylem
    # uses to route it; a fresh TextContent would be dropped as unlabelled.
    result[0] = result[0].model_copy(
        update={"text": f"{result[0].text} {' '.join(notes)}"}
    )
