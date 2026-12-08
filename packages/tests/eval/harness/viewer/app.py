"""FastAPI app for the eval leaderboard viewer."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from packages.tests.eval.harness.viewer.api import router

STATIC_DIR = Path(__file__).parent / "static"


def create_app() -> FastAPI:
    """Create the viewer FastAPI application."""
    app = FastAPI(title="Fangorn Eval Viewer", version="0.1.0")

    app.include_router(router, prefix="/api")
    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")

    return app
