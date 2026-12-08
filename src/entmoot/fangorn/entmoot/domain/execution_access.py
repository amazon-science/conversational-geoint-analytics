"""Who in a workspace may read an execution."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fangorn.heartwood import RequestContext


def can_read_execution(
    context: RequestContext,
    *,
    workspace_id: str | None,
    user_id: str | None,
    script_id: str | None,
) -> bool:
    """Whether the caller may read an execution, its status or its events.

    Only within its workspace. A turn carries its chat's messages and answer, so
    only the person who started it reads it. A script run is part of the
    script's run history, and every role reads every script in its workspace
    (the seeded ``script`` read grants are role-wide and grants only add), so
    every member reads every script run.
    """
    return workspace_id == context.workspace_id and (
        user_id == context.principal_id or bool(script_id)
    )
