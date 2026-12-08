"""Roots KServe inspection MCP server.

Read-only observability over deployed KServe endpoints. Invocation lives
in ``roots-mlops-capabilities`` (per-capability tools); this server is the
catalogue view into the serving infrastructure for operator dashboards.

Tools:
    - ListEndpoints: List available inference endpoints
    - GetEndpoint: Get endpoint status and metadata
"""

from fangorn.roots.mlops.kserve.config import KServeConfig

__all__ = ["KServeConfig"]
