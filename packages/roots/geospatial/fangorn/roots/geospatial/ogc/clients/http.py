"""Shared HTTP client for OGC services.

This module provides a reusable async HTTP client with connection pooling,
configurable timeouts, and request logging using heartwood logger.
"""

import uuid
from typing import Any

import httpx

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.logging import logger
from fangorn.roots.core.paging import read_capped
from fangorn.roots.geospatial.ogc.models.exceptions import WFSConnectionError
from fangorn.roots.geospatial.ogc.models.types import RequestMethod

# Query parameter carrying a unique value on a ``fresh`` GET. Servers ignore
# unknown KVP parameters (checked on GeoServer and ArcGIS WFSServer), while a
# CDN keys its cache on the whole query string, so every such GET misses it.
CACHE_BUST_PARAM = "_nocache"


class OGCHTTPClient:
    """Async HTTP client for OGC service requests.

    Provides connection pooling, configurable timeouts, and structured
    logging for all HTTP requests to OGC services.

    Args:
        timeout: Request timeout in seconds.
        verify_ssl: Whether to verify SSL certificates.
        cert: Optional client certificate tuple (cert_path, key_path).
        max_connections: Maximum number of concurrent connections.
        max_keepalive: Maximum number of keepalive connections.
        bypass_cdn_cache: Add a unique ``_nocache`` parameter to GETs sent with
            ``fresh=True``, so they reach the server instead of a CDN copy.

    Example:
        async with OGCHTTPClient(timeout=60) as client:
            response = await client.get("http://wfs.example.com/ows", params={...})
    """

    def __init__(
        self,
        timeout: float = TIMEOUTS.external_operation,
        verify_ssl: bool = True,
        cert: tuple[str, str] | None = None,
        max_connections: int = 100,
        max_keepalive: int = 20,
        bypass_cdn_cache: bool = False,
    ):
        self.timeout = timeout
        self.verify_ssl = verify_ssl
        self.cert = cert
        self.max_connections = max_connections
        self.max_keepalive = max_keepalive
        self.bypass_cdn_cache = bypass_cdn_cache
        self._client: httpx.AsyncClient | None = None

    async def _ensure_client(self) -> httpx.AsyncClient:
        """Ensure the HTTP client is initialized.

        Returns:
            The initialized httpx.AsyncClient instance.
        """
        if self._client is None:
            self._client = httpx.AsyncClient(
                verify=self.verify_ssl,
                cert=self.cert,
                timeout=self.timeout,
                limits=httpx.Limits(
                    max_keepalive_connections=self.max_keepalive,
                    max_connections=self.max_connections,
                    keepalive_expiry=30.0,
                ),
                follow_redirects=True,
            )
        return self._client

    async def close(self) -> None:
        """Close the HTTP client and release resources."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> "OGCHTTPClient":
        await self._ensure_client()
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()

    async def request(
        self,
        method: RequestMethod,
        url: str,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | str | None = None,
        headers: dict[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> httpx.Response:
        """Make an HTTP request.

        Args:
            method: HTTP method (GET or POST).
            url: Request URL.
            params: URL query parameters.
            data: Request body (dict for form data, str for raw body).
            headers: Additional request headers.
            max_bytes: Abandon the response once its body exceeds this many
                bytes, before it is parsed. None reads it whole.

        Returns:
            The HTTP response.

        Raises:
            WFSConnectionError: If the request fails.
            ResponseTooLargeError: If the body exceeds ``max_bytes``.
        """
        client = await self._ensure_client()

        request_headers = dict(headers) if headers else {}

        logger.debug(
            "OGC HTTP Request",
            method=method.value,
            url=url,
            params=params,
        )

        try:
            request_args = {
                "method": method.value,
                "url": url,
                "params": params,
                "data": data,
                "headers": request_headers,
            }
            response = await (
                client.request(**request_args)
                if max_bytes is None
                else read_capped(
                    client, client.build_request(**request_args), max_bytes
                )
            )
            response.raise_for_status()

            logger.debug(
                "OGC HTTP Response",
                method=method.value,
                url=url,
                status_code=response.status_code,
            )

            return response

        except httpx.TimeoutException as e:
            logger.error(
                "OGC HTTP Timeout",
                method=method.value,
                url=url,
                timeout=self.timeout,
            )
            raise WFSConnectionError(
                f"Request timed out after {self.timeout}s: {url}"
            ) from e

        except httpx.HTTPStatusError as e:
            logger.error(
                "OGC HTTP Error",
                method=method.value,
                url=url,
                status_code=e.response.status_code,
                response_text=e.response.text[:500],
            )
            raise WFSConnectionError(
                f"HTTP {e.response.status_code} error: {url}"
            ) from e

        except httpx.RequestError as e:
            logger.error(
                "OGC HTTP Connection Error",
                method=method.value,
                url=url,
                error=str(e),
            )
            raise WFSConnectionError(f"Connection error: {url} - {e}") from e

    async def get(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        max_bytes: int | None = None,
        fresh: bool = False,
    ) -> httpx.Response:
        """Make a GET request.

        Args:
            url: Request URL.
            params: URL query parameters.
            headers: Additional request headers.
            max_bytes: Abandon the response past this many body bytes.
            fresh: Read past any CDN cache in front of the server (when
                ``bypass_cdn_cache`` is on). Use it for reads whose answer
                must be current, such as feature pages and counts; a CDN
                ignores ``Cache-Control: no-store`` but not the query string.

        Returns:
            The HTTP response.
        """
        if fresh and self.bypass_cdn_cache:
            nonce = {CACHE_BUST_PARAM: uuid.uuid4().hex}
            if params:
                params = {**params, **nonce}
            else:
                # httpx replaces a URL's query with ``params``, so a full
                # ``next`` link carries the nonce in the URL itself.
                url = str(httpx.URL(url).copy_merge_params(nonce))
        return await self.request(
            method=RequestMethod.GET,
            url=url,
            params=params,
            headers=headers,
            max_bytes=max_bytes,
        )

    async def post(
        self,
        url: str,
        data: dict[str, Any] | str | None = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> httpx.Response:
        """Make a POST request.

        Args:
            url: Request URL.
            data: Request body.
            params: URL query parameters.
            headers: Additional request headers.
            max_bytes: Abandon the response past this many body bytes.

        Returns:
            The HTTP response.
        """
        return await self.request(
            method=RequestMethod.POST,
            url=url,
            params=params,
            data=data,
            headers=headers,
            max_bytes=max_bytes,
        )
