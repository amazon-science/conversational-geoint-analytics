"""Tests for heartwood session exceptions."""

from fangorn.heartwood.exceptions.base import FangornError, NotFoundError
from fangorn.heartwood.exceptions.session import (
    MessageNotFoundError,
    SessionAlreadyExistsError,
    SessionError,
    SessionExpiredError,
    SessionInvalidStateError,
    SessionNotFoundError,
)


class TestSessionExceptions:
    def test_session_error(self):
        error = SessionError("Session failure")
        assert isinstance(error, FangornError)
        assert str(error) == "Session failure"

    def test_session_not_found_error(self):
        error = SessionNotFoundError("Session missing")
        assert isinstance(error, NotFoundError)

    def test_session_already_exists_error(self):
        error = SessionAlreadyExistsError("Already exists")
        assert isinstance(error, FangornError)

    def test_session_expired_error(self):
        error = SessionExpiredError("Session expired")
        assert isinstance(error, FangornError)

    def test_session_invalid_state_error(self):
        error = SessionInvalidStateError("Invalid state")
        assert isinstance(error, FangornError)

    def test_message_not_found_error(self):
        error = MessageNotFoundError("Message missing")
        assert isinstance(error, NotFoundError)


class TestSessionUnrecoverableClassification:
    """Session states that no retry can clear carry SESSION_UNRECOVERABLE.

    Clients branch on this code to offer a new session instead of a retry, so the
    code — not the exception class name — is the contract. Crucially it must NOT
    be SERVICE_UNAVAILABLE, which is classified transient (see
    ``_TRANSIENT_ERROR_CODES`` in ``fangorn.warden.client.client``) and tells callers to
    retry with backoff.
    """

    def test_expired_and_invalid_state_default_to_session_unrecoverable(self):
        from fangorn.heartwood.exceptions.codes import ErrorCode

        assert (
            SessionExpiredError("expired").error_code == ErrorCode.SESSION_UNRECOVERABLE
        )
        assert (
            SessionInvalidStateError("bad state").error_code
            == ErrorCode.SESSION_UNRECOVERABLE
        )

    def test_session_unrecoverable_is_not_the_transient_code(self):
        from fangorn.heartwood.exceptions.codes import ErrorCode

        assert ErrorCode.SESSION_UNRECOVERABLE != ErrorCode.SERVICE_UNAVAILABLE

    def test_recoverable_session_errors_keep_their_own_codes(self):
        """A missing or duplicate session is not an unrecoverable one."""
        from fangorn.heartwood.exceptions.codes import ErrorCode

        assert (
            SessionNotFoundError("missing").error_code
            != ErrorCode.SESSION_UNRECOVERABLE
        )
        assert (
            SessionAlreadyExistsError("dupe").error_code
            != ErrorCode.SESSION_UNRECOVERABLE
        )
