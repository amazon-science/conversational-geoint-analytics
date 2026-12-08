"""No-auth provider for public APIs."""


class NoAuth:
    """Auth provider that adds no authentication headers."""

    async def get_auth_headers(self) -> dict[str, str]:
        """Return empty headers — no auth required."""
        return {}
