"""Config-parsing helpers — parse_default_headers and parse_csv."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from fangorn.roots.connectors.openapi.config import OpenAPIConfig


def _config(**overrides) -> OpenAPIConfig:
    return OpenAPIConfig(
        spec_url="file:///tmp/spec.yaml",
        warden_url="http://warden:8010",
        **overrides,
    )


class TestParseDefaultHeaders:
    def test_parses_pairs(self):
        cfg = _config(default_headers="X-A=1,X-B=2")
        assert cfg.parse_default_headers() == {"X-A": "1", "X-B": "2"}

    def test_strips_whitespace(self):
        cfg = _config(default_headers=" X-A = 1 , X-B = two ")
        assert cfg.parse_default_headers() == {"X-A": "1", "X-B": "two"}

    def test_skips_malformed_and_empty(self):
        # No "=" → skipped; trailing comma → empty pair skipped.
        cfg = _config(default_headers="X-A=1,garbage,,X-B=2,")
        assert cfg.parse_default_headers() == {"X-A": "1", "X-B": "2"}

    def test_value_may_contain_equals(self):
        # Only the first "=" splits — values with "=" survive intact.
        cfg = _config(default_headers="Authorization=Bearer a=b")
        assert cfg.parse_default_headers() == {"Authorization": "Bearer a=b"}

    def test_empty_default(self):
        assert _config().parse_default_headers() == {}


class TestParseCsv:
    def test_strip_and_drop_empties(self):
        cfg = _config()
        assert cfg.parse_csv(" get , post ,, put ") == ["get", "post", "put"]

    def test_does_not_lowercase(self):
        # Case is left to callers — tags are case-sensitive.
        cfg = _config()
        assert cfg.parse_csv("Gameplay,Admin") == ["Gameplay", "Admin"]

    def test_empty(self):
        assert _config().parse_csv("") == []


class TestMtlsClientCert:
    """mTLS/NPE client cert for an upstream that authenticates the caller."""

    def test_defaults_to_no_client_cert(self):
        cfg = _config()
        assert cfg.client_cert_path is None
        assert cfg.client_key_path is None

    def test_both_paths_set_is_valid(self):
        cfg = _config(
            client_cert_path="/etc/fangorn/client-cert/tls.crt",
            client_key_path="/etc/fangorn/client-cert/tls.key",
        )
        assert cfg.client_cert_path == "/etc/fangorn/client-cert/tls.crt"
        assert cfg.client_key_path == "/etc/fangorn/client-cert/tls.key"

    @pytest.mark.parametrize(
        "overrides",
        [
            {"client_cert_path": "/c/tls.crt"},  # cert without key
            {"client_key_path": "/c/tls.key"},  # key without cert
        ],
    )
    def test_cert_and_key_must_both_be_set(self, overrides):
        # A half-configured mTLS pair silently does a plain TLS handshake and
        # fails at the upstream with an opaque 4xx — reject it at load time.
        with pytest.raises(ValidationError, match="both be set or both unset"):
            _config(**overrides)

    def test_client_cert_helper_returns_tuple_or_none(self):
        # The shared MCPServerSettings.client_cert() helper the lifespans pass to
        # httpx — a set pair becomes a (cert, key) tuple, unset becomes None.
        assert _config().client_cert() is None
        cfg = _config(client_cert_path="/c/tls.crt", client_key_path="/c/tls.key")
        assert cfg.client_cert() == ("/c/tls.crt", "/c/tls.key")
