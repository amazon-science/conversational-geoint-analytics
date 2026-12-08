"""DownloadAsset tool — stream a STAC item asset into workspace storage.

Resolves an asset href from a STAC item, streams the bytes into workspace
storage as a ``DataStructure.BLOB``, and registers it with the item's
footprint (EPSG:4326) and a lineage edge to the discovery dataset that
surfaced it. The BLOB is feedstock for a downstream processor tool — it is
opaque bytes, not queryable or viewable on its own.

Registered unconditionally by the lifespan (before the ``tool_mode`` branch)
so it exists in both ``per-collection`` and ``discovery`` modes.

The lineage param is named ``dataset_id`` deliberately — do NOT rename it to
``dataset``. The xylem gateway's ``DatasetReferenceResolver`` hydrates any
argument named ``dataset`` / ``dataset_*`` / ``*_dataset`` into a full resolved
reference *dict* before the tool sees it, which a ``str`` annotation rejects
outright. ``dataset_id`` is explicitly excluded from that rewrite and is the
name the same resolver reads for ``extract_parent_ids``, so this one spelling
both survives the gateway and registers the lineage edge on the catalogue side.
"""

from __future__ import annotations

from urllib.parse import urlsplit

import httpx
from mcp.server.fastmcp import Context
from mcp.types import TextContent
from mcp.types import ToolAnnotations as MCPToolAnnotations
from pydantic import Field

from fangorn.heartwood.enums import DataStructure
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import FangornMCP
from fangorn.heartwood.models import WorkspaceObject
from fangorn.heartwood.models.dimensions import Dimensions, SpatialInfo
from fangorn.heartwood.models.provenance import ObjectProvenance
from fangorn.roots.core.storage import BlobTooLargeError
from fangorn.roots.geospatial.stac.clients.stac import AssetUrlNotAllowed

# STAC mandates EPSG:4326 for item geometry/bbox. Asset pixel CRSs may differ
# (e.g. UTM for Sentinel bands), but the footprint we inherit is always WGS84.
_ITEM_CRS = "EPSG:4326"


