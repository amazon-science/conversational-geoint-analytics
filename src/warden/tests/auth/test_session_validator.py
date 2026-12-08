"""Tests for session cookie validation via direct DB query."""

import base64
import hashlib
import hmac
from unittest.mock import AsyncMock
from urllib.parse import quote

import pytest

from fangorn.warden.auth.session_validator import SessionValidator

SECRET = "test-better-auth-secret"
INTERVAL = 60.0


@pytest.fixture
def mock_pool():
    return AsyncMock()


@pytest.fixture
def validator(mock_pool):
    return SessionValidator(
        pool=mock_pool,
        cookie_name="fangorn_session_token",
        secret=SECRET,
        mismatch_warning_interval_seconds=INTERVAL,
    )


def sign(token: str, secret: str = SECRET) -> str:
    """A cookie value as better-auth signs it, URL-encoded as a browser sends it."""
    digest = hmac.new(secret.encode(), token.encode(), hashlib.sha256).digest()
    return quote(f"{token}.{base64.b64encode(digest).decode()}", safe="")


def make_cookie_header(token: str, name: str = "fangorn_session_token") -> str:
    return f"{name}={sign(token)}; other_cookie=abc"


class TestExtractCookie:
    def test_extracts_token_of_signed_cookie(self, validator):
        header = f"fangorn_session_token={sign('abc123')}; other=xyz"
        assert validator._extract_cookie(header) == "abc123"

    def test_url_decodes_cookie_value(self, validator):
        header = f"fangorn_session_token={sign('token+value')}; other=xyz"
        assert validator._extract_cookie(header) == "token+value"

    def test_unsigned_token_is_refused(self, validator):
        header = "fangorn_session_token=plainTokenNoSignature; other=xyz"
        assert validator._extract_cookie(header) is None

    def test_wrong_signature_is_refused(self, validator):
        header = "fangorn_session_token=tokenValue.hmacSignatureHere; other=xyz"
        assert validator._extract_cookie(header) is None

    def test_signature_of_another_token_is_refused(self, validator):
        signature = sign("other").rpartition(".")[2]
        header = f"fangorn_session_token=tokenValue.{signature}"
        assert validator._extract_cookie(header) is None

    def test_extracts_secure_prefixed_cookie(self, validator):
        header = f"__Secure-fangorn_session_token={sign('secureToken')}; other=xyz"
        assert validator._extract_cookie(header) == "secureToken"

    def test_prefers_base_name_over_secure_prefix(self, validator):
        header = (
            f"fangorn_session_token={sign('baseToken')}; "
            f"__Secure-fangorn_session_token={sign('secureToken')}"
        )
        assert validator._extract_cookie(header) == "baseToken"

    def test_returns_none_when_missing(self, validator):
        header = "other=xyz; another=123"
        assert validator._extract_cookie(header) is None

    def test_returns_none_on_empty(self, validator):
        assert validator._extract_cookie("") is None

    def test_handles_malformed_cookie(self, validator):
        assert validator._extract_cookie(";;;") is None

    def test_no_secret_refuses_every_cookie(self, mock_pool):
        validator = SessionValidator(
            pool=mock_pool, secret=None, mismatch_warning_interval_seconds=INTERVAL
        )
        header = f"fangorn_session_token={sign('abc123')}"
        assert validator._extract_cookie(header) is None


class TestValidateCookie:
    @pytest.mark.anyio
    async def test_valid_session_returns_user_id(self, validator, mock_pool):
        mock_pool.fetchrow.return_value = {"user_id": "user-123"}

        result = await validator.validate_cookie(make_cookie_header("valid-token"))
        assert result == "user-123"
        mock_pool.fetchrow.assert_called_once()

    @pytest.mark.anyio
    async def test_expired_session_returns_none(self, validator, mock_pool):
        mock_pool.fetchrow.return_value = None

        result = await validator.validate_cookie(make_cookie_header("expired-token"))
        assert result is None

    @pytest.mark.anyio
    async def test_no_cookie_returns_none(self, validator, mock_pool):
        result = await validator.validate_cookie("other=xyz")
        assert result is None
        mock_pool.fetchrow.assert_not_called()

    @pytest.mark.anyio
    async def test_empty_header_returns_none(self, validator, mock_pool):
        result = await validator.validate_cookie("")
        assert result is None
        mock_pool.fetchrow.assert_not_called()

    @pytest.mark.anyio
    async def test_db_error_raises_rather_than_returning_none(
        self, validator, mock_pool
    ):
        """A store failure must be distinguishable from "no valid session".

        Returning None conflated the two, and the two consumers then disagreed on
        what it meant: /ext-authz answered 403, /token/sessions answered 401. Both
        were wrong — the session may well be valid.
        """
        from fangorn.warden.auth.session_validator import SessionStoreUnavailable

        mock_pool.fetchrow.side_effect = Exception("connection lost")

        with pytest.raises(SessionStoreUnavailable):
            await validator.validate_cookie(make_cookie_header("token"))

    @pytest.mark.anyio
    async def test_custom_cookie_name(self, mock_pool):
        validator = SessionValidator(
            pool=mock_pool,
            cookie_name="__Secure-fangorn_session",
            secret=SECRET,
            mismatch_warning_interval_seconds=INTERVAL,
        )
        mock_pool.fetchrow.return_value = {"user_id": "u1"}

        result = await validator.validate_cookie(
            f"__Secure-fangorn_session={sign('tok123')}; other=x"
        )
        assert result == "u1"

    @pytest.mark.anyio
    async def test_passes_token_to_query(self, validator, mock_pool):
        mock_pool.fetchrow.return_value = {"user_id": "u1"}

        await validator.validate_cookie(make_cookie_header("my-session-token"))
        args = mock_pool.fetchrow.call_args
        assert args[0][1] == "my-session-token"

    @pytest.mark.anyio
    async def test_strips_signature_before_query(self, validator, mock_pool):
        mock_pool.fetchrow.return_value = {"user_id": "u1"}

        await validator.validate_cookie(make_cookie_header("realToken123"))
        args = mock_pool.fetchrow.call_args
        assert args[0][1] == "realToken123"

    @pytest.mark.anyio
    async def test_unsigned_cookie_never_reaches_the_store(self, validator, mock_pool):
        result = await validator.validate_cookie("fangorn_session_token=raw-token")
        assert result is None
        mock_pool.fetchrow.assert_not_called()

    @pytest.mark.anyio
    async def test_url_decodes_before_query(self, validator, mock_pool):
        mock_pool.fetchrow.return_value = {"user_id": "u1"}

        await validator.validate_cookie(make_cookie_header("token+value"))
        args = mock_pool.fetchrow.call_args
        assert args[0][1] == "token+value"
