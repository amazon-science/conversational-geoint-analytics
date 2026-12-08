"""Warden client factory for Entmoot.

Provides factory function for creating configured WardenClient instances.
For WardenClient and related errors, import directly from fangorn.warden.client.

Requirements:
    - 7.1: Request authorization from Warden before execution
    - 7.2: Request authorization from Warden for each tool call
"""

from fangorn.entmoot.config import EntmootConfig
from fangorn.warden.client import WardenClient


def create_warden_client(config: EntmootConfig | None = None) -> WardenClient:
    """Create a configured WardenClient for Entmoot.

    Factory function that creates a WardenClient using Entmoot's
    configuration. Uses ENTMOOT_WARDEN_URL environment variable
    or the provided config.

    Args:
        config: Optional EntmootConfig. If not provided, loads from environment.

    Returns:
        Configured WardenClient instance

    Example:
        ```python
        from fangorn.entmoot.infrastructure.clients.warden import create_warden_client

        # Using default config from environment
        warden = create_warden_client()

        # Using explicit config
        config = EntmootConfig(warden_url="http://warden:8010")
        warden = create_warden_client(config)
        ```
    """
    if config is None:
        config = EntmootConfig()

    return WardenClient(base_url=config.warden_url)


__all__ = ["create_warden_client"]
