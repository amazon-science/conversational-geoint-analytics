"""Auth-provider unit tests.

Covers ``create_auth_provider``'s dispatch (and its ValueError on an
unknown type) plus the ``(headers, query)`` tuple each provider emits.
"""

from __future__ import annotations

import base64

import pytest

from fangorn.roots.connectors.openapi.clients.auth import create_auth_provider
from fangorn.roots.connectors.openapi.config import OpenAPIConfig


def _config(**overrides) -> OpenAPIConfig:
    """Build a config with the required fields plus per-test overrides."""
    return OpenAPIConfig(
        spec_url="file:///tmp/spec.yaml",
        warden_url="http://warden:8010",
        **overrides,
    )


class TestCreateAuthProvider:
    async def test_none_yields_empty(self):
        provider = create_auth_provider(_config(auth_type="none"))
        assert await provider.get_auth() == ({}, {})

    async def test_api_key_as_header(self):
        provider = create_auth_provider(
            _config(auth_type="api_key", api_key="secret", api_key_header="X-Key")
        )
        assert await provider.get_auth() == ({"X-Key": "secret"}, {})

    async def test_api_key_as_query_param(self):
        provider = create_auth_provider(
            _config(
                auth_type="api_key",
                api_key="secret",
                api_key_header="X-Key",
                api_key_query_param="apikey",
            )
        )
        # query_param set → key rides in the query, not the header.
        assert await provider.get_auth() == ({}, {"apikey": "secret"})

    async def test_api_key_empty_short_circuits(self):
        provider = create_auth_provider(_config(auth_type="api_key", api_key=""))
        assert await provider.get_auth() == ({}, {})

    async def test_basic_base64_authorization(self):
        provider = create_auth_provider(
            _config(auth_type="basic", auth_username="alice", auth_password="pw")
        )
        expected = base64.b64encode(b"alice:pw").decode()
        assert await provider.get_auth() == (
            {"Authorization": f"Basic {expected}"},
            {},
        )

    async def test_basic_empty_short_circuits(self):
        provider = create_auth_provider(_config(auth_type="basic"))
        assert await provider.get_auth() == ({}, {})

    async def test_bearer_header(self):
        provider = create_auth_provider(
            _config(auth_type="bearer", bearer_token="tok123")
        )
        assert await provider.get_auth() == (
            {"Authorization": "Bearer tok123"},
            {},
        )

    async def test_bearer_empty_short_circuits(self):
        provider = create_auth_provider(_config(auth_type="bearer"))
        assert await provider.get_auth() == ({}, {})

    def test_unknown_type_raises(self):
        with pytest.raises(ValueError, match="Unknown OpenAPI auth type"):
            create_auth_provider(_config(auth_type="oauth2_wizardry"))
