"""Async STAC API client.

Wraps the STAC API (OGC Features + STAC search extension) using httpx.
All coordinates follow [longitude, latitude] order (GeoJSON convention).
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import parse_qs, urlparse

import anyio
import httpx

from fangorn.heartwood.logging import logger

# Only these schemes may be fetched for an asset. Asset hrefs are
# catalog-controlled, and httpx/its transports understand more than HTTP —
# ``file://`` would read the pod filesystem. An allowlist keeps a hostile or
# misconfigured catalog from turning "download this asset" into a local read.
_ALLOWED_ASSET_SCHEMES = frozenset({"http", "https"})

# Redirects are followed manually (see ``stream_asset``) so every hop is
# revalidated; this caps the chain the way httpx's own ``max_redirects`` would.
_MAX_ASSET_REDIRECTS = 5


class AssetUrlNotAllowed(Exception):
    """An asset href points somewhere we refuse to fetch.

    Raised for a non-HTTP scheme, a missing host, or a host that resolves into
    private/loopback/link-local space. Distinct from ``httpx`` errors so the
    caller can map it to a validation failure rather than a transport failure.
    """


def _is_blocked_address(host: str) -> bool:
    """True if host resolves to any address we refuse to connect to.

    Blocks loopback, RFC1918/private, link-local (notably 169.254.169.254 —
    the EC2 IMDS endpoint), reserved, and unspecified ranges. A hostname can
    hold several records, so *every* resolved address must be public: checking
    only the first would let a multi-record name slip an internal address past
    the guard.

    Fails closed — a name that cannot be resolved is treated as blocked, since
    we cannot show it is safe. Note this leaves a TOCTOU window (DNS could
    return a different answer for the connection than for this check); closing
    it fully means pinning the socket to a vetted IP, which is more machinery
    than a catalog-trust boundary warrants.
    """
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return True

    for info in infos:
        try:
            addr = ipaddress.ip_address(info[4][0])
        except ValueError:
            return True
        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_reserved
            or addr.is_unspecified
            or addr.is_multicast
        ):
            return True
    return False


class StacClient:
    """Async HTTP client for a STAC-compliant catalog API."""

    def __init__(
        self,
        catalog_url: str,
        timeout: float = 30.0,
        cert: tuple[str, str] | None = None,
    ) -> None:
        self._base_url = catalog_url.rstrip("/")
        self._timeout = timeout
        self._cert = cert
        # Host the mTLS cert belongs to. The cert is issued for the catalog, so
        # it is attached only when the asset lives on the catalog's own host —
        # never presented to an arbitrary redirect target.
        self._catalog_host = httpx.URL(self._base_url).host
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=timeout,
            headers={"Accept": "application/geo+json, application/json"},
            cert=cert,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _validate_asset_url(self, url: httpx.URL) -> None:
        """Reject an asset URL we refuse to fetch.

        The DNS lookup runs in a worker thread: ``getaddrinfo`` is blocking, and
        a slow or unreachable resolver would otherwise stall the event loop for
        every concurrent request this pod is serving.

        Raises:
            AssetUrlNotAllowed: Non-HTTP scheme, no host, or a host that
                resolves into private/loopback/link-local space.
        """
        if url.scheme not in _ALLOWED_ASSET_SCHEMES:
            raise AssetUrlNotAllowed(
                f"Asset URL scheme '{url.scheme}' is not allowed; "
                f"only {sorted(_ALLOWED_ASSET_SCHEMES)} are fetchable."
            )
        if not url.host:
            raise AssetUrlNotAllowed("Asset URL has no host.")

        host = url.host
        if await anyio.to_thread.run_sync(_is_blocked_address, host):
            raise AssetUrlNotAllowed(
                f"Asset URL host '{host}' resolves to a non-public or "
                "unresolvable address and will not be fetched."
            )

    def _cert_for(self, url: httpx.URL) -> tuple[str, str] | None:
        """Return the mTLS cert only when url is on the catalog's own host."""
        if self._cert and url.host == self._catalog_host:
            return self._cert
        return None

    @asynccontextmanager
    async def stream_asset(
        self,
        href: str,
        *,
        chunk_size: int = 1024 * 1024,
    ) -> AsyncIterator[tuple[AsyncIterator[bytes], str | None, int | None]]:
        """Stream a binary asset from its absolute href.

        Asset hrefs point anywhere — a cloud object store, a different host
        than the catalog — so this uses a dedicated client with no
        ``base_url`` and a binary ``Accept`` header (the catalog client sets
        ``application/geo+json``, wrong for binary).

        ``href`` must be **absolute**. There is deliberately no ``base_url``,
        so a relative href cannot be resolved here and is rejected by the
        scheme check. Resolving one correctly needs the item's own URL (what
        STAC says relative asset hrefs are relative to), which a POST
        ``/search`` response does not give us — only the item body.

        Because ``href`` is catalog-controlled, it is treated as untrusted:
        every URL is scheme/host-validated before connecting, redirects are
        followed **manually** so each hop is revalidated (a server-supplied
        ``Location`` is no more trusted than the original href), and the mTLS
        cert is attached only for the catalog's own host so it is never
        presented cross-origin.

        Yields ``(byte_iterator, content_type, content_length)`` for the
        duration of the ``async with`` block; the connection is held open
        while the caller consumes the iterator and closed on exit. Bytes are
        never fully buffered here — the caller (``persist_blob``) streams them
        to storage.

        Args:
            href: Absolute asset URL (http/https, public host).
            chunk_size: Bytes per yielded chunk.

        Raises:
            AssetUrlNotAllowed: The URL, or a redirect hop, is not fetchable —
                including a relative href, which has no scheme.
            httpx.HTTPStatusError: On a non-2xx, non-redirect response.
        """
        url = httpx.URL(href)
        await self._validate_asset_url(url)

        for _ in range(_MAX_ASSET_REDIRECTS + 1):
            # A fresh client per hop. ``cert`` is a client-level (transport)
            # setting in httpx, not per-request, so host-scoping the cert means
            # rebuilding the client whenever the host may have changed.
            # follow_redirects=False: httpx would otherwise chase Location
            # itself, skipping per-hop validation and carrying the cert along.
            client = httpx.AsyncClient(
                timeout=self._timeout,
                cert=self._cert_for(url),
                headers={"Accept": "*/*"},
                follow_redirects=False,
            )
            resp: httpx.Response | None = None
            try:
                resp = await client.send(client.build_request("GET", url), stream=True)
                if resp.has_redirect_location:
                    # Relative Location values are legal, so resolve against
                    # the URL we just requested before revalidating.
                    url = url.join(resp.headers["location"])
                    await self._validate_asset_url(url)
                    continue

                resp.raise_for_status()
                content_type = resp.headers.get("content-type")
                length_header = resp.headers.get("content-length")
                content_length = (
                    int(length_header)
                    if length_header and length_header.isdigit()
                    else None
                )
                yield (
                    resp.aiter_bytes(chunk_size),
                    content_type,
                    content_length,
                )
                return
            finally:
                if resp is not None:
                    await resp.aclose()
                await client.aclose()

        raise AssetUrlNotAllowed(
            f"Asset URL exceeded {_MAX_ASSET_REDIRECTS} redirects."
        )

    async def get_catalog(self) -> dict[str, Any]:
        """Get the catalog root (landing page)."""
        resp = await self._client.get("/")
        resp.raise_for_status()
        return resp.json()

    async def list_collections(
        self,
        *,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """List available collections in the catalog."""
        collections: list[dict[str, Any]] = []
        url = "/collections"
        params: dict[str, Any] = {"limit": min(limit, 200)}

        while url and len(collections) < limit:
            resp = await self._client.get(url, params=params)
            resp.raise_for_status()
            data = resp.json()

            collections.extend(data.get("collections", []))

            # Follow next link for pagination (httpx resolves relative URLs
            # against base_url automatically)
            url = None
            params = {}
            for link in data.get("links", []):
                if link.get("rel") == "next":
                    url = link["href"]
                    break

        return collections[:limit]

    async def get_collection(self, collection_id: str) -> dict[str, Any]:
        """Get metadata for a specific collection."""
        resp = await self._client.get(f"/collections/{collection_id}")
        resp.raise_for_status()
        return resp.json()

    async def list_items(
        self,
        collection_id: str,
        *,
        limit: int = 20,
        bbox: list[float] | None = None,
        datetime_range: str | None = None,
    ) -> list[dict[str, Any]]:
        """List items within a collection, optionally filtered."""
        params: dict[str, Any] = {"limit": min(limit, 100)}
        if bbox:
            params["bbox"] = ",".join(str(v) for v in bbox)
        if datetime_range:
            params["datetime"] = datetime_range

        resp = await self._client.get(
            f"/collections/{collection_id}/items",
            params=params,
        )
        resp.raise_for_status()
        data = resp.json()
        return data.get("features", [])

    async def get_item(
        self,
        collection_id: str,
        item_id: str,
    ) -> dict[str, Any]:
        """Get a specific item by ID."""
        resp = await self._client.get(f"/collections/{collection_id}/items/{item_id}")
        resp.raise_for_status()
        return resp.json()

    async def search(
        self,
        *,
        bbox: list[float] | None = None,
        intersects: dict[str, Any] | None = None,
        datetime_range: str | None = None,
        collections: list[str] | None = None,
        query: dict[str, Any] | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Cross-collection search (POST /search) with full pagination.

        Follows ``next`` links to accumulate up to ``limit`` features.
        Returns a synthetic FeatureCollection with all gathered features
        and the ``numberMatched`` from the first response (if available).

        Args:
            bbox: Bounding box [minLon, minLat, maxLon, maxLat].
            intersects: GeoJSON geometry for spatial intersection.
            datetime_range: ISO 8601 datetime range (e.g. "2024-01-01/2024-01-31").
            collections: Filter to specific collection IDs.
            query: Additional STAC query parameters.
            limit: Maximum items to return.
        """
        page_size = min(limit, 100)
        body: dict[str, Any] = {"limit": page_size}
        if bbox:
            body["bbox"] = bbox
        if intersects:
            body["intersects"] = intersects
        if datetime_range:
            body["datetime"] = datetime_range
        if collections:
            body["collections"] = collections
        if query:
            body["query"] = query

        logger.debug(f"STAC search: {body}")

        all_features: list[dict[str, Any]] = []
        number_matched: int | None = None

        resp = await self._client.post("/search", json=body)
        resp.raise_for_status()
        data = resp.json()

        all_features.extend(data.get("features", []))
        number_matched = data.get("numberMatched") or data.get("context", {}).get(
            "matched"
        )

        while len(all_features) < limit:
            next_body = self._extract_next_post_body(data, body)
            if next_body is None:
                break

            resp = await self._client.post("/search", json=next_body)
            resp.raise_for_status()
            data = resp.json()

            page_features = data.get("features", [])
            if not page_features:
                break
            all_features.extend(page_features)

        all_features = all_features[:limit]

        return {
            "type": "FeatureCollection",
            "features": all_features,
            "numberMatched": number_matched,
        }

    @staticmethod
    def _extract_next_post_body(
        response_data: dict[str, Any],
        original_body: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Extract the next page POST body from STAC search response links.

        STAC APIs signal pagination via a ``rel=next`` link. For POST search,
        the link may include a ``body`` (merge fields) or a ``token``/``next``
        query parameter that should be added to the original body.
        """
        for link in response_data.get("links", []):
            if link.get("rel") != "next":
                continue

            # Some APIs provide a merge body directly
            if "body" in link:
                return {**original_body, **link["body"]}

            # Others encode the token in the href as a query param
            href = link.get("href", "")
            if "token=" in href or "next=" in href:
                parsed = urlparse(href)
                params = parse_qs(parsed.query)
                next_body = dict(original_body)
                if "token" in params:
                    next_body["token"] = params["token"][0]
                elif "next" in params:
                    next_body["token"] = params["next"][0]
                return next_body

            # If just an href with method=POST, use original body
            # (some catalogs just repeat the endpoint — no more pages)
            if link.get("method", "GET").upper() == "POST":
                merge = link.get("merge", {})
                if merge:
                    return {**original_body, **merge}

            return None  # Has next link but cannot determine body

        return None  # No next link found
