"""HTTP client for OpenSearch/Elasticsearch APIs.

Handles query construction, authentication, retries, and response parsing.
Uses a persistent httpx AsyncClient for connection pooling efficiency.
"""

import asyncio
from typing import Any

import httpx
from httpx import AsyncClient, Limits, Timeout

from fangorn.roots.connectors.opensearch.clients.auth.base import AuthProvider
from fangorn.roots.connectors.opensearch.config import OpenSearchConfig
from fangorn.roots.connectors.opensearch.models.exceptions import (
    OpenSearchAuthError,
    OpenSearchNetworkError,
    OpenSearchQueryError,
)


class OpenSearchClient:
    """Async client for querying OpenSearch/Elasticsearch APIs.

    Uses a persistent httpx AsyncClient with connection pooling.

    Args:
        config: Connector configuration.
        auth_provider: Authentication provider instance.
    """

    def __init__(self, config: OpenSearchConfig, auth_provider: AuthProvider):
        self.config = config
        self.auth_provider = auth_provider
        self._base_url = config.endpoint_url.rstrip("/")
        self._search_path = config.search_path
        self._timeout = config.request_timeout
        self._max_retries = config.max_retries

        self._client = AsyncClient(
            timeout=Timeout(config.request_timeout),
            limits=Limits(max_connections=10, max_keepalive_connections=5),
            verify=True,
            follow_redirects=True,
        )

    async def close(self) -> None:
        """Close the HTTP client and release resources."""
        if self._client:
            await self._client.aclose()

    def build_query(
        self,
        keyword: str | None = None,
        type_filter: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        bbox: list[float] | None = None,
    ) -> dict:
        """Build an OpenSearch DSL query from structured parameters.

        Args:
            keyword: Lucene query string for full-text search.
            type_filter: Exact match on the configured type field.
            date_from: Start date for range filter (ISO or ES syntax).
            date_to: End date for range filter.
            bbox: Bounding box [minLon, minLat, maxLon, maxLat].

        Returns:
            OpenSearch query dict (the "query" field content).
        """
        if keyword:
            return {"query_string": {"query": keyword}}

        filters: list[dict] = []

        if type_filter:
            filters.append({"term": {self.config.type_field: type_filter}})

        if date_from or date_to:
            range_filter: dict[str, str] = {}
            if date_from:
                range_filter["gte"] = date_from
            if date_to:
                range_filter["lte"] = date_to
            filters.append({"range": {self.config.time_field: range_filter}})

        if bbox and len(bbox) == 4:
            filters.append({
                "geo_bounding_box": {
                    self.config.geo_field: {
                        "top_left": {"lon": bbox[0], "lat": bbox[3]},
                        "bottom_right": {"lon": bbox[2], "lat": bbox[1]},
                    }
                }
            })

        if filters:
            return {"bool": {"filter": filters}}
        return {"match_all": {}}

    async def search(
        self,
        query: dict,
        size: int = 100,
    ) -> dict[str, Any]:
        """Execute a search query against the configured endpoint.

        For OpenSearch format: POST with JSON body.
        For GET-params format: GET with query parameters.

        Args:
            query: OpenSearch DSL query dict (or params dict for GET-based APIs).
            size: Maximum number of results.

        Returns:
            Raw response dict from the API.

        Raises:
            OpenSearchNetworkError: On transport/HTTP errors after retries.
            OpenSearchAuthError: On authentication failures.
            OpenSearchQueryError: On query syntax errors (400).
        """
        url = f"{self._base_url}{self._search_path}"

        if self.config.response_format == "get_params":
            # GET-based API: send query as URL parameters
            params = self._build_get_params(query, size)
            return await self._get_with_params(url, params)

        # Standard OpenSearch: POST with JSON body
        body = {"query": query, "size": min(size, self.config.max_results)}
        return await self._post(url, body)

    async def search_raw_lucene(
        self,
        lucene_query: str,
        size: int = 100,
    ) -> dict[str, Any]:
        """Execute a raw Lucene query string.

        Args:
            lucene_query: Lucene query syntax string.
            size: Maximum number of results.

        Returns:
            Raw response dict from the API.
        """
        query = {"query_string": {"query": lucene_query}}
        return await self.search(query, size=size)

    async def get_mapping(self) -> dict[str, Any]:
        """Get the index mapping (field names and types).

        Returns:
            Mapping dict from the API, or empty dict if not supported.
        """
        url = f"{self._base_url}/_mapping"
        try:
            return await self._get(url)
        except Exception:
            return {}

    async def _post(self, url: str, body: dict) -> dict[str, Any]:
        """Make an authenticated POST request with retry.

        Args:
            url: Full URL to POST to.
            body: JSON request body.

        Returns:
            Parsed JSON response.
        """
        last_error: Exception | None = None

        for attempt in range(self._max_retries):
            try:
                if attempt > 0:
                    backoff = min(2**attempt * 0.5, 10.0)
                    await asyncio.sleep(backoff)

                auth_headers = await self.auth_provider.get_auth_headers()
                headers = {
                    **auth_headers,
                    "Content-Type": "application/json",
                }

                response = await self._client.post(url, json=body, headers=headers)

                _raise_for_auth(response)

                if response.status_code == 400:
                    raise OpenSearchQueryError(
                        f"Query error (400): {response.text[:500]}"
                    )

                if response.status_code == 429:
                    last_error = OpenSearchNetworkError(
                        url=url, message="Rate limited (429)", status_code=429
                    )
                    continue

                if response.status_code >= 500:
                    last_error = OpenSearchNetworkError(
                        url=url,
                        message=f"HTTP {response.status_code}",
                        status_code=response.status_code,
                    )
                    continue

                response.raise_for_status()
                return response.json()

            except (OpenSearchAuthError, OpenSearchQueryError):
                raise

            except httpx.TimeoutException:
                last_error = OpenSearchNetworkError(
                    url=url, message="Request timed out"
                )
                continue

            except httpx.RequestError as e:
                last_error = OpenSearchNetworkError(
                    url=url, message=f"Network error: {e}"
                )
                continue

        if last_error:
            raise last_error
        raise OpenSearchNetworkError(url=url, message="All retries exhausted")

    async def _get(self, url: str) -> dict[str, Any]:
        """Make an authenticated GET request."""
        auth_headers = await self.auth_provider.get_auth_headers()
        response = await self._client.get(url, headers=auth_headers)
        response.raise_for_status()
        return response.json()

    def _build_get_params(self, query: dict, size: int) -> dict[str, str]:
        """Convert an OpenSearch-style query dict to GET query parameters.

        Args:
            query: Query dict from build_query().
            size: Max results.

        Returns:
            Dict of query parameters.
        """
        # The configured ceiling is the one ceiling: config validation already
        # refuses one this API cannot honour, so clamping to a second literal
        # here would silently fetch fewer rows than the schema advertises.
        params: dict[str, str] = {"page_size": str(min(size, self.config.max_results))}

        if "query_string" in query:
            params["keyword"] = query["query_string"]["query"]
            return params

        if "bool" in query:
            filters = query["bool"].get("filter", [])
            for f in filters:
                if "term" in f:
                    field = list(f["term"].keys())[0]
                    value = f["term"][field]
                    if field == self.config.type_field:
                        params["short_name"] = value
                    else:
                        params[field] = value

                elif "range" in f:
                    field = list(f["range"].keys())[0]
                    range_val = f["range"][field]
                    temporal_start = range_val.get("gte", "")
                    temporal_end = range_val.get("lte", "")
                    if temporal_start or temporal_end:
                        params["temporal[]"] = f"{temporal_start},{temporal_end}"

                elif "geo_bounding_box" in f:
                    field = list(f["geo_bounding_box"].keys())[0]
                    bbox_val = f["geo_bounding_box"][field]
                    top_left = bbox_val.get("top_left", {})
                    bottom_right = bbox_val.get("bottom_right", {})
                    if top_left and bottom_right:
                        params["bounding_box"] = (
                            f"{top_left['lon']},{bottom_right['lat']},"
                            f"{bottom_right['lon']},{top_left['lat']}"
                        )

        # match_all → no filters, just return with page_size
        return params

    async def _get_with_params(self, url: str, params: dict) -> dict[str, Any]:
        """Make an authenticated GET request with query parameters.

        Args:
            url: Base URL.
            params: Query parameters dict.

        Returns:
            Parsed JSON response.
        """
        last_error: Exception | None = None

        for attempt in range(self._max_retries):
            try:
                if attempt > 0:
                    backoff = min(2**attempt * 0.5, 10.0)
                    await asyncio.sleep(backoff)

                auth_headers = await self.auth_provider.get_auth_headers()

                response = await self._client.get(
                    url, params=params, headers=auth_headers
                )

                _raise_for_auth(response)

                if response.status_code == 400:
                    raise OpenSearchQueryError(
                        f"Query error (400): {response.text[:500]}"
                    )

                if response.status_code == 429:
                    last_error = OpenSearchNetworkError(
                        url=url, message="Rate limited (429)", status_code=429
                    )
                    continue

                if response.status_code >= 500:
                    last_error = OpenSearchNetworkError(
                        url=url,
                        message=f"HTTP {response.status_code}",
                        status_code=response.status_code,
                    )
                    continue

                response.raise_for_status()
                return response.json()

            except (OpenSearchAuthError, OpenSearchQueryError):
                raise

            except httpx.TimeoutException:
                last_error = OpenSearchNetworkError(
                    url=url, message="Request timed out"
                )
                continue

            except httpx.RequestError as e:
                last_error = OpenSearchNetworkError(
                    url=url, message=f"Network error: {e}"
                )
                continue

        if last_error:
            raise last_error
        raise OpenSearchNetworkError(url=url, message="All retries exhausted")


def _raise_for_auth(response: httpx.Response) -> None:
    """Raise ``OpenSearchAuthError`` for a 401 or 403 response.

    Args:
        response: The HTTP response to check.

    Raises:
        OpenSearchAuthError: When the upstream rejected the credentials (401)
            or denied access (403). Auth failures are not retried.
    """
    if response.status_code == 401:
        raise OpenSearchAuthError(
            f"Authentication rejected (401): {response.text[:200]}"
        )
    if response.status_code == 403:
        raise OpenSearchAuthError(f"Access denied (403): {response.text[:200]}")
