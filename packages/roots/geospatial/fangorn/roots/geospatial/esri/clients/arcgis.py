"""
Shared HTTP client for ArcGIS REST API operations.

This module provides a unified HTTP client that handles all communication with
ArcGIS services, including connection pooling, retry logic with exponential backoff,
rate limiting, and comprehensive error handling for ArcGIS-specific responses.
"""

import asyncio
from typing import Any

from httpx import (
    AsyncClient,
    ConnectError,
    HTTPStatusError,
    Limits,
    ReadError,
    RemoteProtocolError,
    RequestError,
    Response,
    Timeout,
    TimeoutException,
    WriteError,
)

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.heartwood.logging import logger
from fangorn.roots.geospatial.esri.models.exceptions import EsriMCPError, NetworkError

# Transport failures worth another attempt: the server stalled, refused, or
# dropped the connection. Protocol misuse (UnsupportedProtocol, LocalProtocolError)
# fails the same way every time, so it is not retried.
_TRANSIENT_TRANSPORT_ERRORS = (
    TimeoutException,
    ConnectError,
    ReadError,
    WriteError,
    RemoteProtocolError,
)


class ArcGISHTTPClient:
    """
    Shared HTTP client for all ArcGIS REST API operations.

    Provides:
    - Connection pooling for efficient resource usage
    - Retry logic with exponential backoff for transient failures
    - Rate limiting to avoid overwhelming servers
    - Comprehensive error handling for ArcGIS-specific responses
    - Automatic JSON parsing and validation
    """

    def __init__(
        self,
        timeout: int = 30,
        max_retries: int = 3,
        rate_limit_delay: float = 0.1,
        operation_timeout: float = TIMEOUTS.external_operation,
    ):
        """
        Initialize the ArcGIS HTTP client.

        Args:
            timeout: Request timeout in seconds
            max_retries: Maximum number of retry attempts for failed requests
            rate_limit_delay: Base delay between requests for rate limiting (seconds)
            operation_timeout: Total budget in seconds for one request including
                every retry and backoff (``TIMEOUTS.external_operation``)
        """
        self.max_retries = max_retries
        self.rate_limit_delay = rate_limit_delay
        self.operation_timeout = operation_timeout

        self._client: AsyncClient = AsyncClient(
            headers={
                "User-Agent": "esri-Config-Generator/1.0",
                "Accept": "application/json",
            },
            verify=True,  # SSL verification enabled by default
            follow_redirects=True,
            timeout=Timeout(timeout),
            limits=Limits(
                max_connections=100,
                max_keepalive_connections=20,
            ),
        )

    async def __aenter__(self):
        """Asynchronous context manager entry point."""
        await self._client.__aenter__()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        """Asynchronous context manager exit point."""
        if self._client:
            await self._client.__aexit__(exc_type, exc, tb)

    async def close(self):
        """Close the HTTP client and cleanup resources."""
        if self._client:
            await self._client.aclose()

    async def _request_with_retry(
        self,
        url: str,
        params: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> Response:
        """Send a GET, retrying transient failures within the operation budget.

        Up to ``max_retries`` attempts with exponential backoff. Only transient
        conditions are retried: timeouts, connect/read/write errors, a server
        dropping the connection, and HTTP 429/5xx. Any other status is raised
        at once. Every attempt, and every backoff, runs inside one
        ``operation_timeout`` budget, so retries never outlast it.

        Args:
            url: The URL to request.
            params: Query parameters.
            headers: Optional extra request headers.

        Returns:
            The first successful (2xx) response.

        Raises:
            HTTPStatusError: On a non-transient status, or a transient one that
                persisted through every attempt.
            TimeoutException: If the attempts time out or the budget runs out.
            RequestError: If a transport error persisted through every attempt.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.operation_timeout
        last_error: HTTPStatusError | RequestError | None = None
        attempts = 0

        for attempt in range(self.max_retries):
            if attempt > 0:
                backoff_delay = self.rate_limit_delay * (2**attempt)
                if loop.time() + backoff_delay >= deadline:
                    break
                logger.debug(
                    f"Backing off for {backoff_delay:.2f}s before retry {attempt + 1}"
                )
                await asyncio.sleep(backoff_delay)

            logger.debug(
                f"Making request to {url} (attempt {attempt + 1}/{self.max_retries})"
            )
            attempts += 1
            try:
                async with asyncio.timeout_at(deadline):
                    response = await self._client.get(
                        url, params=params, headers=headers
                    )
                response.raise_for_status()
                return response
            except HTTPStatusError as e:
                status_code = e.response.status_code
                if not _is_transient_status(status_code):
                    raise
                last_error = e
                logger.warning(
                    f"HTTP error {status_code} (attempt {attempt + 1}): {url}"
                )
            except _TRANSIENT_TRANSPORT_ERRORS as e:
                last_error = e
                logger.warning(f"{type(e).__name__} (attempt {attempt + 1}): {url}")
            except TimeoutError:
                raise TimeoutException(
                    f"Operation budget of {self.operation_timeout:g}s exhausted "
                    f"after {attempts} attempt(s)"
                ) from last_error

        if last_error is None:
            raise RequestError(f"No request attempted (max_retries={self.max_retries})")
        logger.error(f"Request failed after {attempts} attempt(s): {url}")
        raise last_error

    async def get_json(
        self, url: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """
        Make a GET request and return parsed JSON response.

        This method handles:
        - Automatic retry with exponential backoff (see ``_request_with_retry``)
        - ArcGIS-specific error response parsing
        - HTTP status code handling
        - JSON parsing and validation

        Args:
            url: The URL to request
            params: Optional query parameters

        Returns:
            Parsed JSON response as a dictionary

        Raises:
            NetworkError: If the request fails after all retries or encounters
                        an unrecoverable error
        """

        # Default parameters for ArcGIS REST API
        request_params = {"f": "json"}
        if params:
            request_params.update(params)

        try:
            response = await self._request_with_retry(url, request_params)
        except HTTPStatusError as e:
            status_code = e.response.status_code
            try:
                error_text = e.response.text
            except Exception:
                error_text = "Unable to read response body"
            raise NetworkError(
                url,
                f"HTTP {status_code}: {e.response.reason_phrase or 'Unknown error'}",
                status_code=status_code,
                details=error_text[:500] if error_text else None,
            ) from e
        except TimeoutException as e:
            raise NetworkError(url, f"Request timeout: {str(e)}") from e
        except RequestError as e:
            error_type = type(e).__name__
            raise NetworkError(url, f"Network error ({error_type}): {str(e)}") from e

        try:
            data = response.json()
        except (ValueError, TypeError) as e:
            response_text = response.text
            raise NetworkError(
                url,
                "Invalid JSON response from server",
                status_code=response.status_code,
                details=f"JSON parse error: {str(e)}, Response: {response_text[:200]}...",
            )

        # Check for ArcGIS error responses embedded in successful HTTP responses
        if isinstance(data, dict) and "error" in data:
            error_info = data["error"]
            error_code = error_info.get("code", "Unknown")
            error_message = error_info.get("message", "Unknown error")

            if error_code == 400:
                raise NetworkError(
                    url,
                    f"Bad request: {error_message}",
                    status_code=400,
                    details=str(error_info),
                )
            elif error_code in [498, 499]:
                raise NetworkError(
                    url,
                    f"Authentication error: {error_message}",
                    status_code=error_code,
                    details="Service requires valid authentication token",
                )
            else:
                raise NetworkError(
                    url,
                    f"ArcGIS API error ({error_code}): {error_message}",
                    status_code=error_code,
                    details=str(error_info),
                )

        return data

    async def query_features(
        self, query_url: str, params: dict
    ) -> tuple[list[dict[str, Any]], bool]:
        """Query features from a feature service.

        Args:
            query_url: The URL of the feature service to query
            params: Query parameters for the request

        Returns:
            Tuple of (features list, exceeded_transfer_limit flag).
            exceeded_transfer_limit is True if more results are available.

        Raises:
            EsriMCPError: If the query response contains an error. ArcGIS error
                payloads are not retried.
            HTTPStatusError: On a non-transient status, or a transient one
                that persisted through every attempt.
            TimeoutException: If the page stalled past the operation budget.
        """
        response = await self._request_with_retry(
            query_url, params, headers={"Content-type": "application/json"}
        )
        data = response.json()
        # Some servers always return 200, so check for an error and raise an exception accordingly
        if "error" in data:
            error = data["error"]
            raise EsriMCPError(
                f"QueryFeature Error {error.get('code')}: {error.get('message')} - {error.get('details')}"
            )
        features = data.get("features", [])
        exceeded_transfer_limit = data.get("exceededTransferLimit", False)
        return features, exceeded_transfer_limit


def _is_transient_status(status_code: int) -> bool:
    """Whether an HTTP status is worth retrying: 429 or any 5xx.

    Args:
        status_code: The HTTP response status.

    Returns:
        True for rate limiting and server errors; False for every other status.
    """
    return status_code == 429 or status_code >= 500
