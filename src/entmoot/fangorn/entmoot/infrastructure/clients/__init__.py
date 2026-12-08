"""Infrastructure clients for external services.

Contains HTTP clients for:
- XylemClient: Gateway tool discovery and invocation
- ClientPool: Shared HTTP connection pool for client reuse
- ValkeyClient: Valkey for execution coordination, job queues, and agent memory

For WardenClient and related errors, import from fangorn.warden.client.
For create_warden_client factory, import from fangorn.entmoot.infrastructure.clients.warden.
"""

from fangorn.entmoot.infrastructure.clients.pool import ClientPool
from fangorn.entmoot.infrastructure.clients.valkey import ValkeyClient
from fangorn.entmoot.infrastructure.clients.warden import create_warden_client
from fangorn.entmoot.infrastructure.clients.xylem import XylemClient

__all__ = [
    "ClientPool",
    "ValkeyClient",
    "XylemClient",
    "create_warden_client",
]
