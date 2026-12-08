"""Tests for OGC HTTP client.

Tests the shared HTTP client used by all OGC services.
"""

from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest

from fangorn.heartwood.config.timeouts import TIMEOUTS
from fangorn.roots.geospatial.ogc.clients.http import OGCHTTPClient
from fangorn.roots.geospatial.ogc.models.exceptions import WFSConnectionError

# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def http_client():
    """Create an HTTP client for testing."""
    return OGCHTTPClient(timeout=30)


# ============================================================================
# Initialization Tests
# ============================================================================


class TestOGCHTTPClientInit:
    """Tests for HTTP client initialization."""

    def test_default_values(self):
        """Test default initialization values."""
        client = OGCHTTPClient()
        assert client.timeout == TIMEOUTS.external_operation
        assert client.verify_ssl is True
        assert client.cert is None
        assert client.max_connections == 100
        assert client.max_keepalive == 20
        assert client._client is None

    def test_custom_values(self):
        """Test custom initialization values."""
        client = OGCHTTPClient(
            timeout=120,
            verify_ssl=False,
            cert=("/path/to/cert", "/path/to/key"),
            max_connections=50,
            max_keepalive=10,
        )
        assert client.timeout == 120
        assert client.verify_ssl is False
        assert client.cert == ("/path/to/cert", "/path/to/key")
        assert client.max_connections == 50
        assert client.max_keepalive == 10


# ============================================================================
# Context Manager Tests
# ============================================================================


class TestOGCHTTPClientContextManager:
    """Tests for HTTP client context manager."""

    @pytest.mark.asyncio
    async def test_context_manager_creates_client(self):
        """Test context manager creates internal client."""
        client = OGCHTTPClient()
        assert client._client is None

        async with client:
            assert client._client is not None

    @pytest.mark.asyncio
    async def test_context_manager_closes_client(self):
        """Test context manager closes internal client on exit."""
        client = OGCHTTPClient()

        async with client:
            assert client._client is not None

        assert client._client is None

    @pytest.mark.asyncio
    async def test_close_when_not_initialized(self):
        """Test close is safe when client not initialized."""
        client = OGCHTTPClient()
        await client.close()  # Should not raise
        assert client._client is None


# ============================================================================
# Request Tests
# ============================================================================


class TestOGCHTTPClientRequests:
    """Tests for HTTP client request methods."""

    @pytest.mark.asyncio
    async def test_get_request(self):
        """Test GET request method."""
        client = OGCHTTPClient()

        mock_response = Mock(spec=httpx.Response)
        mock_response.status_code = 200
        mock_response.raise_for_status = Mock()

        with patch.object(
            httpx.AsyncClient, "request", new_callable=AsyncMock
        ) as mock_request:
            mock_request.return_value = mock_response

            async with client:
                response = await client.get(
                    "http://test.com/wfs",
                    params={"service": "WFS"},
                )

            assert response.status_code == 200
            mock_request.assert_called_once()
            call_kwargs = mock_request.call_args[1]
            assert call_kwargs["method"] == "GET"
            assert call_kwargs["url"] == "http://test.com/wfs"
            assert call_kwargs["params"] == {"service": "WFS"}

    @pytest.mark.asyncio
    async def test_post_request(self):
        """Test POST request method."""
        client = OGCHTTPClient()

        mock_response = Mock(spec=httpx.Response)
        mock_response.status_code = 200
        mock_response.raise_for_status = Mock()

        with patch.object(
            httpx.AsyncClient, "request", new_callable=AsyncMock
        ) as mock_request:
            mock_request.return_value = mock_response

            async with client:
                response = await client.post(
                    "http://test.com/wfs",
                    data={"key": "value"},
                )

            assert response.status_code == 200
            mock_request.assert_called_once()
            call_kwargs = mock_request.call_args[1]
            assert call_kwargs["method"] == "POST"
            assert call_kwargs["data"] == {"key": "value"}

    @pytest.mark.asyncio
    async def test_request_with_headers(self):
        """Test request with custom headers."""
        client = OGCHTTPClient()

        mock_response = Mock(spec=httpx.Response)
        mock_response.status_code = 200
        mock_response.raise_for_status = Mock()

        with patch.object(
            httpx.AsyncClient, "request", new_callable=AsyncMock
        ) as mock_request:
            mock_request.return_value = mock_response

            async with client:
                await client.get(
                    "http://test.com/wfs",
                    headers={"X-Custom": "header"},
                )

            call_kwargs = mock_request.call_args[1]
            assert call_kwargs["headers"]["X-Custom"] == "header"


# ============================================================================
# Error Handling Tests
# ============================================================================


class TestOGCHTTPClientErrors:
    """Tests for HTTP client error handling."""

    @pytest.mark.asyncio
    async def test_timeout_error(self):
        """Test timeout error is converted to WFSConnectionError."""
        client = OGCHTTPClient(timeout=1)

        with patch.object(
            httpx.AsyncClient, "request", new_callable=AsyncMock
        ) as mock_request:
            mock_request.side_effect = httpx.TimeoutException("Timeout")

            async with client:
                with pytest.raises(WFSConnectionError, match="timed out"):
                    await client.get("http://test.com/wfs")

    @pytest.mark.asyncio
    async def test_http_status_error(self):
        """Test HTTP status error is converted to WFSConnectionError."""
        client = OGCHTTPClient()

        mock_response = Mock(spec=httpx.Response)
        mock_response.status_code = 500
        mock_response.text = "Internal Server Error"

        with patch.object(
            httpx.AsyncClient, "request", new_callable=AsyncMock
        ) as mock_request:
            mock_request.side_effect = httpx.HTTPStatusError(
                "Server Error",
                request=Mock(),
                response=mock_response,
            )

            async with client:
                with pytest.raises(WFSConnectionError, match="HTTP 500"):
                    await client.get("http://test.com/wfs")

    @pytest.mark.asyncio
    async def test_connection_error(self):
        """Test connection error is converted to WFSConnectionError."""
        client = OGCHTTPClient()

        with patch.object(
            httpx.AsyncClient, "request", new_callable=AsyncMock
        ) as mock_request:
            mock_request.side_effect = httpx.ConnectError("Connection refused")

            async with client:
                with pytest.raises(WFSConnectionError, match="Connection error"):
                    await client.get("http://test.com/wfs")
