"""Size-capped, adaptively sized paging for connector ingest.

A page's memory cost follows its size in bytes, not its feature count: one
polygon-heavy page of 100 features can be 0.1 MB or 22 MB of GeoJSON, and
parsing it costs about ten times that. These helpers bound what any one page
can cost, so a connector's peak memory follows the cap rather than the data:

- ``read_capped`` streams a response and abandons it past a byte cap, before
  anything is parsed.
- ``fetch_page_capped`` re-requests an abandoned page with half the features,
  down to one; a single feature may use ``SINGLE_FEATURE_BYTE_FACTOR`` times the
  cap, since it cannot be split, and past that the call fails with
  ``UPSTREAM_TOO_LARGE``.
- ``next_page_size`` sizes the next page from the coordinate count of the last
  one, starting at ``SLOW_START_PAGE_SIZE`` and at most doubling, so re-requests
  stay rare.

Shared by the OGC connector today; ESRI and STAC are meant to adopt it. See
``docs/adrs/2026/q4/bounded-connector-ingest.md``.
"""

from collections.abc import Awaitable, Callable
from typing import TypeVar

import httpx
from pydantic import BaseModel, Field

from fangorn.heartwood.exceptions import ErrorCode, FangornError
from fangorn.heartwood.logging import logger

# Adaptive paging starts small and at most doubles per page, so a dense run of
# polygons right after a light first page cannot land as one huge page.
SLOW_START_PAGE_SIZE = 10
MAX_PAGE_GROWTH = 2
# A single feature may exceed the per-page byte cap by this factor before the
# call is refused: one feature cannot be split across pages.
SINGLE_FEATURE_BYTE_FACTOR = 8
# Keep a logged URL short; the query string can be long.
_LOGGED_URL_CHARS = 120

T = TypeVar("T")


class ResponseTooLargeError(FangornError):
    """A response body exceeded the caller's byte cap.

    Raised while the body is still streaming, before it is parsed, so an
    oversized page costs at most the cap in memory. ``fetch_page_capped``
    catches it and re-requests the page smaller; it reaches the caller only
    when a single feature exceeds the relaxed cap.
    """

    error_code = ErrorCode.UPSTREAM_TOO_LARGE

    def __init__(self, url: str, size: int, max_bytes: int) -> None:
        """Initialize the error.

        Args:
            url: The URL whose response was abandoned.
            size: Bytes read (or declared) when the response was abandoned.
            max_bytes: The cap it exceeded.
        """
        self.url = url
        self.size = size
        self.max_bytes = max_bytes
        super().__init__(
            f"Response from {url[:_LOGGED_URL_CHARS]} exceeded {max_bytes:,} "
            f"bytes ({size:,}+ read). A single feature is too large for one "
            "page: narrow the query (a tighter location or filter).",
            details={"size": size, "max_bytes": max_bytes},
        )


class PagingStats(BaseModel):
    """What one paged query read, filled in as it pages.

    The caller passes an instance in and inspects it after the pages are
    consumed; a pager is a generator, so it cannot return this directly.
    """

    pages: int = 0
    features: int = 0
    vertices: int = 0
    page_refetches: int = Field(
        default=0,
        description="Pages re-requested smaller after exceeding the byte cap",
    )
    last_id: str | None = Field(
        default=None,
        description="Id of the last feature read: where a continuation anchors",
    )
    source_changed: bool = Field(
        default=False,
        description=(
            "Paging stopped because a page did not start just after the "
            "feature the previous one ended on: features were added or removed "
            "ahead of the offset, so reading on would skip or repeat some"
        ),
    )


