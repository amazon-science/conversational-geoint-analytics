"""Tests for heartwood CORS configuration."""

import os
from unittest.mock import patch

from fangorn.heartwood.config.cors import (
    CORS_ALLOWED_HEADERS,
    CORS_ALLOWED_METHODS,
    DEFAULT_ORIGINS,
    PRODUCTION_ORIGINS,
    get_cors_origins,
)


class TestGetCorsOrigins:
    def test_default_origins(self):
        with patch.dict(os.environ, {}, clear=True):
            origins = get_cors_origins()
            assert origins == DEFAULT_ORIGINS

    def test_allow_all(self):
        with patch.dict(os.environ, {"FANGORN_CORS_ALLOW_ALL": "true"}):
            origins = get_cors_origins()
            assert origins == ["*"]

    def test_allow_all_case_insensitive(self):
        with patch.dict(os.environ, {"FANGORN_CORS_ALLOW_ALL": "True"}):
            origins = get_cors_origins()
            assert origins == ["*"]

    def test_custom_origins(self):
        with patch.dict(
            os.environ,
            {
                "FANGORN_CORS_ORIGINS": "https://app.example.com,https://admin.example.com",
                "FANGORN_CORS_ALLOW_ALL": "false",
            },
        ):
            origins = get_cors_origins()
            assert origins == ["https://app.example.com", "https://admin.example.com"]

    def test_custom_origins_with_spaces(self):
        with patch.dict(
            os.environ,
            {
                "FANGORN_CORS_ORIGINS": " https://a.com , https://b.com ",
                "FANGORN_CORS_ALLOW_ALL": "false",
            },
        ):
            origins = get_cors_origins()
            assert origins == ["https://a.com", "https://b.com"]

    def test_allow_all_takes_precedence(self):
        with patch.dict(
            os.environ,
            {
                "FANGORN_CORS_ORIGINS": "https://app.example.com",
                "FANGORN_CORS_ALLOW_ALL": "true",
            },
        ):
            origins = get_cors_origins()
            assert origins == ["*"]


class TestCorsConstants:
    def test_allowed_headers_includes_auth(self):
        assert "Authorization" in CORS_ALLOWED_HEADERS

    def test_allowed_headers_includes_content_type(self):
        assert "Content-Type" in CORS_ALLOWED_HEADERS

    def test_allowed_headers_includes_fangorn_headers(self):
        assert "X-Fangorn-Workspace" in CORS_ALLOWED_HEADERS

    def test_allowed_headers_includes_otel(self):
        assert "traceparent" in CORS_ALLOWED_HEADERS

    def test_allowed_methods(self):
        assert "GET" in CORS_ALLOWED_METHODS
        assert "POST" in CORS_ALLOWED_METHODS
        assert "PUT" in CORS_ALLOWED_METHODS
        assert "DELETE" in CORS_ALLOWED_METHODS

    def test_production_origins(self):
        assert len(PRODUCTION_ORIGINS) > 0
