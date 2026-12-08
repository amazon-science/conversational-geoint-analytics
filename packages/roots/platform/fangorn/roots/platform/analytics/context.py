"""Per-server tool context for analytics.

Handlers receive an :class:`AnalyticsToolContext` as their first argument via
the ``tool_scope`` async context manager. It bundles the authenticated
worker context with the DuckDB-backed services, storage, and server config
so handlers see one typed object instead of reaching into ``app.state``
with ``Any``.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, SkipValidation

from fangorn.heartwood.mcp import BaseToolContext
from fangorn.roots.core import BaseStorage
from fangorn.roots.platform.analytics.config import AnalyticsWorkerConfig
from fangorn.roots.platform.analytics.services import InspectionService, QueryService


class AnalyticsToolContext(BaseToolContext):
    """Typed context passed to every analytics tool handler."""

    query_service: Annotated[QueryService, SkipValidation] = Field(repr=False)
    inspection_service: Annotated[InspectionService, SkipValidation] = Field(repr=False)
    storage: Annotated[BaseStorage, SkipValidation] = Field(repr=False)
    config: Annotated[AnalyticsWorkerConfig, SkipValidation] = Field(repr=False)
