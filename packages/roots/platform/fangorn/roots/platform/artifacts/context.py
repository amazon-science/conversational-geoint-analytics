"""Per-server tool context for artifacts.

Handlers receive an :class:`ArtifactsToolContext` as their first argument
via the ``tool_scope`` context manager. It bundles the authenticated worker
context with the storage and xylem clients so handlers see one typed object
instead of reaching into ``app.state`` with ``Any``.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field, SkipValidation

from fangorn.heartwood.mcp import BaseToolContext
from fangorn.roots.core.storage import DocumentStorage
from fangorn.roots.platform.artifacts.xylem import XylemConnection
from fangorn.warden.client import WardenClient


class ArtifactsToolContext(BaseToolContext):
    """Typed context passed to every artifacts tool handler."""

    storage: Annotated[DocumentStorage, SkipValidation] = Field(repr=False)
    xylem: Annotated[XylemConnection, SkipValidation] = Field(repr=False)
    # None only when the server was built without platform auth; grant checks
    # then fail closed.
    warden: Annotated[WardenClient | None, SkipValidation] = Field(
        default=None, repr=False
    )

    def request_headers(self) -> dict[str, str]:
        """Return headers for downstream HTTP calls (workspace auth)."""
        return self.worker.request_context.to_headers()

    async def has_dataset_grant(self, dataset_id: str, action: str) -> bool:
        """Whether the caller holds ``action`` on ``dataset_id`` in this workspace.

        The same Warden decision Xylem's dataset routes make. Fails closed with
        no Warden client or no caller token.
        """
        token = self.worker.request_context.auth_token
        if self.warden is None or not token:
            return False
        result = await self.warden.check_resource_permission(
            token=token,
            action=action,
            resource_type="dataset",
            resource_id=dataset_id,
            workspace_id=self.workspace_id,
        )
        return result.authorized
