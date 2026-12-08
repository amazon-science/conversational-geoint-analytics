"""OpenAPI MCP server entry point.

Mirrors ``fangorn.roots.mlops.capabilities.server`` — the ``app`` instance, lifespan
and ``tool_scope`` live in :mod:`fangorn.roots.connectors.openapi.app`; static tools live
in :mod:`fangorn.roots.connectors.openapi.tools` and register themselves at import time.
Dynamic per-operation tools are installed by the lifespan.
"""

from __future__ import annotations

import importlib

from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import run_server
from fangorn.heartwood.observability import configure_tracing, instrument_http_clients
from fangorn.roots.connectors.openapi.app import app, config
from fangorn.warden.client import WardenClient


def create_app():
    importlib.import_module("fangorn.roots.connectors.openapi.tools")

    configure_tracing(service_name=config.server_name)
    instrument_http_clients()

    logger.info(f"Starting with platform auth (Warden: {config.warden_url})")
    warden_client = WardenClient(base_url=config.warden_url)
    return app.create_platform_app(warden_client=warden_client)


def main() -> None:
    run_server(
        "fangorn.roots.connectors.openapi.server:create_app", config, factory=True
    )


if __name__ == "__main__":
    main()
