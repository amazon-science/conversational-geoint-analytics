"""API key authentication provider."""


class ApiKeyAuth:
    """Auth provider that sends an API key in a configurable header.

    Args:
        api_key: The API key value.
        header_name: Header name to use (default: X-Api-Key).
    """

    def __init__(self, api_key: str, header_name: str = "X-Api-Key"):
        self._api_key = api_key
        self._header_name = header_name

    async def get_auth_headers(self) -> dict[str, str]:
        """Return the API key header."""
        return {self._header_name: self._api_key}
