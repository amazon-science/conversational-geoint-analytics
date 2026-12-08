"""OpenAPIClient tests driving real requests through httpx.MockTransport.

Exercises the actual ``request`` codepath — retries, error mapping, URL
building, and body parsing — rather than mocking the method out.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import httpx
import pytest

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.roots.connectors.openapi.clients import openapi_client as client_mod
from fangorn.roots.connectors.openapi.clients.openapi_client import OpenAPIClient
from fangorn.roots.connectors.openapi.models.exceptions import (
    OpenAPIAuthError,
    OpenAPINetworkError,
    OpenAPITimeoutError,
)


class _StubAuth:
    async def get_auth(self) -> tuple[dict[str, str], dict[str, str]]:
        return {}, {}


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """Neutralise the backoff sleep so retry tests run instantly."""
    monkeypatch.setattr(client_mod.asyncio, "sleep", AsyncMock())


def _make_client(handler, *, max_retries: int = 3) -> OpenAPIClient:
    client = OpenAPIClient(
        base_url="https://api.test/v1",
        auth_provider=_StubAuth(),
        max_retries=max_retries,
    )
    # Swap the internally-constructed AsyncClient for one wired to the
    # mock transport; the request URLs are absolute so base_url is moot.
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client


class TestClientCertPassedThrough:
    """The constructor must forward ``cert`` to httpx — the config→client hop
    that ``_make_client`` (which replaces ``_client``) otherwise never observes.
    Drop the kwarg and mTLS requests silently go out with no client cert."""

    def _captured_cert(self, monkeypatch, cert):
        seen = {}

        def _spy(*args, **kwargs):
            # Capture the kwarg only — don't build a real client (it would try to
            # load the fake cert files off disk).
            seen["cert"] = kwargs.get("cert", "MISSING")
            return AsyncMock()

        monkeypatch.setattr(client_mod.httpx, "AsyncClient", _spy)
        OpenAPIClient(
            base_url="https://api.test/v1", auth_provider=_StubAuth(), cert=cert
        )
        return seen["cert"]

    def test_cert_forwarded(self, monkeypatch):
        assert self._captured_cert(monkeypatch, ("/c/tls.crt", "/c/tls.key")) == (
            "/c/tls.crt",
            "/c/tls.key",
        )

    def test_cert_defaults_to_none(self, monkeypatch):
        assert self._captured_cert(monkeypatch, None) is None


class TestBodyParsing:
    async def test_json_parses_to_dict(self):
        def handler(_request):
            return httpx.Response(200, json={"score": 3})

        client = _make_client(handler)
        status, headers, body = await client.request(method="get", path="/board")
        assert status == 200
        assert body == {"score": 3}
        assert "application/json" in headers["content-type"]

    async def test_text_plain_stays_string(self):
        def handler(_request):
            return httpx.Response(200, text="X", headers={"content-type": "text/plain"})

        client = _make_client(handler)
        _, _, body = await client.request(method="get", path="/board/1/1")
        assert body == "X"

    async def test_empty_204_body_is_empty_string(self):
        def handler(_request):
            return httpx.Response(204)

        client = _make_client(handler)
        status, _, body = await client.request(method="post", path="/admin/reset")
        assert status == 204
        assert body == ""


class TestErrorMapping:
    @pytest.mark.parametrize("status", [401, 403])
    async def test_auth_errors(self, status):
        def handler(_request):
            return httpx.Response(status, text="nope")

        client = _make_client(handler)
        with pytest.raises(OpenAPIAuthError):
            await client.request(method="get", path="/board")

    async def test_5xx_retries_then_raises(self):
        calls = {"n": 0}

        def handler(_request):
            calls["n"] += 1
            return httpx.Response(500, text="boom")

        client = _make_client(handler, max_retries=2)
        with pytest.raises(OpenAPINetworkError) as exc:
            await client.request(method="get", path="/board")
        # Initial attempt + max_retries retries.
        assert calls["n"] == 3
        assert exc.value.status_code == 500
        # Upstream answered → transient/skip-worthy.
        assert exc.value.error_code == ErrorCode.SERVICE_UNAVAILABLE

    async def test_429_retries_then_succeeds(self):
        calls = {"n": 0}

        def handler(_request):
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(429, text="slow down")
            return httpx.Response(200, json={"ok": True})

        client = _make_client(handler, max_retries=3)
        status, _, body = await client.request(method="get", path="/board")
        assert status == 200
        assert body == {"ok": True}
        assert calls["n"] == 2

    async def test_transport_error_retries_then_raises_hard(self):
        def handler(_request):
            raise httpx.ConnectError("connection refused")

        client = _make_client(handler, max_retries=1)
        with pytest.raises(OpenAPINetworkError) as exc:
            await client.request(method="get", path="/board")
        # No upstream status → HARD error (could be our own misconfig), never
        # classified transient.
        assert exc.value.status_code is None
        assert exc.value.error_code == ErrorCode.INVOCATION_ERROR

    async def test_timeout_retries_then_raises_transient(self):
        def handler(_request):
            raise httpx.ReadTimeout("timed out")

        client = _make_client(handler, max_retries=1)
        with pytest.raises(OpenAPITimeoutError) as exc:
            await client.request(method="get", path="/board")
        # Timeout is transient/skip-worthy despite carrying no status code.
        assert exc.value.error_code == ErrorCode.TIMEOUT

    async def test_decoding_error_is_not_swallowed_as_network(self):
        # A DecodingError is a parsing concern, not a transport failure — the
        # narrowed ``except httpx.TransportError`` must NOT catch it, so it
        # propagates rather than masquerading as OpenAPINetworkError.
        def handler(_request):
            raise httpx.DecodingError("bad body")

        client = _make_client(handler, max_retries=1)
        with pytest.raises(httpx.DecodingError):
            await client.request(method="get", path="/board")


class TestUrlBuilding:
    async def test_path_params_substituted(self):
        seen = {}

        def handler(request):
            seen["url"] = str(request.url)
            return httpx.Response(200, json={})

        client = _make_client(handler)
        await client.request(
            method="get",
            path="/board/{row}/{column}",
            path_params={"row": 2, "column": 3},
        )
        assert seen["url"] == "https://api.test/v1/board/2/3"

    async def test_path_value_fully_escaped_including_slashes(self):
        seen = {}

        def handler(request):
            # ``.raw_path`` preserves percent-encoding; ``.path`` decodes it.
            seen["raw"] = request.url.raw_path.decode()
            return httpx.Response(200, json={})

        client = _make_client(handler)
        await client.request(
            method="get",
            path="/items/{id}",
            path_params={"id": "a b/c"},
        )
        # Space AND slash are percent-encoded — the value stays confined to its
        # one path segment (safe="").
        assert seen["raw"] == "/v1/items/a%20b%2Fc"

    async def test_path_traversal_is_neutralised(self):
        """A ``../``-laden path param can't escape its declared segment.

        Without full escaping, id="../../admin/keys" on /users/{id} would
        normalize to /admin/keys and reach an operation the spec never
        exposed — past the include_methods/tags allowlist boundary.
        """
        seen = {}

        def handler(request):
            seen["raw"] = request.url.raw_path.decode()
            return httpx.Response(200, json={})

        client = _make_client(handler)
        await client.request(
            method="get",
            path="/users/{id}",
            path_params={"id": "../../admin/keys"},
        )
        # Every "/" and "." separator is encoded, so no traversal survives.
        assert seen["raw"] == "/v1/users/..%2F..%2Fadmin%2Fkeys"
        assert "/admin/keys" not in seen["raw"]

    async def test_query_and_json_body_sent(self):
        seen = {}

        def handler(request):
            seen["query"] = dict(request.url.params)
            seen["body"] = request.content.decode()
            return httpx.Response(200, json={})

        client = _make_client(handler)
        await client.request(
            method="put",
            path="/board/1/1",
            query_params={"dryRun": "true"},
            json_body={"mark": "X"},
        )
        assert seen["query"] == {"dryRun": "true"}
        assert seen["body"] == '{"mark":"X"}'
