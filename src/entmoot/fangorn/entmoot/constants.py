"""Shared constants for Entmoot.

Lives in its own module (with no Entmoot imports) so both configuration
and infrastructure layers can reference the same values without
creating an import cycle through ``fangorn.entmoot.config`` ↔
``fangorn.entmoot.infrastructure.clients``.
"""

from __future__ import annotations

from fangorn.heartwood.config.timeouts import TIMEOUTS

# Entmoot→Xylem HTTP timeout for tool invocation, in seconds.
#
# Must exceed Xylem's ``gateway_invocation`` timeout (default 300s,
# locally overridden to 1200s) so the gateway times out first and we
# surface a structured ``ToolTimeoutError`` instead of an httpx read timeout.
DEFAULT_TOOL_INVOCATION_TIMEOUT = TIMEOUTS.agent_execution

# Seconds uvicorn keeps an idle HTTP connection open before closing it. Must
# exceed the gateway's upstream connectionIdleTimeout (Envoy Gateway
# BackendTrafficPolicy, 300s on the entmoot route) so Envoy never reuses a
# connection uvicorn just reaped (an intermittent 503 UC). The main()
# entrypoint reads it from here; the chart's uvicorn command gets the same
# value from global.serverKeepAliveSeconds.
KEEP_ALIVE_TIMEOUT_S = 305
