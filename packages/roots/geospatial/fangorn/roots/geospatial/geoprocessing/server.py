"""Roots Geospatial MCP server entry point.

Exposes ``create_app`` / ``main``. The ``app`` instance, lifespan,
config, and ``tool_scope`` live in ``app.py`` — tool files import from
there, not here.
"""

import importlib

from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import run_server
from fangorn.heartwood.observability import configure_tracing, instrument_http_clients
from fangorn.roots.core.data_prefix import DataPrefixSettings
from fangorn.roots.core.workspace_location import install_location_guard
from fangorn.roots.geospatial.geoprocessing.app import app, config
from fangorn.warden.client import WardenClient


def create_app():
    importlib.import_module("fangorn.roots.geospatial.geoprocessing.tools")

    install_location_guard(
        app,
        bucket=config.s3_bucket,
        data_prefix=DataPrefixSettings().data_prefix,
    )

    configure_tracing()
    instrument_http_clients()
    logger.info(f"Starting with platform auth (Warden: {config.warden_url})")
    warden_client = WardenClient(base_url=config.warden_url)
    return app.create_platform_app(warden_client=warden_client)


def main():
    run_server(
        "fangorn.roots.geospatial.geoprocessing.server:create_app", config, factory=True
    )


if __name__ == "__main__":
    main()
