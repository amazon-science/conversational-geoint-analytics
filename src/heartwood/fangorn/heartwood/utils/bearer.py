"""Bearer-token extraction from an ``Authorization`` header (RFC 6750 / 7235).

Every entry point that reads a Bearer token uses this one parser, so they agree
on two rules: the scheme name is
matched case-insensitively (``bearer`` is as valid as ``Bearer``), and a header
without the ``Bearer`` scheme — a bare token, or ``Basic ...`` — carries no
Bearer token at all.
"""

BEARER_SCHEME = "bearer"


def extract_bearer_token(authorization: str | None) -> str | None:
    """Return the credentials of a ``Bearer`` Authorization header.

    Args:
        authorization: The raw ``Authorization`` header value, if any.

    Returns:
        ``None`` when the header is absent or uses another scheme (including a
        bare token with no scheme); ``""`` when the scheme is ``Bearer`` but no
        credentials follow; otherwise the token.
    """
    if not authorization:
        return None
    scheme, _, credentials = authorization.strip().partition(" ")
    if scheme.lower() != BEARER_SCHEME:
        return None
    return credentials.strip()
