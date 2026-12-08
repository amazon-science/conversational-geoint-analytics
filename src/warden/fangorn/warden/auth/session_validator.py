"""Session cookie validation for ext-authz and session-exchange.

Validates better-auth session cookies by querying Warden's own sessions table.
Better-auth's custom adapter routes all session writes through Warden's CRUD API.

A cookie names a session only if better-auth signed it: its value is
``token.base64(HMAC-SHA256(secret, token))`` under the UI's better-auth secret.
The row alone is not proof of sign-in, so a token known without its signature
exchanges for nothing.
"""

import base64
import hashlib
import hmac
import time
from http.cookies import SimpleCookie
from urllib.parse import unquote

import asyncpg
from pydantic import SecretStr

from fangorn.heartwood.logging import logger

_SESSION_QUERY = """
SELECT user_id
FROM sessions
WHERE token = $1 AND expires_at > now()
LIMIT 1
"""


class SessionStoreUnavailable(Exception):
    """The session store could not be reached, so session state is unknown.

    Not a validation failure. Callers should surface 503, not 401/403 — the user's
    session may well be valid.
    """


class SessionValidator:
    """Validates session cookies against Warden's sessions table."""

    def __init__(
        self,
        pool: asyncpg.Pool,
        cookie_name: str = "fangorn_session_token",
        *,
        secret: SecretStr | str | None,
        mismatch_warning_interval_seconds: float,
    ):
        """Create a validator.

        Args:
            pool: Warden's database pool.
            cookie_name: The better-auth session cookie's name.
            secret: The UI's better-auth secret, which signs the cookie. None
                fails closed: no cookie names a session.
            mismatch_warning_interval_seconds: At most one signature-mismatch
                warning per this many seconds; the rest are counted and
                reported with the next one.
        """
        self._pool = pool
        self._cookie_name = cookie_name
        if isinstance(secret, SecretStr):
            secret = secret.get_secret_value()
        self._secret = secret.encode() if secret else None
        self._mismatch_warning_interval = mismatch_warning_interval_seconds
        self._last_mismatch_warning: float | None = None
        self._suppressed_mismatches = 0
        if self._secret is None:
            logger.warning(
                "session_validator: no session cookie secret configured; "
                "every session cookie will be refused"
            )

    def _verified_token(self, value: str) -> str | None:
        """The session token of a better-auth signed cookie value, else None."""
        token, dot, signature = value.rpartition(".")
        if not (dot and token and signature and self._secret):
            return None
        expected = base64.b64encode(
            hmac.new(self._secret, token.encode(), hashlib.sha256).digest()
        ).decode()
        if not hmac.compare_digest(signature.encode(), expected.encode()):
            self._warn_signature_mismatch()
            return None
        return token

    def _warn_signature_mismatch(self) -> None:
        """Warn, rate-limited, that a well-formed cookie failed its signature.

        A forged cookie, or a UI and Warden that disagree on the secret — the
        latter logs everyone out, so it must be visible. Never logs the cookie.
        """
        now = time.monotonic()
        last = self._last_mismatch_warning
        if last is not None and now - last < self._mismatch_warning_interval:
            self._suppressed_mismatches += 1
            return
        suppressed, self._suppressed_mismatches = self._suppressed_mismatches, 0
        self._last_mismatch_warning = now
        logger.warning(
            "session_validator: session cookie signature mismatch (forged, or "
            "the UI signs with a different secret); {} more suppressed in the "
            "last {:.0f}s",
            suppressed,
            self._mismatch_warning_interval,
        )

    def _extract_cookie(self, cookie_header: str) -> str | None:
        try:
            cookie = SimpleCookie()
            cookie.load(cookie_header)
            morsel = cookie.get(self._cookie_name)
            if not morsel:
                # Production cookies use __Secure- prefix (HTTPS best practice)
                morsel = cookie.get(f"__Secure-{self._cookie_name}")
            if not morsel:
                return None
            return self._verified_token(unquote(morsel.value))
        except Exception:
            return None

    async def validate_cookie(self, cookie_header: str) -> str | None:
        """Return the session's user_id, or None if there is no valid session.

        Raises:
            SessionStoreUnavailable: the store could not be reached, so whether a
                session exists is unknown. Distinct from None — a caller must not
                treat "cannot tell" as "not authenticated", which is how a Postgres
                blip came to look like a logout to the browser.
        """
        token = self._extract_cookie(cookie_header)
        if not token:
            logger.debug(
                "session_validator: no token extracted from cookie header (len={})",
                len(cookie_header),
            )
            return None
        logger.debug(
            "session_validator: extracted token: {} (len={})", token[:8], len(token)
        )

        try:
            row = await self._pool.fetchrow(_SESSION_QUERY, token)
        except Exception as e:
            logger.warning(
                "session_validator: query failed: {} ({})", type(e).__name__, e
            )
            raise SessionStoreUnavailable(
                f"session store unreachable: {type(e).__name__}"
            ) from e
        if row is None:
            logger.debug("session_validator: no session found for token")
            return None
        logger.debug("session_validator: validated user {}", row["user_id"])
        return row["user_id"]
