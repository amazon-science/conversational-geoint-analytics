"""Regression tests: session cookies must carry a valid better-auth signature.

better-auth signs the session cookie as ``<token>.<base64 HMAC-SHA256(secret,
token)>``. Warden must verify that signature before looking the token up, so a
raw session token on its own (or with a made-up signature) is not a session.
"""

import base64
import hashlib
import hmac
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from fangorn.heartwood.logging import logger
from fangorn.warden.api.routes import ext_authz, token_exchange
from fangorn.warden.auth import session_validator
from fangorn.warden.auth.session_validator import SessionValidator

SECRET = "test-better-auth-secret"
COOKIE = "fangorn_session_token"
INTERVAL = 60.0


def _sign(token: str, secret: str = SECRET) -> str:
    digest = hmac.new(secret.encode(), token.encode(), hashlib.sha256).digest()
    return f"{token}.{base64.b64encode(digest).decode()}"


def _header(value: str) -> str:
    return f"{COOKIE}={quote(value, safe='')}; other=abc"


@pytest.fixture
def pool():
    pool = AsyncMock()
    pool.fetchrow = AsyncMock(return_value={"user_id": "user-1"})
    return pool


@pytest.fixture
def validator(pool):
    return SessionValidator(
        pool=pool,
        cookie_name=COOKIE,
        secret=SECRET,
        mismatch_warning_interval_seconds=INTERVAL,
    )


@pytest.fixture
def warnings():
    """Every WARNING the validator logs, as its formatted message."""
    messages: list[str] = []
    handler_id = logger.add(
        lambda m: messages.append(m.record["message"]), level="WARNING"
    )
    yield messages
    logger.remove(handler_id)


@pytest.fixture
def clock(monkeypatch):
    """The validator's monotonic clock, set by the test."""
    now = [1000.0]
    monkeypatch.setattr(session_validator.time, "monotonic", lambda: now[0])
    return now


@pytest.mark.asyncio
class TestSignatureMismatchIsLogged:
    async def test_mismatch_warns_without_the_cookie(self, validator, warnings):
        value = _sign("tok123", "other-secret")

        assert await validator.validate_cookie(_header(value)) is None

        assert len(warnings) == 1
        assert "signature mismatch" in warnings[0]
        assert "tok123" not in warnings[0]
        assert value.rpartition(".")[2] not in warnings[0]

    async def test_mismatches_are_rate_limited_and_counted(
        self, validator, warnings, clock
    ):
        forged = _header(_sign("tok123", "other-secret"))
        for _ in range(3):
            await validator.validate_cookie(forged)
        assert len(warnings) == 1

        clock[0] += INTERVAL
        await validator.validate_cookie(forged)

        assert len(warnings) == 2
        assert "2 more suppressed" in warnings[1]

    async def test_interval_comes_from_the_constructor(self, pool, warnings, clock):
        validator = SessionValidator(
            pool=pool,
            cookie_name=COOKIE,
            secret=SECRET,
            mismatch_warning_interval_seconds=5.0,
        )
        forged = _header(_sign("tok123", "other-secret"))
        await validator.validate_cookie(forged)

        clock[0] += 4.0
        await validator.validate_cookie(forged)
        assert len(warnings) == 1

        clock[0] += 1.0
        await validator.validate_cookie(forged)
        assert len(warnings) == 2

    @pytest.mark.parametrize(
        "header",
        ["other=abc", _header("tok123"), _header("tok123."), _header(".sig")],
        ids=["no-cookie", "unsigned", "empty-signature", "empty-token"],
    )
    async def test_missing_or_malformed_cookie_does_not_warn(
        self, validator, warnings, header
    ):
        assert await validator.validate_cookie(header) is None
        assert warnings == []


@pytest.mark.asyncio
class TestSessionCookieSignature:
    async def test_validly_signed_cookie_is_accepted(self, validator, pool):
        assert await validator.validate_cookie(_header(_sign("tok123"))) == "user-1"
        pool.fetchrow.assert_awaited_once()
        assert pool.fetchrow.await_args.args[1] == "tok123"

    async def test_unsigned_token_is_rejected(self, validator, pool):
        assert await validator.validate_cookie(_header("tok123")) is None
        pool.fetchrow.assert_not_awaited()

    async def test_forged_signature_is_rejected(self, validator, pool):
        assert await validator.validate_cookie(_header("tok123.Zm9yZ2Vk")) is None
        pool.fetchrow.assert_not_awaited()

    async def test_signature_from_another_secret_is_rejected(self, validator, pool):
        cookie = _sign("tok123", secret="some-other-secret")
        assert await validator.validate_cookie(_header(cookie)) is None
        pool.fetchrow.assert_not_awaited()


def _app(validator: SessionValidator) -> FastAPI:
    """Both cookie consumers, wired to a real validator."""
    app = FastAPI()
    app.include_router(ext_authz.router, prefix="/api/v1")
    app.include_router(token_exchange.router, prefix="/api/v1")
    app.state.jwks_ready = True
    app.state.session_validator = validator
    app.state.workspace_store = MagicMock()
    app.state.config = MagicMock()
    return app


COOKIE_CONSUMERS = (
    ("GET", "/api/v1/ext-authz", None),
    ("POST", "/api/v1/token/sessions", {"workspace_id": "ws-1"}),
)


class TestCookieConsumersRejectUnsignedCookies:
    @pytest.mark.parametrize(("method", "path", "body"), COOKIE_CONSUMERS)
    @pytest.mark.parametrize("value", ["tok123", "tok123.Zm9yZ2Vk"])
    def test_unsigned_or_forged_cookie_is_refused(
        self, validator, pool, method, path, body, value
    ):
        client = TestClient(_app(validator), raise_server_exceptions=False)
        response = client.request(
            method, path, json=body, headers={"Cookie": _header(value)}
        )
        assert response.status_code in (401, 403)
        pool.fetchrow.assert_not_awaited()

    @pytest.mark.parametrize(("method", "path", "body"), COOKIE_CONSUMERS)
    def test_signed_cookie_reaches_the_session_store(
        self, validator, pool, method, path, body
    ):
        client = TestClient(_app(validator), raise_server_exceptions=False)
        client.request(
            method, path, json=body, headers={"Cookie": _header(_sign("tok123"))}
        )
        pool.fetchrow.assert_awaited_once()
        assert pool.fetchrow.await_args.args[1] == "tok123"
