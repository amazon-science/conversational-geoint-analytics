"""Pluggable authentication for the OpenAPI connector.

Kept intentionally small — the four schemes below cover the vast
majority of published OpenAPI APIs. More elaborate schemes (JWT/KMS,
OAuth2 refresh) already live under ``fangorn.roots.connectors.opensearch.clients.auth``
and can be added here in the same shape when needed.
"""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from fangorn.roots.connectors.openapi.config import OpenAPIConfig


class AuthProvider(Protocol):
    """Contract for auth providers.

    Providers return the pair (headers, query params) to layer onto
    every request. Query-param auth is rare, but ``apiKey in: query``
    is a legitimate OpenAPI security scheme, so we surface both.
    """

    async def get_auth(self) -> tuple[dict[str, str], dict[str, str]]: ...


class _NoAuth:
    async def get_auth(self) -> tuple[dict[str, str], dict[str, str]]:
        return {}, {}


class _ApiKeyAuth:
    def __init__(self, api_key: str, header_name: str, query_param: str):
        self._api_key = api_key
        self._header_name = header_name
        self._query_param = query_param

    async def get_auth(self) -> tuple[dict[str, str], dict[str, str]]:
        if not self._api_key:
            return {}, {}
        if self._query_param:
            return {}, {self._query_param: self._api_key}
        return {self._header_name: self._api_key}, {}


class _BasicAuth:
    def __init__(self, username: str, password: str):
        self._username = username
        self._password = password

    async def get_auth(self) -> tuple[dict[str, str], dict[str, str]]:
        if not (self._username or self._password):
            return {}, {}
        creds = base64.b64encode(f"{self._username}:{self._password}".encode()).decode()
        return {"Authorization": f"Basic {creds}"}, {}


class _BearerAuth:
    def __init__(self, token: str):
        self._token = token

    async def get_auth(self) -> tuple[dict[str, str], dict[str, str]]:
        if not self._token:
            return {}, {}
        return {"Authorization": f"Bearer {self._token}"}, {}


def create_auth_provider(config: OpenAPIConfig) -> AuthProvider:
    """Instantiate the auth provider named by ``config.auth_type``.

    Raises:
        ValueError: If ``auth_type`` is not recognised.
    """
    match config.auth_type:
        case "none":
            return _NoAuth()
        case "api_key":
            return _ApiKeyAuth(
                api_key=config.api_key.get_secret_value(),
                header_name=config.api_key_header,
                query_param=config.api_key_query_param,
            )
        case "basic":
            return _BasicAuth(
                username=config.auth_username,
                password=config.auth_password.get_secret_value(),
            )
        case "bearer":
            return _BearerAuth(token=config.bearer_token.get_secret_value())
        case _:
            raise ValueError(
                f"Unknown OpenAPI auth type: {config.auth_type}. "
                "Supported: none, api_key, basic, bearer."
            )
