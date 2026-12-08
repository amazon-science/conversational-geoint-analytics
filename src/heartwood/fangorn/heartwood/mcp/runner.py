"""Single uvicorn entry point for MCP servers.

Every MCP server process starts through :func:`run_server`, so each
``MCPServerSettings`` knob that uvicorn needs is forwarded in one place.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import uvicorn

if TYPE_CHECKING:
    from starlette.types import ASGIApp

    from fangorn.heartwood.mcp.models import MCPServerSettings


def run_server(
    app: str | ASGIApp,
    settings: MCPServerSettings,
    *,
    factory: bool = False,
    log_level: str | None = None,
) -> None:
    """Run an MCP server under uvicorn with the configured bind and timeouts.

    Passes ``host``, ``port``, ``timeout_keep_alive`` (kept above the gateway's
    upstream idle timeout so Envoy never reuses a connection uvicorn just
    reaped) and ``timeout_graceful_shutdown`` (drain in-flight requests on
    SIGTERM) from ``settings``. See ``MCPServerSettings`` for each value.

    Args:
        app: ASGI application, or an ``"module:attr"`` import string.
        settings: Server settings supplying the bind address and timeouts.
        factory: Treat ``app`` as a zero-argument factory returning the app.
        log_level: uvicorn log level; ``None`` keeps uvicorn's default.
    """
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        factory=factory,
        log_level=log_level,
        timeout_keep_alive=settings.timeout_keep_alive,
        timeout_graceful_shutdown=settings.timeout_graceful_shutdown,
    )
