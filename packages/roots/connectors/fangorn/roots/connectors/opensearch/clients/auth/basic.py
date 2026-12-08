"""HTTP Basic authentication provider."""

import base64


class BasicAuth:
    """Auth provider that sends HTTP Basic authentication.

    Args:
        username: The username.
        password: The password.
    """

    def __init__(self, username: str, password: str):
        credentials = f"{username}:{password}"
        self._encoded = base64.b64encode(credentials.encode()).decode()

    async def get_auth_headers(self) -> dict[str, str]:
        """Return the Basic auth header."""
        return {"authorization": f"Basic {self._encoded}"}
