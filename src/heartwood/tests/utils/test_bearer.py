"""Tests for the shared Bearer-token parser."""

import pytest

from fangorn.heartwood.utils.bearer import extract_bearer_token


class TestExtractBearerToken:
    @pytest.mark.parametrize(
        "header",
        ["Bearer tok", "bearer tok", "BEARER tok", "  Bearer   tok  "],
    )
    def test_scheme_is_case_insensitive(self, header):
        assert extract_bearer_token(header) == "tok"

    @pytest.mark.parametrize("header", ["tok", "Basic dXNlcjpwYXNz", "Bearertok"])
    def test_bare_token_or_other_scheme_is_no_bearer_token(self, header):
        assert extract_bearer_token(header) is None

    @pytest.mark.parametrize("header", [None, ""])
    def test_absent_header_is_none(self, header):
        assert extract_bearer_token(header) is None

    @pytest.mark.parametrize("header", ["Bearer", "Bearer ", "bearer   "])
    def test_scheme_without_credentials_is_empty(self, header):
        assert extract_bearer_token(header) == ""
