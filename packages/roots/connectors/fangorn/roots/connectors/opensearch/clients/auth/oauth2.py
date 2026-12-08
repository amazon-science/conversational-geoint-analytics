"""OAuth2 client credentials authentication provider."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import httpx

from fangorn.heartwood.logging import logger
from fangorn.roots.connectors.opensearch.models.exceptions import OpenSearchAuthError

if TYPE_CHECKING:
    from fangorn.roots.connectors.opensearch.config import OpenSearchConfig


class OAuth2Auth:
    """Auth provider using OAuth2 client credentials flow.

    Obtains access tokens from a token endpoint using client ID/secret,
    caches them, and refreshes before expiry.

    Args:
        config: OpenSearch connector configuration with OAuth2 settings.
    """

    def __init__(self, config: OpenSearchConfig):
        self._token_url = config.oauth2_token_url
        self._client_id = config.oauth2_client_id
        self._client_secret = config.oauth2_client_secret.get_secret_value()
        self._scope = config.oauth2_scope

        self._cached_token: str | None = None
        self._token_expiry: float = 0.0

        logger.debug("OAuth2 client credentials auth provider initialized")

    async def get_auth_headers(self) -> dict[str, str]:
        """Return authorization header with a fresh or cached token."""
        if self._cached_token and time.time() < (self._token_expiry - 30):
            return {"authorization": f"Bearer {self._cached_token}"}

        logger.debug("Refreshing OAuth2 access token")
        token, expires_in = await self._fetch_token()
        self._cached_token = token
        self._token_expiry = time.time() + expires_in
        return {"authorization": f"Bearer {token}"}

    async def _fetch_token(self) -> tuple[str, int]:
        """Fetch a new access token from the token endpoint.

        Returns:
            Tuple of (access_token, expires_in_seconds).

        Raises:
            OpenSearchAuthError: If token fetch fails.
        """
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(10)) as client:
                data = {
                    "grant_type": "client_credentials",
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                }
                if self._scope:
                    data["scope"] = self._scope

                response = await client.post(self._token_url, data=data)
                response.raise_for_status()

                body = response.json()
                access_token = body["access_token"]
                expires_in = body.get("expires_in", 3600)
                return access_token, expires_in

        except Exception as e:
            raise OpenSearchAuthError(f"OAuth2 token fetch failed: {e}") from e