async def read_capped(
    client: httpx.AsyncClient, request: httpx.Request, max_bytes: int
) -> httpx.Response:
    """Send a request, streaming the body and abandoning it past ``max_bytes``.

    The declared ``Content-Length`` is checked first, so an honest oversized
    response is refused without reading it; otherwise the decoded body is
    counted as it arrives.

    Args:
        client: The pooled httpx client.
        request: The built request.
        max_bytes: Body size above which the response is abandoned.

    Returns:
        A fully read response whose body is at most ``max_bytes``.

    Raises:
        ResponseTooLargeError: If the body exceeds ``max_bytes``.
    """
    url = str(request.url)
    response = await client.send(request, stream=True)
    try:
        declared = response.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > max_bytes:
            raise ResponseTooLargeError(url, int(declared), max_bytes)
        chunks: list[bytes] = []
        size = 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > max_bytes:
                raise ResponseTooLargeError(url, size, max_bytes)
            chunks.append(chunk)
    finally:
        await response.aclose()
    # The body is already decoded, so drop the encoding headers that would make
    # httpx decode it a second time.
    headers = [
        (k, v)
        for k, v in response.headers.multi_items()
        if k.lower() not in ("content-encoding", "content-length")
    ]
    return httpx.Response(
        status_code=response.status_code,
        headers=headers,
        content=b"".join(chunks),
        request=request,
    )


async def fetch_page_capped(
    fetch: Callable[[int, int | None], Awaitable[T]],
    *,
    size: int,
    max_bytes: int | None,
    stats: PagingStats,
    source: str,
) -> tuple[T, int]:
    """Fetch one page under the byte cap, halving its size until it fits.

    A page over ``max_bytes`` is abandoned mid-stream and re-requested with
    half the features. At one feature the cap is relaxed once to
    ``SINGLE_FEATURE_BYTE_FACTOR`` times itself; past that the call is refused.

    Args:
        fetch: Fetches a page of ``(size, max_bytes)`` and raises
            ``ResponseTooLargeError`` when the body passes ``max_bytes``.
        size: Requested feature count.
        max_bytes: The page byte cap; None fetches uncapped, once.
        stats: Paging stats; ``page_refetches`` counts each retry.
        source: What is being paged (a layer name), for the log line.

    Returns:
        The page and the feature count it was fetched with.

    Raises:
        ResponseTooLargeError: If one feature exceeds the relaxed cap.
    """
    cap = max_bytes
    while True:
        try:
            return await fetch(size, cap), size
        except ResponseTooLargeError as e:
            if max_bytes is None:
                raise
            if size > 1:
                size = max(1, size // 2)
            elif cap == max_bytes:
                cap = max_bytes * SINGLE_FEATURE_BYTE_FACTOR
            else:
                raise
            stats.page_refetches += 1
            logger.info(
                "Page over the byte cap, re-requesting smaller",
                source=source,
                bytes_read=e.size,
                max_bytes=e.max_bytes,
                next_size=size,
                next_max_bytes=cap,
            )


def next_page_size(
    page_size: int,
    page_features: int,
    page_vertices: int,
    vertex_target: int | None,
) -> int:
    """Size the next page so its vertices land near ``vertex_target``.

    Uses the vertex density of the page just read, growing at most
    ``MAX_PAGE_GROWTH`` times per page; a layer of points or small polygons
    ramps up to the full ``page_size`` within a few pages.

    Args:
        page_size: The configured (maximum) page size.
        page_features: Features in the page just read.
        page_vertices: Geometry vertices in the page just read.
        vertex_target: Target vertices per page; None keeps ``page_size``.

    Returns:
        The next page's feature count, between 1 and ``page_size``.
    """
    if vertex_target is None or not page_features:
        return page_size
    ceiling = min(page_size, page_features * MAX_PAGE_GROWTH)
    if not page_vertices:
        return ceiling
    per_feature = page_vertices / page_features
    return max(1, min(ceiling, int(vertex_target / per_feature)))


def count_vertices(features: list[dict]) -> int:
    """Count geometry coordinate positions across GeoJSON features.

    The memory a page costs scales with its vertices (each becomes Python
    floats, then Arrow buffers), not its feature count: one hazard polygon can
    outweigh a hundred points.

    Args:
        features: Raw GeoJSON feature dicts.

    Returns:
        Total coordinate positions in the features' geometries.
    """
    total = 0
    for feature in features:
        geometry = feature.get("geometry") or {}
        stack = [geometry.get("coordinates")]
        stack.extend(g.get("coordinates") for g in geometry.get("geometries") or [])
        while stack:
            node = stack.pop()
            if not node or not isinstance(node, list):
                continue
            if isinstance(node[0], (int, float)):
                total += 1
            else:
                stack.extend(node)
    return total
