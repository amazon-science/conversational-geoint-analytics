"""Per-server tool context for location.

Handlers receive a :class:`LocationToolContext` as their first argument via
the ``tool_scope`` async context manager. It bundles the authenticated
worker context with the Location client, storage service, and server config
so handlers see one typed object instead of reaching into ``app.state``
with ``Any``.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, SkipValidation

from fangorn.heartwood.mcp import BaseToolContext
from fangorn.roots.core import BaseStorage
from fangorn.roots.geospatial.location.clients import LocationClient
from fangorn.roots.geospatial.location.config import LocationWorkerConfig


class LocationToolContext(BaseToolContext):
    """Typed context passed to every location tool handler."""

    location: Annotated[LocationClient | None, SkipValidation] = Field(repr=False)
    storage: Annotated[BaseStorage, SkipValidation] = Field(repr=False)
    config: Annotated[LocationWorkerConfig, SkipValidation] = Field(repr=False)
