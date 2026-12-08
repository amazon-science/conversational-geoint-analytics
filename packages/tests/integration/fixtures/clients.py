"""HTTP client fixtures for integration tests.

Includes RetryTransport for resilience against transient 503 errors
after Helm deploys (pod restarts, upstream not ready).
"""

import asyncio
from collections.abc import AsyncGenerator

import httpx
import pytest

# After helm deploy, services may briefly return 503 (upstream not ready).
# Retry smooths over these transients. 403 is NOT retried — the TestAuthWarmUp
# canary handles JWKS cache cold starts, and retrying real 403s masks auth bugs.
RETRY_STATUS_CODES = {503}
RETRY_MAX_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 2.0


class RetryTransport(httpx.AsyncBaseTransport):
    """httpx transport that retries on transient 503 responses."""

    def __init__(self, transport: httpx.AsyncBaseTransport) -> None:
        self._transport = transport

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        for attempt in range(RETRY_MAX_ATTEMPTS + 1):
            response = await self._transport.handle_async_request(request)
            if response.status_code not in RETRY_STATUS_CODES:
                return response
            if attempt < RETRY_MAX_ATTEMPTS:
                await response.aread()
                await asyncio.sleep(RETRY_DELAY_SECONDS)
        return response

    async def aclose(self) -> None:
        await self._transport.aclose()


def create_retry_client(
    headers: dict[str, str] | None = None,
    timeout: httpx.Timeout | float | None = None,
    auth: httpx.Auth | None = None,
) -> httpx.AsyncClient:
    """Create an httpx AsyncClient with RetryTransport.

    Used by both test fixtures and the MCP client factory patch.
    """
    transport = RetryTransport(httpx.AsyncHTTPTransport())
    if isinstance(timeout, int | float):
        timeout = httpx.Timeout(timeout)
    return httpx.AsyncClient(
        transport=transport,
        headers=headers or {},
        timeout=timeout or httpx.Timeout(30.0),
        auth=auth,
    )


@pytest.fixture
async def http_client() -> AsyncGenerator[httpx.AsyncClient, None]:
    """Base HTTP client without authentication."""
    async with httpx.AsyncClient(timeout=30.0) as client:
        yield client
