"""Auth provider protocol and factory."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from fangorn.roots.connectors.opensearch.config import OpenSearchConfig


class AuthProvider(Protocol):
    """Protocol for pluggable authentication providers.

    Each provider implements get_auth_headers() which returns
    the headers to include in each outgoing request.
    """

    async def get_auth_headers(self) -> dict[str, str]:
        """Return authentication headers for the request.

        Returns:
            Dict of header name → value to include in the HTTP request.
        """
        ...


def create_auth_provider(config: OpenSearchConfig) -> AuthProvider:
    """Factory that creates the appropriate auth provider from config.

    Args:
        config: OpenSearch connector configuration.

    Returns:
        An AuthProvider instance matching the configured auth_type.

    Raises:
        ValueError: If auth_type is not recognized.
    """
    match config.auth_type:
        case "none":
            from fangorn.roots.connectors.opensearch.clients.auth.none_auth import (  # noqa: PLC0415
                NoAuth,
            )

            return NoAuth()
        case "api_key":
            from fangorn.roots.connectors.opensearch.clients.auth.api_key import (  # noqa: PLC0415
                ApiKeyAuth,
            )

            return ApiKeyAuth(
                api_key=config.api_key.get_secret_value(),
                header_name=config.api_key_header,
            )
        case "basic":
            from fangorn.roots.connectors.opensearch.clients.auth.basic import BasicAuth  # noqa: PLC0415

            return BasicAuth(
                username=config.auth_username,
                password=config.auth_password.get_secret_value(),
            )
        case "jwt_kms":
            from fangorn.roots.connectors.opensearch.clients.auth.jwt_kms import (  # noqa: PLC0415
                JwtKmsAuth,
            )

            return JwtKmsAuth(config=config)
        case "oauth2_client_credentials":
            from fangorn.roots.connectors.opensearch.clients.auth.oauth2 import (  # noqa: PLC0415
                OAuth2Auth,
            )

            return OAuth2Auth(config=config)
        case _:
            raise ValueError(
                f"Unknown auth type: {config.auth_type}. "
                f"Supported: none, api_key, basic, jwt_kms, oauth2_client_credentials"
            )
