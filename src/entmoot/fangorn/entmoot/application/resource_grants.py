"""Warden grant checks for typed workspace resources.

Fail-closed: no grant, no access. A missing token is a denial, not a bypass.

Scripts and the monitors their runs declare are authorized here rather than in
xylem because the rows live here. The role-level grants this checks against are
seeded per *resource type* (``resource_type='script'``), not per service, so the
check moves without touching Warden's seed data — the same
``('member', 'role', 'write', 'script', '*')`` row that authorized the xylem
route authorizes this one.
"""

from __future__ import annotations

from fangorn.heartwood import RequestContext
from fangorn.warden.client import WardenClient


async def check_resource_grant(
    warden: WardenClient,
    context: RequestContext,
    *,
    resource_type: str,
    resource_id: str,
    action: str,
    workspace_id: str | None = None,
) -> bool:
    """Check a Warden permission for one typed workspace resource.

    Args:
        warden: WardenClient instance (required).
        context: Authenticated request context.
        resource_type: The Warden resource type, e.g. ``"script"``.
        resource_id: The resource being accessed.
        action: The action (read, write, execute).
        workspace_id: Override ``context.workspace_id`` for cross-workspace reads
            (the scheduler reads a script under the workspace that owns it).

    Returns:
        True if access is granted, False otherwise.
    """
    if not context.auth_token:
        return False

    result = await warden.check_resource_permission(
        token=context.auth_token,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        workspace_id=workspace_id or context.workspace_id,
    )
    return result.authorized


async def check_script_grant(
    warden: WardenClient,
    context: RequestContext,
    script_id: str,
    action: str,
    *,
    workspace_id: str | None = None,
) -> bool:
    """Authorize one script without conflating it with a dataset.

    Also the authorization for a monitor: an alert is an aspect of a script, so
    "can read the script" is exactly "can see its monitors", and no separate
    resource type is minted for them.
    """
    return await check_resource_grant(
        warden,
        context,
        resource_type="script",
        resource_id=script_id,
        action=action,
        workspace_id=workspace_id,
    )


__all__ = ["check_resource_grant", "check_script_grant"]
