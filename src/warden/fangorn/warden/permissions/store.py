"""PostgreSQL-backed resource permission store.

Provides CRUD and evaluation for resource-level permissions using asyncpg.
Follows the same pattern as workspace/store.py.
"""

from datetime import UTC, datetime

import asyncpg

from fangorn.warden.models.permissions import ResourcePermission
from fangorn.warden.permissions import generate_permission_id


class PostgresPermissionStore:
    """PostgreSQL-backed resource permission store.

    Manages fine-grained resource permissions with support for:
    - User, role, service, and agent subject types
    - Wildcard resource grants (resource_id='*')
    - Soft revocation via revoked_at
    - Expiration-aware queries
    - Fallback chain: specific user → wildcard user → role-level
    """

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def create_permission(
        self,
        workspace_id: str | None,
        subject_id: str,
        subject_type: str,
        action: str,
        resource_type: str,
        resource_id: str,
        granted_by: str,
        expires_at: datetime | None = None,
        conditions: dict | None = None,
    ) -> ResourcePermission:
        """Create a new resource permission.

        Args:
            workspace_id: Workspace scope (None for platform-level).
            subject_id: Who the permission is for.
            subject_type: Type of subject (user, role, service, agent).
            action: Permitted action.
            resource_type: Type of resource (e.g. 'tool', 'dataset').
            resource_id: Specific resource ID or '*' for wildcard.
            granted_by: User who created this grant.
            expires_at: Optional expiration time.
            conditions: Optional conditions dict.

        Returns:
            The created ResourcePermission.
        """
        permission_id = generate_permission_id()
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """INSERT INTO resource_permissions
                   (id, workspace_id, subject_id, subject_type, action,
                    resource_type, resource_id, granted_by, expires_at, conditions)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                   RETURNING id, workspace_id, subject_id, subject_type, action,
                             resource_type, resource_id, granted_by, expires_at,
                             created_at, revoked_at, revoked_by, conditions""",
                permission_id,
                workspace_id,
                subject_id,
                subject_type,
                action,
                resource_type,
                resource_id,
                granted_by,
                expires_at,
                conditions or {},
            )
            return _row_to_permission(row)

    async def get_permission(self, permission_id: str) -> ResourcePermission | None:
        """Get a permission by ID.

        Args:
            permission_id: The permission ID.

        Returns:
            ResourcePermission if found, None otherwise.
        """
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT id, workspace_id, subject_id, subject_type, action,
                          resource_type, resource_id, granted_by, expires_at,
                          created_at, revoked_at, revoked_by, conditions
                   FROM resource_permissions
                   WHERE id = $1""",
                permission_id,
            )
            if not row:
                return None
            return _row_to_permission(row)

    async def list_permissions(
        self,
        workspace_id: str | None = None,
        subject_id: str | None = None,
        resource_type: str | None = None,
        include_revoked: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[ResourcePermission], int]:
        """List permissions with optional filters.

        Args:
            workspace_id: Filter by workspace (None = all).
            subject_id: Filter by subject.
            resource_type: Filter by resource type.
            include_revoked: Include revoked permissions.
            limit: Max results (clamped to 100).
            offset: Pagination offset.

        Returns:
            Tuple of (permissions, total_count).
        """
        limit = min(max(1, limit), 100)
        offset = max(0, offset)

        where_clauses = []
        params: list = []
        param_idx = 1

        if workspace_id is not None:
            where_clauses.append(f"workspace_id = ${param_idx}")
            params.append(workspace_id)
            param_idx += 1

        if subject_id is not None:
            where_clauses.append(f"subject_id = ${param_idx}")
            params.append(subject_id)
            param_idx += 1

        if resource_type is not None:
            where_clauses.append(f"resource_type = ${param_idx}")
            params.append(resource_type)
            param_idx += 1

        if not include_revoked:
            where_clauses.append("revoked_at IS NULL")

        where_sql = "WHERE " + " AND ".join(where_clauses) if where_clauses else ""

        async with self._pool.acquire() as conn:
            total = await conn.fetchval(  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
                f"SELECT COUNT(*) FROM resource_permissions {where_sql}",  # nosec B608  # nosemgrep: python.lang.security.audit.formatted-sql-query  -- field names from hardcoded whitelist, values are parameterized
                *params,
            )

            rows = await conn.fetch(  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
                f"""SELECT id, workspace_id, subject_id, subject_type, action,
                           resource_type, resource_id, granted_by, expires_at,
                           created_at, revoked_at, revoked_by, conditions
                    FROM resource_permissions
                    {where_sql}
                    ORDER BY created_at DESC
                    LIMIT ${param_idx} OFFSET ${param_idx + 1}""",  # nosec B608  # nosemgrep: python.lang.security.audit.formatted-sql-query  -- field names from hardcoded whitelist, values are parameterized
                *params,
                limit,
                offset,
            )

            permissions = [_row_to_permission(row) for row in rows]
            return (permissions, total or 0)

    async def revoke_permission(self, permission_id: str, revoked_by: str) -> bool:
        """Soft-revoke a permission.

        Args:
            permission_id: The permission to revoke.
            revoked_by: User performing the revocation.

        Returns:
            True if revoked, False if not found or already revoked.
        """
        async with self._pool.acquire() as conn:
            result = await conn.execute(
                """UPDATE resource_permissions
                   SET revoked_at = $2, revoked_by = $3
                   WHERE id = $1 AND revoked_at IS NULL""",
                permission_id,
                datetime.now(UTC),
                revoked_by,
            )
            return result == "UPDATE 1"

    async def check_permission(
        self,
        subject_id: str,
        action: str,
        resource_type: str,
        resource_id: str,
        workspace_id: str | None = None,
        subject_roles: list[str] | None = None,
    ) -> str | None:
        """Check if a subject has permission on a resource.

        Evaluates permissions using a fallback chain:
        1. Exact user grant on specific resource
        2. User grant with wildcard resource (resource_id='*')
        3. User grant with wildcard action (action='*')
        4. Role-level grants (if subject_roles provided)
        5. Platform-level grants (workspace_id IS NULL)

        Workspace-scoped permissions are only honored if the workspace
        is active (not archived). Platform-level permissions (workspace_id
        IS NULL) are always considered.

        Args:
            subject_id: The subject requesting access.
            action: The action being performed.
            resource_type: The type of resource.
            resource_id: The specific resource ID.
            workspace_id: The workspace context.
            subject_roles: Roles held by the subject (for role-level grants).

        Returns:
            Permission ID if granted, None if denied.
        """
        roles = subject_roles or []

        async with self._pool.acquire() as conn:
            # Single query with priority ordering via CASE expression.
            # LEFT JOIN workspaces: workspace-scoped permissions require
            # an active workspace; platform-level (NULL) permissions pass
            # through because the JOIN produces NULL for w.archived_at.
            row = await conn.fetchrow(
                """SELECT rp.id FROM resource_permissions rp
                   LEFT JOIN workspaces w ON w.id = rp.workspace_id
                   WHERE rp.revoked_at IS NULL
                     AND (rp.expires_at IS NULL OR rp.expires_at > NOW())
                     AND (rp.workspace_id IS NULL OR w.archived_at IS NULL)
                     AND rp.resource_type = $1
                     AND (
                         (rp.subject_type = 'user' AND rp.subject_id = $2)
                         OR (rp.subject_type = 'role'
                             AND rp.subject_id = ANY($5::text[]))
                     )
                     AND (rp.action = $3 OR rp.action = '*')
                     AND (rp.resource_id = $4 OR rp.resource_id = '*')
                     AND (rp.workspace_id = $6 OR rp.workspace_id IS NULL)
                   ORDER BY
                     CASE
                       WHEN rp.subject_type = 'user'
                            AND rp.resource_id = $4
                            AND rp.action = $3 THEN 0
                       WHEN rp.subject_type = 'user'
                            AND rp.resource_id = '*' THEN 1
                       WHEN rp.subject_type = 'user'
                            AND rp.action = '*' THEN 2
                       WHEN rp.subject_type = 'role'
                            AND rp.resource_id = $4 THEN 3
                       WHEN rp.subject_type = 'role'
                            AND rp.resource_id = '*' THEN 4
                       ELSE 5
                     END,
                     CASE WHEN rp.workspace_id IS NOT NULL THEN 0 ELSE 1 END
                   LIMIT 1""",
                resource_type,
                subject_id,
                action,
                resource_id,
                roles,
                workspace_id,
            )
            return row["id"] if row else None

    async def has_any_permissions(
        self,
        resource_type: str,
        workspace_id: str | None = None,
    ) -> bool:
        """Check if any active permissions exist for a resource type.

        Used for backward compatibility: if no permissions are defined
        for a resource type, enforcement is skipped (open by default).
        Excludes permissions scoped to archived workspaces.

        Args:
            resource_type: The resource type to check.
            workspace_id: Optional workspace scope.

        Returns:
            True if any active permissions exist.
        """
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT 1 FROM resource_permissions rp
                   LEFT JOIN workspaces w ON w.id = rp.workspace_id
                   WHERE rp.resource_type = $1
                     AND (rp.workspace_id = $2 OR rp.workspace_id IS NULL)
                     AND rp.revoked_at IS NULL
                     AND (rp.expires_at IS NULL OR rp.expires_at > NOW())
                     AND (rp.workspace_id IS NULL OR w.archived_at IS NULL)
                   LIMIT 1""",
                resource_type,
                workspace_id,
            )
            return row is not None

    async def check_permissions_batch(
        self,
        checks: list[dict],
        workspace_id: str | None = None,
        subject_roles: list[str] | None = None,
    ) -> list[str | None]:
        """Check multiple permissions in a single connection.

        Each check dict must have: subject_id, action, resource_type, resource_id.
        Returns a list of permission IDs (or None) in the same order as input.
        Excludes permissions scoped to archived workspaces.

        Args:
            checks: List of permission check dicts.
            workspace_id: Workspace context.
            subject_roles: Roles for role-level grants.

        Returns:
            List of matched permission IDs (None if denied) in input order.
        """
        if not checks:
            return []

        roles = subject_roles or []
        results: list[str | None] = []

        async with self._pool.acquire() as conn:
            # Use a single connection for all checks, leveraging prepared
            # statement. LEFT JOIN preserves platform-level (NULL workspace)
            # permissions while filtering archived workspace-scoped ones.
            stmt = await conn.prepare(
                """SELECT rp.id FROM resource_permissions rp
                   LEFT JOIN workspaces w ON w.id = rp.workspace_id
                   WHERE rp.revoked_at IS NULL
                     AND (rp.expires_at IS NULL OR rp.expires_at > NOW())
                     AND (rp.workspace_id IS NULL OR w.archived_at IS NULL)
                     AND rp.resource_type = $1
                     AND (
                         (rp.subject_type = 'user' AND rp.subject_id = $2)
                         OR (rp.subject_type = 'role'
                             AND rp.subject_id = ANY($5::text[]))
                     )
                     AND (rp.action = $3 OR rp.action = '*')
                     AND (rp.resource_id = $4 OR rp.resource_id = '*')
                     AND (rp.workspace_id = $6 OR rp.workspace_id IS NULL)
                   ORDER BY
                     CASE
                       WHEN rp.subject_type = 'user'
                            AND rp.resource_id = $4
                            AND rp.action = $3 THEN 0
                       WHEN rp.subject_type = 'user'
                            AND rp.resource_id = '*' THEN 1
                       WHEN rp.subject_type = 'user'
                            AND rp.action = '*' THEN 2
                       WHEN rp.subject_type = 'role'
                            AND rp.resource_id = $4 THEN 3
                       WHEN rp.subject_type = 'role'
                            AND rp.resource_id = '*' THEN 4
                       ELSE 5
                     END,
                     CASE WHEN rp.workspace_id IS NOT NULL THEN 0 ELSE 1 END
                   LIMIT 1"""
            )

            for check in checks:
                row = await stmt.fetchrow(
                    check["resource_type"],
                    check["subject_id"],
                    check["action"],
                    check["resource_id"],
                    roles,
                    workspace_id,
                )
                results.append(row["id"] if row else None)

        return results

    async def list_tool_grants(
        self,
        subject_id: str,
        subject_roles: list[str] | None = None,
        workspace_id: str | None = None,
    ) -> list[ResourcePermission]:
        """List all active tool grants for a subject.

        Used by Xylem to filter tool search results. Excludes grants
        scoped to archived workspaces.

        Args:
            subject_id: The user or entity.
            subject_roles: Roles held by the subject.
            workspace_id: Optional workspace scope.

        Returns:
            List of active tool permissions.
        """
        roles = subject_roles or []

        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT rp.id, rp.workspace_id, rp.subject_id,
                          rp.subject_type, rp.action, rp.resource_type,
                          rp.resource_id, rp.granted_by, rp.expires_at,
                          rp.created_at, rp.revoked_at, rp.revoked_by,
                          rp.conditions
                   FROM resource_permissions rp
                   LEFT JOIN workspaces w ON w.id = rp.workspace_id
                   WHERE rp.revoked_at IS NULL
                     AND (rp.expires_at IS NULL OR rp.expires_at > NOW())
                     AND (rp.workspace_id IS NULL OR w.archived_at IS NULL)
                     AND rp.resource_type = 'tool'
                     AND (
                         (rp.subject_type = 'user' AND rp.subject_id = $1)
                         OR (rp.subject_type = 'role'
                             AND rp.subject_id = ANY($2::text[]))
                     )
                     AND (rp.workspace_id = $3 OR rp.workspace_id IS NULL)
                   ORDER BY rp.created_at DESC""",
                subject_id,
                roles,
                workspace_id,
            )
            return [_row_to_permission(row) for row in rows]


def _row_to_permission(row: asyncpg.Record) -> ResourcePermission:
    return ResourcePermission(
        id=row["id"],
        workspace_id=row["workspace_id"],
        subject_id=row["subject_id"],
        subject_type=row["subject_type"],
        action=row["action"],
        resource_type=row["resource_type"],
        resource_id=row["resource_id"],
        granted_by=row["granted_by"],
        expires_at=row["expires_at"],
        created_at=row["created_at"],
        revoked_at=row["revoked_at"],
        revoked_by=row["revoked_by"],
        conditions=row["conditions"] or {},
    )
