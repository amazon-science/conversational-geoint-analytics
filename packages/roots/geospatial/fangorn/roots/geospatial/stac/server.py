"""Roots STAC MCP server entry point.

Exposes ``create_app`` (for uvicorn factory mode) and ``main`` (for
the console entry point).
"""

import importlib

from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import run_server
from fangorn.heartwood.observability import configure_tracing, instrument_http_clients
from fangorn.roots.geospatial.stac.app import app, config
from fangorn.warden.client import WardenClient


def create_app():
    """Create the Starlette ASGI app for uvicorn factory mode."""
    importlib.import_module("fangorn.roots.geospatial.stac.tools")

    configure_tracing()
    instrument_http_clients()
    logger.info(f"Starting with platform auth (Warden: {config.warden_url})")
    warden_client = WardenClient(base_url=config.warden_url)
    return app.create_platform_app(warden_client=warden_client)


def main():
    run_server(
        "fangorn.roots.geospatial.stac.server:create_app",
        config,
        factory=True,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
