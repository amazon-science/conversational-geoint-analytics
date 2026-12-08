"""Per-server tool context for capabilities.

Handlers receive a :class:`CapabilitiesToolContext` as their first
argument by calling ``async with tool_scope(ctx) as tc`` inside ``@app.tool`` handlers. It bundles the
authenticated worker context with the capability-catalogue store,
KServe predict/verify clients, and the Xylem refresh hook so handlers
see one typed object instead of reaching into ``app.state`` with
``Any``.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, SkipValidation

from fangorn.heartwood.mcp import BaseToolContext
from fangorn.roots.mlops.capabilities.clients import (
    KServeEndpointVerifier,
    KServePredictClient,
    XylemRefreshClient,
)
from fangorn.roots.mlops.capabilities.store import CapabilitiesStore


class CapabilitiesToolContext(BaseToolContext):
    """Typed context passed to every capabilities tool handler."""

    store: Annotated[CapabilitiesStore, SkipValidation] = Field(repr=False)
    predict: Annotated[KServePredictClient, SkipValidation] = Field(repr=False)
    verifier: Annotated[KServeEndpointVerifier, SkipValidation] = Field(repr=False)
    xylem_refresh: Annotated[XylemRefreshClient, SkipValidation] = Field(repr=False)
