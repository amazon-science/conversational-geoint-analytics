"""Header constants for Fangorn platform.

This module defines HTTP header names used for identity, workspace,
and execution context propagation across services. All services should
use these constants to ensure consistent header naming.

Note: Distributed tracing is handled by OTEL via traceparent/tracestate
headers, so X-Trace-ID and X-Request-ID are not defined here.
"""

HEADER_WORKSPACE_ID = "X-Fangorn-Workspace"
"""HTTP header for primary workspace ID (write access)."""

HEADER_EXECUTION_ID = "X-Fangorn-Execution"
"""HTTP header for Warden-minted execution ID."""

# Introspection
INTROSPECTION_SERVER_ID = "xylem-workspace"
"""Server id hosting Xylem's own read-only introspection tools.

Output from this server is never persisted as a workspace object — it describes
the catalogue rather than adding to it. Compared against by both invocation
paths, so it lives here rather than as a literal in each.
"""
