"""Workspace-scoped S3 location validation.

Prevents cross-tenant data access by ensuring S3 URIs resolve within
the caller's workspace prefix. Used at registration time and as
defense-in-depth at read time: every read of a catalogued location goes
through ``workspace_read_expr`` (DuckDB) or ``validate_stored_location`` (S3
and downstream tools), so a stored row cannot point a read at another
workspace's data.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fangorn.heartwood.duckdb import build_read_expr
from fangorn.heartwood.utils import (
    is_in_workspace_layouts,
    require_in_workspace_layouts,
)
from fangorn.xylem.domain.exceptions import ObjectLocationDeniedException

if TYPE_CHECKING:
    from fangorn.xylem.domain.models import WorkspaceObjectMeta


def validate_workspace_location(
    location: str,
    *,
    expected_bucket: str,
    workspace_id: str,
    data_prefix: str,
) -> None:
    """Validate that an S3 location belongs to the given workspace.

    The location must sit strictly inside one of the workspace's key layouts
    (``fangorn.heartwood.utils.workspace_layout``): ``{data_prefix}/<ws>/``,
    ``xylem/iceberg/<ws_ns>/`` or ``<ws>/`` at the bucket root. Globs are
    allowed only after the workspace segment.

    Args:
        location: The S3 URI to validate
        expected_bucket: The configured datastore bucket
        workspace_id: The caller's workspace_id
        data_prefix: Prefix Xylem writes datasets under (``XYLEM_S3_PREFIX``)

    Raises:
        ValueError: If the location violates workspace boundaries
    """
    require_in_workspace_layouts(
        location,
        workspace_id=workspace_id,
        bucket=expected_bucket,
        data_prefix=data_prefix,
    )


def check_workspace_location(
    location: str,
    *,
    expected_bucket: str,
    workspace_id: str,
    data_prefix: str,
) -> bool:
    """Non-raising version of validate_workspace_location.

    Returns:
        True if location is within workspace boundaries, False otherwise.
    """
    return is_in_workspace_layouts(
        location,
        workspace_id=workspace_id,
        bucket=expected_bucket,
        data_prefix=data_prefix,
    )


def validate_stored_location(
    meta: WorkspaceObjectMeta,
    *,
    expected_bucket: str,
    data_prefix: str,
) -> None:
    """Refuse a catalogued location that escapes its owning workspace.

    Checked against the object's *owning* workspace rather than the caller's,
    because a cross-workspace read is legitimate once the caller's grant covers
    it. Defense-in-depth against malformed or tampered metadata, not the access
    decision, which the caller has already made.

    Args:
        meta: Catalogued object metadata with a non-empty location
        expected_bucket: The configured datastore bucket
        data_prefix: Prefix Xylem writes datasets under (``XYLEM_S3_PREFIX``)

    Raises:
        ObjectLocationDeniedException: If the stored location escapes the
            owning workspace's namespace in the datastore bucket.
    """
    try:
        validate_workspace_location(
            meta.location or "",
            expected_bucket=expected_bucket,
            workspace_id=meta.workspace_id,
            data_prefix=data_prefix,
        )
    except ValueError as e:
        raise ObjectLocationDeniedException(f"Location denied: {e}") from e


def workspace_read_expr(
    meta: WorkspaceObjectMeta,
    *,
    expected_bucket: str,
    data_prefix: str,
    sql: str = "",
) -> str:
    """Build the DuckDB read expression for a catalogued object, scope-checked.

    The only way Xylem should turn a stored location into a DuckDB read:
    ``validate_stored_location`` first, then ``build_read_expr``.

    Args:
        meta: Catalogued object metadata with a non-empty location
        expected_bucket: The configured datastore bucket
        data_prefix: Prefix Xylem writes datasets under (``XYLEM_S3_PREFIX``)
        sql: Query used to narrow Hive partition globs (see ``build_read_expr``)

    Returns:
        A ``read_parquet(...)`` or ``iceberg_scan(...)`` expression.

    Raises:
        ObjectLocationDeniedException: If the stored location escapes the
            owning workspace's namespace in the datastore bucket.
    """
    validate_stored_location(
        meta, expected_bucket=expected_bucket, data_prefix=data_prefix
    )
    return build_read_expr(meta, sql)
