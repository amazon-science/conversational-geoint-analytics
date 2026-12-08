"""Refuse caller-supplied dataset locations outside the caller's workspace.

Roots reads whatever ``WorkspaceObject.location`` it is handed, with a pod role
that reaches the whole data bucket. The Xylem gateway hands it locations it
resolved from the catalogue, but a roots server is also reachable directly, so
each server re-checks: every ``WorkspaceObject`` in a tool call's arguments must
sit inside the caller's own workspace layouts
(:mod:`fangorn.heartwood.utils.workspace_layout`) before the handler runs.

The check is one ``CallToolRequest`` middleware rather than a line in every
handler, so a new tool taking a ``WorkspaceObject`` is covered without anyone
remembering to add it. It validates the arguments with the tool's own argument
model — exactly what the handler would receive — and walks the result for
``WorkspaceObject`` instances wherever they sit (a parameter, a list, a nested
model).

The capabilities server is not guarded here: its dynamic tools take dataset
handles as plain dicts, which ``fangorn.roots.mlops.capabilities._dynamic.validate_dataset_refs``
checks itself against the narrower ``{data_prefix}/<ws>/`` layout only (the
predictor it hands them to reads nothing else). Both build on the same layout
definition and canonical-key rules, so a location this guard refuses as
non-canonical is refused there too.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, Any

import mcp.types as types
from mcp.shared.exceptions import McpError
from pydantic import BaseModel, ValidationError

from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger
from fangorn.heartwood.mcp import get_request_context, raise_tool_error
from fangorn.heartwood.models import WorkspaceObject
from fangorn.heartwood.utils import DEFAULT_DATA_PREFIX, require_in_workspace_layouts

if TYPE_CHECKING:
    from fangorn.heartwood.mcp import FangornMCP

__all__ = [
    "install_location_guard",
    "require_workspace_location",
    "workspace_objects",
]


def require_workspace_location(
    location: str,
    *,
    workspace_id: str | None,
    bucket: str | None,
    data_prefix: str = DEFAULT_DATA_PREFIX,
    argument: str,
) -> None:
    """Refuse a dataset location outside the caller's workspace layouts.

    The message names the argument and the rule broken, never the location, so
    it cannot echo another workspace's path back to the caller.

    Args:
        location: The ``s3://`` URI the tool would read.
        workspace_id: The caller's workspace; ``None`` refuses.
        bucket: The data bucket; unset refuses, since the boundary is unknown.
        data_prefix: Prefix datasets are written under.
        argument: The tool argument the location came from.

    Raises:
        McpError: ``WORKSPACE_REQUIRED`` when there is no workspace, else
            ``VALIDATION_ERROR``.
    """
    if not workspace_id:
        raise_tool_error(
            f"Argument {argument!r} is a dataset, but the request carries no "
            "workspace to read it in. Call through a workspace session.",
            ErrorCode.WORKSPACE_REQUIRED,
        )
    try:
        require_in_workspace_layouts(
            location,
            workspace_id=workspace_id,
            bucket=bucket or "",
            data_prefix=data_prefix,
        )
    except ValueError as e:
        logger.warning(
            "Rejected out-of-workspace dataset location",
            argument=argument,
            location=location,
            workspace_id=workspace_id,
            reason=str(e),
        )
        raise_tool_error(
            f"Argument {argument!r} is not a dataset in this workspace ({e}). "
            "Pass a dataset from this workspace by its id.",
            ErrorCode.VALIDATION_ERROR,
        )


def workspace_objects(value: Any) -> Iterator[WorkspaceObject]:
    """Yield every ``WorkspaceObject`` inside a validated argument value."""
    if isinstance(value, WorkspaceObject):
        yield value
    elif isinstance(value, BaseModel):
        for name in type(value).model_fields:
            yield from workspace_objects(getattr(value, name))
    elif isinstance(value, dict):
        for item in value.values():
            yield from workspace_objects(item)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            yield from workspace_objects(item)


def install_location_guard(
    app: FangornMCP,
    *,
    bucket: str | None,
    data_prefix: str = DEFAULT_DATA_PREFIX,
) -> None:
    """Check every ``WorkspaceObject`` argument before a tool on ``app`` runs.

    The workspace comes from the HTTP auth context, which is set before any MCP
    middleware runs, so the guard does not depend on its position relative to
    the Warden middleware. Arguments that fail the tool's own validation pass
    through untouched: the handler rejects them with the same error. A tool
    whose arguments cannot be parsed at all (no argument model) is refused,
    since the guard cannot tell what it would read.

    Args:
        app: The server whose tool calls to guard.
        bucket: The data bucket.
        data_prefix: Prefix datasets are written under.
    """

    async def location_guard(
        request: types.CallToolRequest, call_next: Callable
    ) -> types.ServerResult:
        context = get_request_context()
        workspace_id = context.workspace_id if context else None
        try:
            for argument, obj in _workspace_object_args(app, request):
                require_workspace_location(
                    obj.location,
                    workspace_id=workspace_id,
                    bucket=bucket,
                    data_prefix=data_prefix,
                    argument=argument,
                )
        except McpError as e:
            return types.ServerResult(
                types.CallToolResult(
                    content=[types.TextContent(type="text", text=e.error.message)],
                    isError=True,
                )
            )
        return await call_next(request)

    app.add_middleware(location_guard, types.CallToolRequest)


def _workspace_object_args(
    app: FangornMCP, request: types.CallToolRequest
) -> list[tuple[str, WorkspaceObject]]:
    """``(argument, object)`` for every ``WorkspaceObject`` the call carries.

    Raises:
        McpError: ``INVOCATION_ERROR`` when the tool exists but its arguments
            cannot be parsed, so the guard cannot tell what it would read.
    """
    try:
        parsed = app.parse_tool_arguments(request.params.name, request.params.arguments)
    except ValidationError:
        return []
    except RuntimeError as e:
        logger.error(
            "Refusing tool call: arguments cannot be checked",
            tool=request.params.name,
            reason=str(e),
        )
        raise_tool_error(
            f"Tool {request.params.name!r} cannot be called: its dataset "
            "arguments cannot be checked against this workspace.",
            ErrorCode.INVOCATION_ERROR,
        )
    if parsed is None:
        return []
    return [
        (name, obj)
        for name, value in parsed.items()
        for obj in workspace_objects(value)
    ]
