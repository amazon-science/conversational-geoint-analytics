"""Per-server tool context for the STAC connector."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, SkipValidation

from fangorn.heartwood.mcp import BaseToolContext
from fangorn.roots.core.storage import BaseStorage
from fangorn.roots.geospatial.stac.clients.stac import StacClient
from fangorn.roots.geospatial.stac.config import StacConfig


class StacToolContext(BaseToolContext):
    """Typed context passed to every STAC tool handler."""

    stac: Annotated[StacClient, SkipValidation] = Field(repr=False)
    storage: Annotated[BaseStorage, SkipValidation] = Field(repr=False)
    config: Annotated[StacConfig, SkipValidation] = Field(repr=False)
