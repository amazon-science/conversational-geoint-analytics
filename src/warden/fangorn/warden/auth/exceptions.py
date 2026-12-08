"""Authentication exceptions for Warden."""


class JWTValidationError(Exception):
    """Raised when JWT validation fails.

    This exception is raised when:
    - Token is expired
    - Token signature is invalid
    - Token is malformed
    - Required claims are missing
    - Audience or issuer validation fails
    """

    pass


class JWTExpiredError(JWTValidationError):
    """The token's signature was valid but it has expired.

    A subclass so every existing `except JWTValidationError` still catches it, but
    callers that care can distinguish "refresh and retry" from "this token is not
    ours". Without the distinction an expired token reached the client as
    AUTH_INVALID and the UI could not offer a refresh.
    """


class JWKSFetchError(Exception):
    """Raised when the JWKS endpoint is unreachable.

    This is a transient infrastructure error, not a token validation
    failure. The token may be perfectly valid but we cannot verify it
    because the identity provider's key endpoint is unavailable.
    """

    pass
