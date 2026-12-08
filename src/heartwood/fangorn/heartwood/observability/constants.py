"""OpenTelemetry span attribute constants for Fangorn platform.

This module defines span attribute names used for distributed tracing.
Uses OTEL semantic conventions where applicable.
"""

__all__ = [
    "ATTR_EXECUTION_ID",
    "ATTR_MCP_SERVER",
    "ATTR_MCP_TOOL",
    "ATTR_RPC_SYSTEM",
    "ATTR_WORKSPACE_ID",
]

ATTR_EXECUTION_ID = "fangorn.execution_id"
"""Span attribute for Warden-minted execution ID."""

ATTR_WORKSPACE_ID = "fangorn.workspace_id"
"""Span attribute for primary workspace ID."""

ATTR_MCP_SERVER = "mcp.server"
"""Span attribute for MCP server name."""

ATTR_MCP_TOOL = "mcp.tool"
"""Span attribute for MCP tool name."""

# OTEL semantic convention for RPC system
# Defined directly to avoid deprecated SpanAttributes import
# See: https://opentelemetry.io/docs/specs/semconv/rpc/rpc-spans/
ATTR_RPC_SYSTEM = "rpc.system"
"""Span attribute for RPC system (OTEL semantic convention)."""
