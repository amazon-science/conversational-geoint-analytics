"""Scheduled-execution request/response models.

A scheduled run needs an identity but holds no persisted credential: at
execution time the worker asks Warden's ``POST /executions/scheduled`` to mint a
token acting as the schedule's declared owner, authorized against that owner's
CURRENT workspace membership. There is no stored delegation grant to mint,
rotate, revoke, or reap — authority is derived live, so a schedule whose owner
lost access or whose workspace was archived simply stops running.
"""

from typing import Annotated

from pydantic import BaseModel, Field

DelegateType = str  # 'agent' | 'service' — validated at DB level
BoundedId = Annotated[str, Field(min_length=1, max_length=255)]
ResourceType = Annotated[str, Field(min_length=1, max_length=100)]
Scope = Annotated[str, Field(min_length=1, max_length=100)]

MAX_SCOPES = 32


class ScheduledExecutionRequest(BaseModel):
    """Request to mint a scheduled-execution token from live membership.

    No delegation grant is involved. Authority is derived at mint time from the
    schedule's declared owner (``principal_id``) still being a member of the
    (active) ``workspace_id`` — so a schedule whose owner lost access, or whose
    workspace was archived, simply stops running with no grant to revoke or reap.
    """

    workspace_id: BoundedId = Field(description="Workspace the run executes in")
    principal_id: BoundedId = Field(
        description="The schedule's declared owner; authority is derived from "
        "this user's CURRENT membership, checked live at mint",
    )
    scopes: list[Scope] = Field(
        min_length=1,
        max_length=MAX_SCOPES,
        description="Requested scopes (ceilinged by the owner's role)",
    )
    resource_type: ResourceType = Field(description="Resource type, e.g. 'script'")
    resource_id: BoundedId = Field(description="Resource id the run operates on")
    execution_id: BoundedId | None = Field(
        default=None,
        description="The caller's id for the run this token authorizes. Minted "
        "into the token so every authorization decision the run makes is audited "
        "under the one run id, against the owner. Optional so a worker from the "
        "previous release keeps minting through a rolling deploy; when absent, "
        "/authorize falls back to minting a per-call id as before.",
    )


class ScheduledExecutionResponse(BaseModel):
    """Response with a scheduled execution token (no grant, derived authority)."""

    token: str = Field(description="Signed execution token for the declared owner")
    principal_id: str = Field(description="Authoritative owner the token acts as")
    workspace_id: str = Field(description="Authoritative workspace")
    delegate_id: str = Field(description="Authoritative delegate identity")
    scopes: list[str] = Field(description="Scopes minted into the execution token")
    resource_type: str = Field(description="Resource type the run operates on")
    resource_id: str = Field(description="Resource id the run operates on")
    execution_id: str | None = Field(
        default=None,
        description="The run id carried in the token, echoed back so the caller "
        "can verify its own run is what the token audits under",
    )
