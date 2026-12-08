"""Connection pool manager for external HTTP clients.

Provides shared HTTP client pool with proper lifecycle management.
All HTTP-based clients (Xylem, etc.) should use this pool for connection reuse.
"""

import asyncio
from typing import TYPE_CHECKING

import httpx

from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from fangorn.entmoot.config import EntmootConfig

# Retry transient upstream-unavailable responses. When xylem (or a roots pod
# behind it) is briefly unreachable — a replica draining during Karpenter
# consolidation or a rolling redeploy — the gateway returns 502/503. A retry
# hits a healthy replica through the Service; without it a single blip fails a
#
# Retry safety is METHOD-aware, because these two 5xx codes have different
# idempotency guarantees:
#   503 — Envoy "no healthy upstream": the request NEVER reached a handler, so
#         retrying is safe for ANY method (incl. a non-idempotent POST /invoke).
#   502 — the upstream may have ACCEPTED the request and begun running the tool
#         before the connection broke mid-response on drain. Retrying a POST
#         could then double-execute a side effect (e.g. a dataset write). So 502
#         is retried ONLY for idempotent methods; a POST that 502s is surfaced,
#         not retried. (The 85s graceful-shutdown drain elsewhere in the stack
#         shrinks the 502-mid-flight window, but doesn't eliminate it.)
# A persistently-down upstream stays 5xx across all attempts and still raises.
_RETRY_ALWAYS = {503}
_RETRY_IF_IDEMPOTENT = {502}
_IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})


class _RetryTransport(httpx.AsyncBaseTransport):
    """Wraps a transport, retrying transient upstream 5xx with linear backoff.

    503 is retried for any method; 502 only for idempotent methods (a 502 may
    mean the request already executed, so a POST is not retried).
    """

    def __init__(
        self,
        inner: httpx.AsyncBaseTransport,
        *,
        max_attempts: int,
        base_delay: float,
    ) -> None:
        self._inner = inner
        self._max_attempts = max_attempts
        self._base_delay = base_delay

    def _retryable(self, request: httpx.Request, status_code: int) -> bool:
        if status_code in _RETRY_ALWAYS:
            return True
        if status_code in _RETRY_IF_IDEMPOTENT:
            return request.method.upper() in _IDEMPOTENT_METHODS
        return False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self._inner.handle_async_request(request)
        attempt = 0
        while self._retryable(request, response.status_code) and (
            attempt < self._max_attempts
        ):
            await response.aread()
            await response.aclose()
            delay = self._base_delay * (attempt + 1)
            logger.warning(
                f"Upstream returned {response.status_code} for "
                f"{request.method} {request.url.path} — retry "
                f"{attempt + 1}/{self._max_attempts} in {delay:.0f}s"
            )
            await asyncio.sleep(delay)
            response = await self._inner.handle_async_request(request)
            attempt += 1
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


class ClientPool:
    """Manages pooled HTTP connections for external services.

    Provides a shared httpx.AsyncClient with connection pooling.
    Should be created once at app startup and shared via app.state.

    Example:
        ```python
        @asynccontextmanager
        async def lifespan(app: FastAPI):
            config = EntmootConfig()
            pool = ClientPool(config)
            await pool.initialize()
            app.state.client_pool = pool

            yield

            await pool.close()
        ```
    """

    def __init__(self, config: "EntmootConfig"):
        """Initialize the client pool.

        Args:
            config: Entmoot configuration with pool settings.
        """
        self._config = config
        self._client: httpx.AsyncClient | None = None

    async def initialize(self) -> None:
        """Initialize the HTTP connection pool."""
        if self._client is not None:
            return

        limits = httpx.Limits(
            max_connections=self._config.pool_max_connections,
            max_keepalive_connections=self._config.pool_max_keepalive,
        )
        # Wrap the default transport so every pooled request retries transient
        # upstream 5xx (a replica draining during consolidation/redeploy).
        # Method-aware: 503 for any method, 502 only for idempotent ones.
        transport = _RetryTransport(
            httpx.AsyncHTTPTransport(limits=limits),
            max_attempts=self._config.pool_retry_max_attempts,
            base_delay=self._config.pool_retry_base_delay,
        )
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=self._config.pool_timeout,
        )
        logger.info(
            f"ClientPool initialized: max_connections={self._config.pool_max_connections}, "
            f"max_keepalive={self._config.pool_max_keepalive}"
        )

    async def close(self) -> None:
        """Close the HTTP connection pool."""
        if self._client:
            await self._client.aclose()
            self._client = None
            logger.info("ClientPool closed")

    @property
    def http_client(self) -> httpx.AsyncClient:
        """Get the shared HTTP client.

        Returns:
            Shared httpx.AsyncClient instance

        Raises:
            RuntimeError: If pool not initialized
        """
        if self._client is None:
            raise RuntimeError("ClientPool not initialized. Call initialize() first.")
        return self._client

    @property
    def is_initialized(self) -> bool:
        """Check if the pool is initialized."""
        return self._client is not None


__all__ = ["ClientPool"]