def _safe_url(url: str) -> str:
    """Reduce a URL to scheme://host/path for safe inclusion in messages.

    Asset hrefs can be presigned (S3 ``X-Amz-Signature``/``X-Amz-Credential``
    in the query string, or ``user:pass@`` userinfo). Tool errors land in the
    model transcript and the UI, so the full URL must never appear there —
    ``httpx.HTTPStatusError`` already embeds it, and 403 (an expired presigned
    URL) is precisely the most likely failure. Keep host and path, which is
    what makes an error diagnosable, and drop everything that can carry a
    secret.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return "<unparseable url>"
    if not parts.hostname:
        return "<no host>"
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{parts.hostname}{port}{parts.path}"


def _safe_http_error(e: httpx.HTTPError) -> str:
    """Describe an httpx error without leaking the URL it carries.

    ``HTTPStatusError`` stringifies to a message containing the full request
    URL, so it is rebuilt from the status code instead. Other ``HTTPError``
    subclasses (transport failures) carry only an OS-level reason, which is
    safe and worth surfacing.
    """
    if isinstance(e, httpx.HTTPStatusError):
        return f"HTTP {e.response.status_code}"
    return f"{type(e).__name__}: {e}"


def register_download_tool(app: FangornMCP) -> None:
    """Register the DownloadAsset tool on the MCP server.

    Takes the app rather than importing it so the lifespan can register this
    before deciding the tool_mode branch; ``tool_scope`` is imported lazily
    inside the handler to avoid a circular import with ``fangorn.roots.geospatial.stac.app``.
    """

    @app.tool(
        name="DownloadAsset",
        description=(
            "Download a single asset (e.g. a GeoTIFF/COG band, or thumbnail) "
            "from a STAC item into workspace storage as a binary object.\n\n"
            "Use this after discovering an item (via a collection query or "
            "GetItem) to harvest one of its assets for downstream processing. "
            "The result is an opaque binary object carrying the item's "
            "footprint and a lineage link to the dataset it came from; it is "
            "not directly queryable — a raster processing tool turns it into "
            "analyzable data. Large assets are rejected to protect the server; "
            "prefer harvesting one asset at a time.\n\n"
            "For VECTOR or spatial-tabular assets (GeoJSON, FlatGeobuf, "
            "GeoPackage, KML, Shapefile zip, Parquet, CSV) use LoadVectorAsset "
            "instead — it produces a dataset that can be shown on the map."
        ),
        annotations=MCPToolAnnotations(
            readOnlyHint=False,
            # NOT idempotent: every call mints a new dataset id and writes a
            # fresh S3 object, so repeated identical calls accumulate BLOBs
            # rather than converging on one. The source fetch is read-only,
            # but the workspace write is not.
            idempotentHint=False,
        ),
    )
    async def download_asset(
        ctx: Context,
        collection_id: str = Field(
            description="Collection ID the item belongs to",
        ),
        item_id: str = Field(
            description="Item ID whose asset should be downloaded",
        ),
        asset_key: str = Field(
            description=(
                "Key of the asset to download from the item's assets map "
                "(e.g. 'visual', 'thumbnail', 'B04'). Inspect the item via "
                "GetItem or a collection query to see available asset keys."
            ),
        ),
        output_title: str | None = Field(
            default=None,
            description="Human-readable title for the harvested object (default: item and asset)",
        ),
        dataset_id: str | None = Field(
            default=None,
            description=(
                "ID of the discovery dataset that surfaced this item. Recorded "
                "as lineage (parent) on the harvested object. Optional but "
                "recommended so provenance links back to the search results."
            ),
        ),
    ) -> list[TextContent]:
        """Stream a STAC asset into storage as a BLOB."""
        from fangorn.roots.geospatial.stac.app import tool_scope  # noqa: PLC0415

        output_title = output_title or f"{item_id} ({asset_key})"

        async with tool_scope(ctx) as tc:
            with logger.contextualize(**tc.log_context()):
                logger.info(
                    f"DownloadAsset: {collection_id}/{item_id} "
                    f"asset={asset_key} -> {output_title}"
                )

                # Resolve the asset href authoritatively from the item itself
                # (rather than trusting a persisted asset_<key>_href column,
                # whose naming is per-collection dynamic).
                try:
                    item = await tc.stac.get_item(collection_id, item_id)
                except httpx.HTTPStatusError as e:
                    tc.raise_error(
                        f"Item '{item_id}' not found in collection "
                        f"'{collection_id}': {_safe_http_error(e)}",
                        ErrorCode.DATA_UNAVAILABLE,
                    )

                assets = item.get("assets", {})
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

                # MIME: prefer the asset's declared type, fall back to the
                # stream's content-type, then octet-stream.
                asset_mime = asset.get("type")

                # Item footprint → spatial extent (EPSG:4326). bbox is [minLon,
                # minLat, maxLon, maxLat] per STAC; skip if malformed.
                bbox = item.get("bbox")
                extent = (
                    [float(v) for v in bbox]
                    if isinstance(bbox, list) and len(bbox) == 4
                    else None
                )

                parent_ids = [dataset_id] if dataset_id else []

                try:
                    async with tc.stac.stream_asset(href) as (
                        chunks,
                        stream_mime,
                        content_length,
                    ):
                        mime_type = (
                            asset_mime or stream_mime or "application/octet-stream"
                        )
                        workspace_object = WorkspaceObject(
                            id=tc.tool_call_id,
                            workspace_id=tc.workspace_id,
                            title=output_title,
                            description=(
                                f"Asset '{asset_key}' harvested from "
                                f"{collection_id}/{item_id}"
                            ),
                            structure=DataStructure.BLOB,
                            mime_type=mime_type,
                            location="",
                            dimensions=Dimensions(
                                spatial=SpatialInfo(crs=_ITEM_CRS, extent=extent)
                            )
                            if extent
                            else None,
                            provenance=ObjectProvenance(
                                source=tc.storage.source_name,
                                parent_ids=parent_ids,
                                transformation=f"stac_download:{asset_key}",
                            ),
                        )

                        summary = (
                            f"Harvested asset '{asset_key}' from "
                            f"{collection_id}/{item_id} as a binary object "
                            f"({mime_type})."
                        )

                        return await tc.storage.persist_blob(
                            ctx,
                            chunks,
                            workspace_object,
                            summary,
                            mime_type=mime_type,
                            max_bytes=tc.config.max_download_bytes,
                            content_length=content_length,
                        )
                except BlobTooLargeError as e:
                    tc.raise_error(str(e), ErrorCode.INVOCATION_ERROR)
                except AssetUrlNotAllowed as e:
                    # A refusal, not a transport failure: the catalog pointed at
                    # something we will not fetch. Message is already sanitized.
                    tc.raise_error(str(e), ErrorCode.INVOCATION_ERROR)
                except httpx.HTTPError as e:
                    # Never interpolate the raw href — it may be presigned.
                    tc.raise_error(
                        f"Failed to download asset '{asset_key}' from "
                        f"{_safe_url(href)}: {_safe_http_error(e)}",
                        ErrorCode.SERVER_UNREACHABLE,
                    )

    logger.debug("Registered DownloadAsset tool")
