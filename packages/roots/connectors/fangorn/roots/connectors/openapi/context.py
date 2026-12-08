"""Per-request tool context for the OpenAPI connector."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, SkipValidation

from fangorn.heartwood.mcp import BaseToolContext
from fangorn.roots.connectors.openapi.clients.openapi_client import OpenAPIClient


class OpenAPIToolContext(BaseToolContext):
    """Typed context passed to any static ``@app.tool`` handler.

    The dynamically-built operation handlers (see :mod:`_dynamic`)
    reach the client through the closure, not this context. This
    context exists for the small set of introspection tools (e.g.
    ``ListOperations``) that use ``async with tool_scope(ctx) as tc``.
    """

    client: Annotated[OpenAPIClient, SkipValidation] = Field(repr=False)
