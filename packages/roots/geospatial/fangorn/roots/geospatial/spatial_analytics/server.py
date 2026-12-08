"""Roots Spatial Analytics MCP server entry point.

Exposes ``create_app`` / ``main``. The ``app`` instance, lifespan, and
config live in ``app.py`` — tool files import from there, not here.
"""

import importlib

from fangorn.heartwood.mcp import run_server
from fangorn.heartwood.observability import configure_tracing, instrument_http_clients
from fangorn.roots.core.data_prefix import DataPrefixSettings
from fangorn.roots.core.workspace_location import install_location_guard
from fangorn.roots.geospatial.spatial_analytics.app import app, config
from fangorn.warden.client import WardenClient


def create_app():
    """Create the Starlette app for uvicorn factory mode."""
    importlib.import_module("fangorn.roots.geospatial.spatial_analytics.tools")

    install_location_guard(
        app,
        bucket=config.s3_bucket,
        data_prefix=DataPrefixSettings().data_prefix,
    )

    configure_tracing()
    instrument_http_clients()
    warden_client = WardenClient(base_url=config.warden_url)
    return app.create_platform_app(warden_client=warden_client)


def main():
    """Run the Roots Spatial Analytics MCP server."""
    run_server(
        "fangorn.roots.geospatial.spatial_analytics.server:create_app",
        config,
        factory=True,
    )


if __name__ == "__main__":
    main()
