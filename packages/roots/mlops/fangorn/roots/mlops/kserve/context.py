"""Per-server tool context for kserve."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, SkipValidation

from fangorn.heartwood.mcp import BaseToolContext
from fangorn.roots.mlops.kserve.clients.kserve import KServeInferenceClient


class KserveToolContext(BaseToolContext):
    """Typed context passed to every kserve tool handler."""

    kserve: Annotated[KServeInferenceClient, SkipValidation] = Field(repr=False)
