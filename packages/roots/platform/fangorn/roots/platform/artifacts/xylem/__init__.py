"""Shared Xylem gateway connection for Roots servers.

Any roots server (or a sub-agent running inside one) that needs to reach back
to the platform — to discover tools, resolve dataset metadata, or read a sample
— should do so through :class:`XylemConnection` rather than hand-rolling an
``httpx.AsyncClient`` against ``config.xylem_url``.

Two things this centralises:

- **One configured connection.** :meth:`XylemConnection.from_config` builds the
  client once (base URL, timeout, retry) so every server shares the same
  transport settings instead of each ``app.py`` re-deriving them.
- **Discovery flows through xylem.** "Which tools are analytic?" is answered by
  asking the gateway (``/api/v1/gateway/tools/search?server_id=roots-platform-analytics``),
  not by a hardcoded copy of another server's tool names. The gateway is the
  execution boundary and the source of truth for the tool registry, so traffic
  and the answer both go through it — a tool added or renamed on the analytics
  server is picked up without a code change here.
"""

from fangorn.roots.platform.artifacts.xylem.connection import (
    ANALYTICS_SERVER_ID,
    DatasetContext,
    XylemConnection,
)

__all__ = [
    "ANALYTICS_SERVER_ID",
    "DatasetContext",
    "XylemConnection",
]
