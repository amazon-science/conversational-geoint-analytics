"""Delegated request context for deferred execution.

A DelegatedRequestContext is a token-free identity blueprint stored
alongside a scheduled unit of work (e.g., a Script's schedule_context).
When a service like the entmoot scheduler needs to execute on behalf of the
original user, the worker presents the declared owner + workspace to Warden's
POST /executions/scheduled endpoint, which mints a fresh execution token from
that owner's CURRENT workspace membership at runtime.

Unlike RequestContext, this model carries no live JWT — tokens expire. It also
carries no persisted credential: authority is derived live from the owner's
membership at mint time. A run is identified by its ``execution_id``, which the worker sends
with the mint request so Warden audits the run's decisions under it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Self

from pydantic import BaseModel, Field

from fangorn.heartwood.utils.context import PrincipalType

if TYPE_CHECKING:
    from fangorn.heartwood.utils.context import RequestContext

SCHEDULER_DELEGATE_ID = "entmoot-scheduler"
"""The logical identity a scheduled run executes as.

A cross-service contract, so it is defined once here rather than per service.
Entmoot writes it into ``schedule_context``, Warden signs it into every
scheduled token, and the worker refuses a minted identity whose ``delegate_id``
differs from the stored one. Three hand-synced copies meant that renaming any
single copy would fail every scheduled run's identity check, and auto-suspend
would then disable all of them.
"""

SCHEDULED_EXECUTION_SCOPES = frozenset({"read", "execute"})
"""The scopes a scheduled run requests, asserted on both sides of the mint."""

SCHEDULED_EXECUTION_SERVICE_SCOPE = "worker:execute"
"""The service capability a caller must hold to mint a scheduled execution.

The other half of the same cross-service contract: the worker requests this
scope for its own service token, and Warden's mint gate requires it. Renaming
one copy alone makes every mint a trust-gate 403, after which auto-suspend
retires every schedule — so it lives here with the rest, not once per service.
"""


WRITE_OUTPUT_ACTION = "write_output"
"""The action running code asks Warden for to write its own output into an object.

A tool result replacing an existing object, an ingest continuation and a revised
artifact all write what running code produced. Warden checks this action as the
object's ``write`` grant and the ``execute`` scope (``fangorn.warden.auth.permissions``),
so a scheduled run, which never holds ``write``, still revises what it produced.
A cross-service contract: Xylem and Roots send it, Warden decides it.
"""


class DelegatedRequestContext(BaseModel):
    """Deferred identity for scheduled/delegated execution."""

    principal_id: str = Field(
        description="The delegator — user who authorized the delegation",
    )
    principal_type: PrincipalType = Field(
        default="user",
        description="Principal type of the delegator",
    )
    workspace_id: str = Field(
        description="Workspace scope for the delegated execution",
    )
    scopes: list[str] = Field(
        default_factory=list,
        description="Scopes to request when minting an execution token",
    )
    delegate_id: str = Field(
        description="Service identity acting on behalf of the principal",
    )
    resource_type: str = Field(
        description="Type of durable work this delegation authorizes",
    )
    resource_id: str = Field(
        description="Exact durable work item this delegation authorizes",
    )

    @classmethod
    def from_request_context(
        cls,
        ctx: "RequestContext",
        delegate_id: str,
        resource_type: str,
        resource_id: str,
    ) -> Self:
        """Create from a live RequestContext."""
        return cls(
            principal_id=ctx.principal_id,
            principal_type=ctx.principal_type,
            workspace_id=ctx.workspace_id,
            scopes=ctx.scopes,
            delegate_id=delegate_id,
            resource_type=resource_type,
            resource_id=resource_id,
        )
