"""Per-server tool context for text analysis.

Handlers receive a :class:`TextAnalysisToolContext` as their first argument
via the ``tool_scope`` async context manager. It bundles the authenticated
worker context with the Textract client, storage service, and server config
so handlers see one typed object instead of reaching into ``app.state``
with ``Any``.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, SkipValidation

from fangorn.heartwood.mcp import BaseToolContext
from fangorn.roots.core import BaseStorage
from fangorn.roots.text.documents.clients import TextractClient
from fangorn.roots.text.documents.config import TextAnalysisWorkerConfig


class TextAnalysisToolContext(BaseToolContext):
    """Typed context passed to every text-analysis tool handler."""

    textract: Annotated[TextractClient, SkipValidation] = Field(repr=False)
    storage: Annotated[BaseStorage, SkipValidation] = Field(repr=False)
    config: Annotated[TextAnalysisWorkerConfig, SkipValidation] = Field(repr=False)
