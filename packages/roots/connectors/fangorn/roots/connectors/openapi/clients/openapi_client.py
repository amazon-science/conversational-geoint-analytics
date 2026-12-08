"""HTTP client that executes one OpenAPI operation.

The client holds a persistent :class:`httpx.AsyncClient` for connection
pooling. Per-request it fuses (auth headers, static default headers,
per-operation headers) and retries on 5xx/429/transport errors with
exponential backoff. 4xx (excluding 429) is surfaced immediately — the
model needs to see the API's own validation errors, not a generic
timeout after retries.
"""

from __future__ import annotations

import asyncio
import json as jsonlib
from typing import Any
from urllib.parse import quote

import httpx

from fangorn.roots.connectors.openapi.clients.auth import AuthProvider
from fangorn.roots.connectors.openapi.models.exceptions import (
    OpenAPIAuthError,
    OpenAPINetworkError,
    OpenAPITimeoutError,
)


class OpenAPIClient:
    """Async HTTP client that speaks one OpenAPI API.

    Args:
        base_url: URL prefix prepended to every operation path.
        auth_provider: Auth provider (headers + query params).
        default_headers: Static headers merged into every request.
        request_timeout: Per-request timeout in seconds.
        max_retries: Retry budget for 5xx / 429 / transport errors.
        cert: mTLS client cert as ``(client_cert_path, client_key_path)`` for an
            upstream that authenticates the caller (e.g. an NPE cert), or None.
            Already validated both-or-neither at the config layer
            (``MCPServerSettings._check_mtls_pair``), so this receives a
            consistent pair — no re-check here. The upstream's server cert is
            trusted via the global CA bundle (``SSL_CERT_FILE``, honoured by
            httpx through ``trust_env``), so ``verify`` is left at its default.
    """

    def __init__(
        self,
        *,
        base_url: str,
        auth_provider: AuthProvider,
        default_headers: dict[str, str] | None = None,
        request_timeout: float = 30.0,
        max_retries: int = 3,
        cert: tuple[str, str] | None = None,
    ):
        self._base_url = base_url.rstrip("/")
        self._auth = auth_provider
        self._default_headers = dict(default_headers or {})
        self._max_retries = max_retries
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(request_timeout),
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
            follow_redirects=True,
            cert=cert,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def request(
        self,
        *,
        method: str,
        path: str,
        path_params: dict[str, Any] | None = None,
        query_params: dict[str, Any] | None = None,
        header_params: dict[str, Any] | None = None,
        json_body: Any | None = None,
        raw_body: Any | None = None,
        content_type: str | None = None,
    ) -> tuple[int, dict[str, str], Any]:
        """Execute one HTTP request against the API.

        Returns:
            (status_code, response_headers, parsed_body) — ``parsed_body``
            is the decoded JSON if the response was JSON, else the raw
            text.

        Raises:
            OpenAPIAuthError: On 401/403.
            OpenAPINetworkError: On any other unrecoverable failure.
        """
        url = self._build_url(path, path_params or {})
        auth_headers, auth_query = await self._auth.get_auth()

        headers: dict[str, str] = {
            **self._default_headers,
            **{k: str(v) for k, v in (header_params or {}).items()},
            **auth_headers,
        }
        params: dict[str, Any] = {**(query_params or {}), **auth_query}

        content_kwargs: dict[str, Any] = {}
        if json_body is not None:
            content_kwargs["json"] = json_body
            headers.setdefault("Content-Type", "application/json")
        elif raw_body is not None:
            if isinstance(raw_body, (dict, list)):
                content_kwargs["content"] = jsonlib.dumps(raw_body)
                headers.setdefault("Content-Type", content_type or "application/json")
            else:
                content_kwargs["content"] = raw_body
                if content_type:
                    headers.setdefault("Content-Type", content_type)

        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            if attempt > 0:
                await asyncio.sleep(min(2**attempt * 0.5, 10.0))
            try:
                response = await self._client.request(
                    method=method.upper(),
                    url=url,
                    params=params or None,
                    headers=headers or None,
                    **content_kwargs,
                )
            except httpx.TimeoutException:
                # Timeout is transient (its own subclass → ErrorCode.TIMEOUT).
                last_error = OpenAPITimeoutError(
                    f"Request timed out after {self._client.timeout}s", url=url
                )
                continue
            except httpx.TransportError as e:
                # Transport-layer failure with NO upstream status (connect,
                # unresolvable host, host-less/typo'd base URL → UnsupportedProtocol,
                # proxy). status_code stays None → INVOCATION_ERROR (hard), not
                # transient — these are as likely our own misconfig as flakiness.
                # Deliberately narrower than httpx.HTTPError so a DecodingError
                # (malformed upstream body — a parsing concern) doesn't
                # masquerade as a network failure; it propagates instead.
                last_error = OpenAPINetworkError(f"Transport error: {e}", url=url)
                continue

            status = response.status_code
            if status in (401, 403):
                raise OpenAPIAuthError(
                    f"Authentication rejected ({status}): {response.text[:200]}"
                )
            if status == 429 or status >= 500:
                last_error = OpenAPINetworkError(
                    f"HTTP {status}: {response.text[:300]}",
                    status_code=status,
                    url=url,
                )
                continue

            return status, dict(response.headers), _parse_body(response)

        assert last_error is not None
        raise last_error

    def _build_url(self, path: str, path_params: dict[str, Any]) -> str:
        """Substitute ``{name}`` placeholders in a path template.

        Values are stringified as-is. OpenAPI 3.x style/explode for path
        params is not modelled — the vast majority of specs use the
        default (``simple``, ``explode: false``) which is exactly this
        substitution. Non-default style/explode falls through — the tool
        will send the raw string, which the API may accept or 400.
        """
        substituted = path
        for name, value in path_params.items():
            token = "{" + name + "}"
            if token in substituted:
                substituted = substituted.replace(token, _url_escape(value))
        if not substituted.startswith("/"):
            substituted = "/" + substituted
        return f"{self._base_url}{substituted}"


def _url_escape(value: Any) -> str:
    """Percent-encode a path-segment value, escaping ``/`` too.

    ``safe=""`` is deliberate: a path parameter fills a single URL segment, and
    the allowlisting this connector enforces (``include_methods`` / tags) keys on
    the *declared* path template. An LLM-supplied value like
    ``../../admin/keys`` on ``GET /users/{id}`` would, if slashes survived,
    normalize to ``/admin/keys`` and reach an operation the spec never exposed —
    a path-traversal escape past that safety boundary. Encoding ``/`` (and ``.``
    stays literal but can't compose a traversal without a separator) keeps the
    value confined to its segment. A genuinely multi-segment identifier would
    need an explicit per-parameter opt-in, which no spec here uses.
    """
    return quote(str(value), safe="")


def _parse_body(response: httpx.Response) -> Any:
    """Decode JSON when advertised, else return text.

    Empty 204/205/304 bodies come back as an empty string — deliberate,
    so the tool result carries a distinguishable value rather than
    ``None``.
    """
    if not response.content:
        return ""
    content_type = response.headers.get("content-type", "").lower()
    if "application/json" in content_type or "+json" in content_type:
        try:
            return response.json()
        except ValueError:
            return response.text
    return response.text
