"""Tests for the Kubernetes TokenReview validator.

Mocks the API-server HTTP call and Warden's own credential files so the
validator's success/rejection/failure paths are covered without a cluster.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from fangorn.warden.auth.token_review import (
    TokenReviewError,
    TokenReviewValidator,
)


def _validator(tmp_path):
    """Validator with on-disk dummy SA token + CA so _api_credentials succeeds."""
    sa = tmp_path / "token"
    sa.write_text("warden-own-sa-token")
    ca = tmp_path / "ca.crt"
    ca.write_text("dummy-ca")
    return TokenReviewValidator(
        api_url="https://kubernetes.default.svc",
        audience="warden",
        sa_token_path=str(sa),
        ca_cert_path=str(ca),
    )


def _review_response(status: dict) -> MagicMock:
    resp = MagicMock(spec=httpx.Response)
    resp.raise_for_status = MagicMock()
    resp.json.return_value = {"status": status}
    return resp


def _patch_post(resp_or_exc):
    """Patch httpx.AsyncClient so .post returns/raises the given value."""
    client = AsyncMock()
    if isinstance(resp_or_exc, Exception):
        client.post = AsyncMock(side_effect=resp_or_exc)
    else:
        client.post = AsyncMock(return_value=resp_or_exc)
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=client)
    ctx.__aexit__ = AsyncMock(return_value=False)
    return patch("httpx.AsyncClient", return_value=ctx)


class TestTokenReviewValidator:
    @pytest.mark.asyncio
    async def test_valid_token_returns_identity(self, tmp_path):
        v = _validator(tmp_path)
        resp = _review_response({
            "authenticated": True,
            "audiences": ["warden"],
            "user": {
                "username": "system:serviceaccount:fangorn-platform:fangorn-platform"
            },
        })
        with _patch_post(resp):
            identity = await v.validate("caller-sa-token")
        assert identity is not None
        assert identity.username == (
            "system:serviceaccount:fangorn-platform:fangorn-platform"
        )
        assert "warden" in identity.audiences

    @pytest.mark.asyncio
    async def test_unauthenticated_returns_none(self, tmp_path):
        v = _validator(tmp_path)
        with _patch_post(_review_response({"authenticated": False})):
            assert await v.validate("bad") is None

    @pytest.mark.asyncio
    async def test_wrong_audience_returns_none(self, tmp_path):
        """Authenticated but token not bound to the required audience → reject."""
        v = _validator(tmp_path)
        resp = _review_response({
            "authenticated": True,
            "audiences": ["some-other-aud"],
            "user": {"username": "system:serviceaccount:x:y"},
        })
        with _patch_post(resp):
            assert await v.validate("t") is None

    @pytest.mark.asyncio
    async def test_status_error_returns_none(self, tmp_path):
        v = _validator(tmp_path)
        with _patch_post(_review_response({"error": "audience not allowed"})):
            assert await v.validate("t") is None

    @pytest.mark.asyncio
    async def test_empty_username_returns_none(self, tmp_path):
        v = _validator(tmp_path)
        resp = _review_response({
            "authenticated": True,
            "audiences": ["warden"],
            "user": {},
        })
        with _patch_post(resp):
            assert await v.validate("t") is None

    @pytest.mark.asyncio
    async def test_api_error_raises_token_review_error(self, tmp_path):
        """API server unreachable → TokenReviewError (caller fails closed)."""
        v = _validator(tmp_path)
        with _patch_post(httpx.ConnectError("refused")):
            with pytest.raises(TokenReviewError):
                await v.validate("t")

    @pytest.mark.asyncio
    async def test_http_status_error_raises(self, tmp_path):
        v = _validator(tmp_path)
        err = httpx.HTTPStatusError(
            "403", request=MagicMock(), response=MagicMock(status_code=403)
        )
        resp = MagicMock(spec=httpx.Response)
        resp.raise_for_status = MagicMock(side_effect=err)
        with _patch_post(resp):
            with pytest.raises(TokenReviewError):
                await v.validate("t")

    @pytest.mark.asyncio
    async def test_missing_own_credentials_raises(self):
        """Cannot read Warden's own SA token → TokenReviewError, never silent."""
        v = TokenReviewValidator(
            api_url="https://kubernetes.default.svc",
            audience="warden",
            sa_token_path="/nonexistent/token",
            ca_cert_path="/nonexistent/ca.crt",
        )
        with pytest.raises(TokenReviewError):
            await v.validate("t")
