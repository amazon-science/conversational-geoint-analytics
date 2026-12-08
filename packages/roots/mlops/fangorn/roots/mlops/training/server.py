"""Roots MLOps MCP server entry point.

Exposes ``create_app`` (for uvicorn factory mode) and ``main`` (for
the console entry point). The ``app`` instance, lifespan, config, and
``tool_scope`` live in ``app.py`` — tool files import from there, not
here.
"""

import importlib

from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import run_server
from fangorn.heartwood.observability import configure_tracing, instrument_http_clients
from fangorn.roots.core.data_prefix import DataPrefixSettings
from fangorn.roots.core.workspace_location import install_location_guard
from fangorn.roots.mlops.training.app import app, config
from fangorn.warden.client import WardenClient


def create_app():
    """Create the Starlette ASGI app for uvicorn factory mode.

    Tool modules are imported here (not at module level) so that
    importing ``fangorn.roots.mlops.training.server`` for type checking or docs doesn't
    trigger tool registration as a side effect.
    """
    importlib.import_module("fangorn.roots.mlops.training.tools")
    # ScoreDataset reads the WorkspaceObject it is handed with a pod role that
    # reaches the whole data bucket; the guard holds it to the caller's
    # workspace.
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
        "fangorn.roots.mlops.training.server:create_app",
        config,
        factory=True,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
