"""Roots ESRI MCP server entry point.

Exposes ``create_app`` / ``main``. The ``app`` instance, lifespan,
config, and dynamic tool registration live in ``app.py``. Tools are
registered dynamically during lifespan (ArcGIS service discovery) —
there is no static ``tools/`` package.
"""

from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import run_server
from fangorn.heartwood.observability import configure_tracing, instrument_http_clients
from fangorn.roots.geospatial.esri.app import app, config
from fangorn.warden.client import WardenClient


def create_app():
    configure_tracing()
    instrument_http_clients()
    logger.info(f"Starting with platform auth (Warden: {config.warden_url})")
    warden_client = WardenClient(base_url=config.warden_url)
    return app.create_platform_app(warden_client=warden_client)


def main():
    run_server("fangorn.roots.geospatial.esri.server:create_app", config, factory=True)


if __name__ == "__main__":
    main()
