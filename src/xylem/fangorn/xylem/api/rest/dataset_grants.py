"""Dataset access guards for REST and MCP endpoints.

Provides fail-closed dataset access control using Warden resource permissions
(no grant = no access), plus the REST translation of the workspace location
rule shared by the dataset and object routes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import HTTPException, status

from fangorn.xylem.domain.exceptions import ObjectLocationDeniedException
from fangorn.xylem.domain.services.location_validation import (
    validate_workspace_location,
    workspace_read_expr,
)

if TYPE_CHECKING:
    from fangorn.heartwood import RequestContext
    from fangorn.warden.client import WardenClient
    from fangorn.xylem.domain.models import WorkspaceObjectMeta


async def check_dataset_grant(
    warden: WardenClient,
    context: RequestContext,
    dataset_id: str,
    action: str,
) -> bool:
    """Check if the caller has a grant for a dataset action.

    The grant is checked in the caller's own workspace.

    Args:
        warden: WardenClient instance (required).
        context: Authenticated request context.
        dataset_id: The dataset being accessed.
        action: The action (read, write, write_output).

    Returns:
        True if access is granted, False otherwise.
    """
    return await check_resource_grant(
        warden,
        context,
        resource_type="dataset",
        resource_id=dataset_id,
        action=action,
    )


async def check_resource_grant(
    warden: WardenClient,
    context: RequestContext,
    *,
    resource_type: str,
    resource_id: str,
    action: str,
) -> bool:
    """Check a Warden permission for one typed resource in the caller's workspace."""
    if not context.auth_token:
        return False

    result = await warden.check_resource_permission(
        token=context.auth_token,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        workspace_id=context.workspace_id,
    )
    return result.authorized


async def require_dataset_grant(
    warden: WardenClient,
    context: RequestContext,
    dataset_id: str,
    action: str,
) -> None:
    """Check a dataset grant and refuse the request if it is not held.

    Args:
        warden: WardenClient instance (required).
        context: Authenticated request context.
        dataset_id: The dataset being accessed.
        action: The action (read, write).

    Raises:
        HTTPException: 403 if the grant is not held.
    """
    if not await check_dataset_grant(warden, context, dataset_id, action):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"No {action} grant for dataset {dataset_id}",
        )


def require_workspace_location(
    location: str, *, expected_bucket: str, data_prefix: str, workspace_id: str
) -> None:
    """Refuse a location to register outside the workspace's prefix.

    Args:
        location: S3 URI the caller wants to register
        expected_bucket: The configured datastore bucket
        data_prefix: Prefix Xylem writes datasets under (``XYLEM_S3_PREFIX``)
        workspace_id: Workspace the location must belong to

    Raises:
        HTTPException: 403 if the location escapes the workspace namespace.
    """
    try:
        validate_workspace_location(
            location,
            expected_bucket=expected_bucket,
            workspace_id=workspace_id,
            data_prefix=data_prefix,
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Location denied: {e}",
        ) from e


def require_workspace_read_expr(
    meta: WorkspaceObjectMeta, *, expected_bucket: str, data_prefix: str
) -> str:
    """Build a scope-checked DuckDB read expression for a stored location.

    Args:
        meta: Catalogued object metadata with a non-empty location
        expected_bucket: The configured datastore bucket
        data_prefix: Prefix Xylem writes datasets under (``XYLEM_S3_PREFIX``)

    Returns:
        The read expression from ``workspace_read_expr``.

    Raises:
        HTTPException: 403 if the stored location escapes its workspace.
    """
    try:
        return workspace_read_expr(
            meta, expected_bucket=expected_bucket, data_prefix=data_prefix
        )
    except ObjectLocationDeniedException as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e)) from e
