"""Pluggable authentication providers for the OpenSearch connector."""

from fangorn.roots.connectors.opensearch.clients.auth.base import (
    AuthProvider,
    create_auth_provider,
)

__all__ = ["AuthProvider", "create_auth_provider"]
