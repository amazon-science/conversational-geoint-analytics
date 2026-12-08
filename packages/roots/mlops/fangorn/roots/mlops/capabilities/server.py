"""Roots Capabilities MCP server entry point.

Exposes ``create_app`` / ``main``. The ``app`` instance, lifespan,
config, and ``tool_scope`` live in ``app.py`` — tool files import from
there, not here. Dynamic capability construction lives in
``_dynamic.py``.
"""

import importlib

from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import run_server
from fangorn.heartwood.observability import configure_tracing, instrument_http_clients
from fangorn.roots.mlops.capabilities.app import app, config
from fangorn.warden.client import WardenClient


def create_app():
    importlib.import_module("fangorn.roots.mlops.capabilities.tools")

    configure_tracing()
    instrument_http_clients()
    logger.info(f"Starting with platform auth (Warden: {config.warden_url})")
    warden_client = WardenClient(base_url=config.warden_url)
    return app.create_platform_app(warden_client=warden_client)


def main() -> None:
    run_server(
        "fangorn.roots.mlops.capabilities.server:create_app", config, factory=True
    )


if __name__ == "__main__":
    main()
