"""PostgreSQL-backed workspace and membership store.

This module provides the storage layer for workspaces and user-workspace
memberships. It uses asyncpg for async PostgreSQL access.
"""

from datetime import UTC, datetime
from typing import Protocol

import asyncpg

from fangorn.warden.models.workspace import (
    Workspace,
    WorkspaceListResponse,
    WorkspaceMember,
    WorkspaceMembership,
    WorkspaceSummary,
)
from fangorn.warden.workspace.generator import generate_workspace_id


class WorkspaceStore(Protocol):
    """Protocol for workspace storage operations."""

    async def get_workspace_for_user(self, user_id: str) -> str | None:
        """Lookup workspace for a user.

        Args:
            user_id: The user's ID (JWT subject claim)

        Returns:
            Workspace ID if found, None otherwise
        """
        ...

    async def create_workspace(self, name: str) -> str:
        """Create a new workspace.

        Args:
            name: Human-readable workspace name

        Returns:
            Generated workspace ID
        """
        ...

    async def add_user_to_workspace(
        self, user_id: str, workspace_id: str, role: str = "member"
    ) -> None:
        """Add a user to a workspace.

        Args:
            user_id: The user's ID
            workspace_id: The workspace to add the user to
            role: The user's role in the workspace (default: member)
        """
        ...


class PostgresWorkspaceStore:
    """PostgreSQL-backed workspace and membership store.

    This store manages workspaces and user-workspace memberships using
    PostgreSQL. It provides methods to lookup, create, and manage
    workspace assignments.
    """

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Initialize the workspace store.

        Args:
            pool: asyncpg connection pool for database access
        """
        self._pool = pool

    async def get_workspace_for_user(self, user_id: str) -> str | None:
        """Lookup workspace for a user.

        Args:
            user_id: The user's ID (JWT subject claim)

        Returns:
            Workspace ID if found, None otherwise
        """
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT uwm.workspace_id
                   FROM user_workspace_memberships uwm
                   JOIN workspaces w ON w.id = uwm.workspace_id
                   WHERE uwm.user_id = $1 AND w.archived_at IS NULL""",
                user_id,
            )
            return row["workspace_id"] if row else None

    async def create_workspace(self, name: str) -> str:
        """Create a new workspace.

        Args:
            name: Human-readable workspace name

        Returns:
            Generated workspace ID
        """
        workspace_id = generate_workspace_id()
        async with self._pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO workspaces (id, name) VALUES ($1, $2)",
                workspace_id,
                name,
            )
        return workspace_id

    async def add_user_to_workspace(
        self, user_id: str, workspace_id: str, role: str = "member"
    ) -> None:
        """Add a user to a workspace.

        Args:
            user_id: The user's ID
            workspace_id: The workspace to add the user to
            role: The user's role in the workspace (default: member)
        """
        async with self._pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO user_workspace_memberships (user_id, workspace_id, role)
                   VALUES ($1, $2, $3)
                   ON CONFLICT (user_id, workspace_id) DO NOTHING""",
                user_id,
                workspace_id,
                role,
            )

    async def get_user_memberships(self, user_id: str) -> list[WorkspaceMembership]:
        """Get all active workspace memberships for a user.

        Excludes memberships in archived (soft-deleted) workspaces.

        Args:
            user_id: The user's ID

        Returns:
            List of workspace memberships with roles
        """
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """SELECT uwm.user_id, uwm.workspace_id, uwm.role, uwm.created_at
                   FROM user_workspace_memberships uwm
                   JOIN workspaces w ON w.id = uwm.workspace_id
                   WHERE uwm.user_id = $1 AND w.archived_at IS NULL""",
                user_id,
            )
            return [
                WorkspaceMembership(
                    user_id=row["user_id"],
                    workspace_id=row["workspace_id"],
                    role=row["role"],
                    joined_at=row["created_at"],
                )
                for row in rows
            ]

    async def count_owners(self, workspace_id: str) -> int:
        """Count owners for an active workspace.

        Used for last-owner protection to prevent orphaned workspaces.
        Returns 0 if the workspace is archived.

        Args:
            workspace_id: The workspace ID

        Returns:
            Number of owners in the workspace (0 if archived)
        """
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT COUNT(*) as count
                   FROM user_workspace_memberships uwm
                   JOIN workspaces w ON w.id = uwm.workspace_id
                   WHERE uwm.workspace_id = $1 AND uwm.role = 'owner'
                     AND w.archived_at IS NULL""",
                workspace_id,
            )
            return row["count"] if row else 0

    async def remove_member_atomic(
        self, workspace_id: str, user_id: str
    ) -> tuple[bool, str | None]:
        """Remove member with last-owner protection in single transaction.

        Uses SELECT FOR UPDATE to prevent TOCTOU race conditions when
        checking owner count before removal. Returns (False, None) if
        the workspace is archived or the member is not found.

        Args:
            workspace_id: The workspace ID
            user_id: The user to remove

        Returns:
            Tuple of (success, error_reason). If success is False and
            error_reason is None, the member was not found or workspace
            is archived.
        """
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                ws_row = await conn.fetchrow(
                    """SELECT id FROM workspaces
                       WHERE id = $1 AND archived_at IS NULL
                       FOR UPDATE""",
                    workspace_id,
                )
                if not ws_row:
                    return (False, None)

                row = await conn.fetchrow(
                    """SELECT role FROM user_workspace_memberships
                       WHERE workspace_id = $1 AND user_id = $2
                       FOR UPDATE""",
                    workspace_id,
                    user_id,
                )
                if not row:
                    return (False, None)

                if row["role"] == "owner":
                    owner_rows = await conn.fetch(
                        """SELECT user_id FROM user_workspace_memberships
                           WHERE workspace_id = $1 AND role = 'owner'
                           FOR UPDATE""",
                        workspace_id,
                    )
                    if len(owner_rows) <= 1:
                        return (False, "Cannot remove the last owner")

                await conn.execute(
                    """DELETE FROM user_workspace_memberships
                       WHERE workspace_id = $1 AND user_id = $2""",
                    workspace_id,
                    user_id,
                )
                return (True, None)

    async def update_member_role_atomic(
        self, workspace_id: str, user_id: str, new_role: str
    ) -> tuple[WorkspaceMember | None, str | None]:
        """Update member role with last-owner protection in single transaction.

        Uses SELECT FOR UPDATE to prevent TOCTOU race conditions when
        demoting an owner. Returns (None, None) if the workspace is
        archived or the member is not found.

        Args:
            workspace_id: The workspace ID
            user_id: The user to update
            new_role: The new role to assign

        Returns:
            Tuple of (updated_member, error_reason). If updated_member is None
            and error_reason is None, the member was not found or workspace
            is archived.
        """
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                ws_row = await conn.fetchrow(
                    """SELECT id FROM workspaces
                       WHERE id = $1 AND archived_at IS NULL
                       FOR UPDATE""",
                    workspace_id,
                )
                if not ws_row:
                    return (None, None)

                row = await conn.fetchrow(
                    """SELECT role FROM user_workspace_memberships
                       WHERE workspace_id = $1 AND user_id = $2
                       FOR UPDATE""",
                    workspace_id,
                    user_id,
                )
                if not row:
                    return (None, None)

                current_role = row["role"]

                if current_role == "owner" and new_role != "owner":
                    owner_rows = await conn.fetch(
                        """SELECT user_id FROM user_workspace_memberships
                           WHERE workspace_id = $1 AND role = 'owner'
                           FOR UPDATE""",
                        workspace_id,
                    )
                    if len(owner_rows) <= 1:
                        return (None, "Cannot demote the last owner")

                updated = await conn.fetchrow(
                    """UPDATE user_workspace_memberships
                       SET role = $3
                       WHERE workspace_id = $1 AND user_id = $2
                       RETURNING user_id, role, created_at, invited_by""",
                    workspace_id,
                    user_id,
                    new_role,
                )
                return (
                    WorkspaceMember(
                        user_id=updated["user_id"],
                        role=updated["role"],
                        joined_at=updated["created_at"],
                        invited_by=updated["invited_by"],
                    ),
                    None,
                )

    async def create_workspace_with_owner(
        self,
        name: str,
        owner_id: str,
        workspace_type: str = "team",
    ) -> str:
        """Create a new workspace with owner bootstrap.

        Creates the workspace and adds the creator as owner in a single
        transaction to ensure atomicity.

        Args:
            name: Human-readable workspace name
            owner_id: User ID of the workspace owner
            workspace_type: Type of workspace (personal or team)

        Returns:
            Generated workspace ID
        """
        workspace_id = generate_workspace_id()
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                await _insert_workspace_with_owner(
                    conn, workspace_id, name, owner_id, workspace_type
                )
        return workspace_id

    async def ensure_personal_workspace(self, owner_id: str) -> tuple[str, bool]:
        """Return the owner's personal workspace, creating it if absent.

        Idempotent and race-free: a transaction-scoped advisory lock on the owner
        serialises concurrent first calls, so a user never ends up with two.
        Personal workspaces cannot be archived, so the one found is live.

        Args:
            owner_id: User ID of the workspace owner

        Returns:
            ``(workspace_id, created)`` — ``created`` is True only when this
            call provisioned it.
        """
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtext('personal-ws:' || $1))",
                    owner_id,
                )
                existing = await conn.fetchval(
                    """SELECT id FROM workspaces
                       WHERE owner_id = $1 AND workspace_type = 'personal'
                         AND archived_at IS NULL
                       ORDER BY created_at
                       LIMIT 1""",
                    owner_id,
                )
                if existing:
                    return existing, False
                workspace_id = generate_workspace_id()
                await _insert_workspace_with_owner(
                    conn, workspace_id, "Personal", owner_id, "personal"
                )
        return workspace_id, True

    async def list_workspaces_for_user(
        self,
        user_id: str,
        limit: int = 50,
        offset: int = 0,
        workspace_type: str | None = None,
    ) -> WorkspaceListResponse:
        """List the user's workspaces with their role and member count.

        Only workspaces the user is a member of are listed; a workspace is
        visible to its members alone.

        Args:
            user_id: The user's ID
            limit: Maximum number of results (default 50, max 100)
            offset: Number of results to skip for pagination
            workspace_type: Optional filter (personal or team)

        Returns:
            WorkspaceListResponse with workspace summaries and total count
        """
        limit = min(max(1, limit), 100)
        offset = max(0, offset)

        async with self._pool.acquire() as conn:
            total = await conn.fetchval(
                """SELECT COUNT(*)
                   FROM workspaces w
                   JOIN user_workspace_memberships m ON w.id = m.workspace_id
                   WHERE m.user_id = $1
                     AND ($2::text IS NULL OR w.workspace_type = $2)
                     AND w.archived_at IS NULL""",
                user_id,
                workspace_type,
            )

            rows = await conn.fetch(
                """SELECT
                       w.id,
                       w.name,
                       w.created_at,
                       m.role,
                       (SELECT COUNT(*) FROM user_workspace_memberships
                        WHERE workspace_id = w.id) as member_count
                   FROM workspaces w
                   JOIN user_workspace_memberships m ON w.id = m.workspace_id
                   WHERE m.user_id = $1
                     AND ($2::text IS NULL OR w.workspace_type = $2)
                     AND w.archived_at IS NULL
                   ORDER BY COALESCE(m.last_accessed_at, w.created_at) DESC
                   LIMIT $3 OFFSET $4""",
                user_id,
                workspace_type,
                limit,
                offset,
            )

            workspaces = [
                WorkspaceSummary(
                    id=row["id"],
                    name=row["name"],
                    role=row["role"],
                    member_count=row["member_count"],
                    created_at=row["created_at"],
                )
                for row in rows
            ]
            return WorkspaceListResponse(workspaces=workspaces, total=total or 0)

    async def get_workspace(self, workspace_id: str) -> Workspace | None:
        """Get full workspace details.

        Args:
            workspace_id: The workspace ID

        Returns:
            Workspace if found, None otherwise
        """
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT id, name, workspace_type, owner_id,
                          created_at, archived_at, settings
                   FROM workspaces
                   WHERE id = $1""",
                workspace_id,
            )
            if not row:
                return None
            return Workspace(
                id=row["id"],
                name=row["name"],
                workspace_type=row["workspace_type"] or "team",
                owner_id=row["owner_id"],
                created_at=row["created_at"],
                archived_at=row["archived_at"],
                settings=row["settings"] or {},
            )

    async def update_workspace(
        self, workspace_id: str, updates: dict
    ) -> Workspace | None:
        """Update workspace fields.

        Args:
            workspace_id: The workspace ID
            updates: Dictionary of fields to update (name, settings)

        Returns:
            Updated workspace if found, None otherwise
        """
        if not updates:
            return await self.get_workspace(workspace_id)

        set_clauses = []
        params = [workspace_id]
        param_idx = 2

        for field in ("name", "settings"):
            if field in updates:
                set_clauses.append(f"{field} = ${param_idx}")
                params.append(updates[field])
                param_idx += 1

        if not set_clauses:
            return await self.get_workspace(workspace_id)

        query = f"""UPDATE workspaces
                    SET {", ".join(set_clauses)}
                    WHERE id = $1
                    RETURNING id, name, workspace_type, owner_id,
                              created_at, archived_at, settings"""  # nosec B608  # nosemgrep: python.lang.security.audit.formatted-sql-query  -- field names from hardcoded whitelist ("name", "settings"), values are parameterized

        async with self._pool.acquire() as conn:
            # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
            row = await conn.fetchrow(query, *params)
            if not row:
                return None
            return Workspace(
                id=row["id"],
                name=row["name"],
                workspace_type=row["workspace_type"] or "team",
                owner_id=row["owner_id"],
                created_at=row["created_at"],
                archived_at=row["archived_at"],
                settings=row["settings"] or {},
            )

    async def delete_workspace(self, workspace_id: str) -> bool:
        """Soft delete workspace via archived_at.

        No credential cascade is needed: scheduled runs derive authority from
        the owner's live membership at execution time (see Warden's
        ``/executions/scheduled``), so archiving a workspace stops its scheduled
        scripts at the next run automatically — there is no persisted grant to
        revoke.

        Args:
            workspace_id: The workspace ID

        Returns:
            True if workspace was archived, False if not found
        """
        async with self._pool.acquire() as conn:
            result = await conn.execute(
                """UPDATE workspaces
                   SET archived_at = $2
                   WHERE id = $1 AND archived_at IS NULL""",
                workspace_id,
                datetime.now(UTC),
            )
            return result == "UPDATE 1"

    async def list_members(
        self,
        workspace_id: str,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[WorkspaceMember], int]:
        """List members of an active workspace with pagination.

        Returns empty list if workspace is archived.

        Args:
            workspace_id: The workspace ID
            limit: Maximum number of results (default 50, max 100)
            offset: Number of results to skip for pagination

        Returns:
            Tuple of (workspace members, total count)
        """
        limit = min(max(1, limit), 100)
        offset = max(0, offset)

        async with self._pool.acquire() as conn:
            total = await conn.fetchval(
                """SELECT COUNT(*)
                   FROM user_workspace_memberships uwm
                   JOIN workspaces w ON w.id = uwm.workspace_id
                   WHERE uwm.workspace_id = $1
                     AND w.archived_at IS NULL""",
                workspace_id,
            )

            rows = await conn.fetch(
                """SELECT uwm.user_id, uwm.role, uwm.created_at, uwm.invited_by,
                          u.email, u.name
                   FROM user_workspace_memberships uwm
                   JOIN workspaces w ON w.id = uwm.workspace_id
                   LEFT JOIN users u ON u.id = uwm.user_id
                   WHERE uwm.workspace_id = $1
                     AND w.archived_at IS NULL
                   ORDER BY uwm.created_at ASC
                   LIMIT $2 OFFSET $3""",
                workspace_id,
                limit,
                offset,
            )
            members = [
                WorkspaceMember(
                    user_id=row["user_id"],
                    email=row["email"],
                    name=row["name"],
                    role=row["role"],
                    joined_at=row["created_at"],
                    invited_by=row["invited_by"],
                )
                for row in rows
            ]
            return (members, total or 0)

    async def add_member(
        self,
        workspace_id: str,
        user_id: str,
        role: str,
        invited_by: str,
    ) -> WorkspaceMember:
        """Add member with invited_by tracking.

        Args:
            workspace_id: The workspace ID
            user_id: The user to add
            role: The role to assign
            invited_by: User ID of who invited this member

        Returns:
            The created membership
        """
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """INSERT INTO user_workspace_memberships
                   (user_id, workspace_id, role, invited_by)
                   VALUES ($1, $2, $3, $4)
                   RETURNING user_id, role, created_at, invited_by""",
                user_id,
                workspace_id,
                role,
                invited_by,
            )
            return WorkspaceMember(
                user_id=row["user_id"],
                role=row["role"],
                joined_at=row["created_at"],
                invited_by=row["invited_by"],
            )

    async def add_member_atomic(
        self,
        workspace_id: str,
        user_id: str,
        role: str,
        invited_by: str,
    ) -> tuple[WorkspaceMember | None, str | None]:
        """Add member in single transaction with all validation.

        Checks workspace existence, type, and duplicate membership in one
        pool acquisition. Uses INSERT ON CONFLICT to eliminate TOCTOU races.
        Returns (member, None) on success or (None, error_reason) on failure.
        """
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                ws_row = await conn.fetchrow(
                    """SELECT id, workspace_type, archived_at FROM workspaces
                       WHERE id = $1""",
                    workspace_id,
                )
                if not ws_row or ws_row["archived_at"] is not None:
                    return (None, "not_found")
                if ws_row["workspace_type"] == "personal":
                    return (None, "personal")

                row = await conn.fetchrow(
                    """INSERT INTO user_workspace_memberships
                       (user_id, workspace_id, role, invited_by)
                       VALUES ($1, $2, $3, $4)
                       ON CONFLICT (user_id, workspace_id) DO NOTHING
                       RETURNING user_id, role, created_at, invited_by""",
                    user_id,
                    workspace_id,
                    role,
                    invited_by,
                )
                if row is None:
                    return (None, "conflict")

                return (
                    WorkspaceMember(
                        user_id=row["user_id"],
                        role=row["role"],
                        joined_at=row["created_at"],
                        invited_by=row["invited_by"],
                    ),
                    None,
                )

    async def remove_member(self, workspace_id: str, user_id: str) -> bool:
        """Remove member from workspace.

        Args:
            workspace_id: The workspace ID
            user_id: The user to remove

        Returns:
            True if member was removed, False if not found
        """
        async with self._pool.acquire() as conn:
            result = await conn.execute(
                """DELETE FROM user_workspace_memberships
                   WHERE workspace_id = $1 AND user_id = $2""",
                workspace_id,
                user_id,
            )
            return result == "DELETE 1"

    async def update_member_role(
        self, workspace_id: str, user_id: str, role: str
    ) -> bool:
        """Change member's role.

        Args:
            workspace_id: The workspace ID
            user_id: The user to update
            role: The new role

        Returns:
            True if role was updated, False if member not found
        """
        async with self._pool.acquire() as conn:
            result = await conn.execute(
                """UPDATE user_workspace_memberships
                   SET role = $3
                   WHERE workspace_id = $1 AND user_id = $2""",
                workspace_id,
                user_id,
                role,
            )
            return result == "UPDATE 1"

    async def touch_workspace_access(self, workspace_id: str, user_id: str) -> None:
        """Update last_accessed_at for a user's workspace membership.

        Debounced: skips the write if last_accessed_at was updated within
        the last 5 minutes to avoid unnecessary writes on repeated GETs.

        Args:
            workspace_id: The workspace ID
            user_id: The user's ID
        """
        async with self._pool.acquire() as conn:
            await conn.execute(
                """UPDATE user_workspace_memberships
                   SET last_accessed_at = NOW()
                   WHERE workspace_id = $1 AND user_id = $2
                     AND (last_accessed_at IS NULL
                          OR last_accessed_at < NOW() - INTERVAL '5 minutes')""",
                workspace_id,
                user_id,
            )

    async def get_user_role(self, workspace_id: str, user_id: str) -> str | None:
        """Get user's role in an active workspace.

        Returns None if workspace is archived or user is not a member.

        Args:
            workspace_id: The workspace ID
            user_id: The user's ID

        Returns:
            Role if member of active workspace, None otherwise
        """
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """SELECT uwm.role
                   FROM user_workspace_memberships uwm
                   JOIN workspaces w ON w.id = uwm.workspace_id
                   WHERE uwm.workspace_id = $1 AND uwm.user_id = $2
                     AND w.archived_at IS NULL""",
                workspace_id,
                user_id,
            )
            return row["role"] if row else None

    async def get_platform_role(self, user_id: str) -> str | None:
        """Get a user's stored platform role (``users.role``).

        Platform-wide and deliberately not workspace-scoped — unlike
        :meth:`get_user_role`, which answers membership. The value was written by
        ``RoleMapper`` from verified identity claims at login, so reading it back
        re-uses that decision rather than making a second one.

        Read on every ``/authorize`` for an interactive session rather than
        stamped into the token, so revoking a user's admin role takes effect on
        their next request instead of when their token happens to expire.

        Args:
            user_id: The user's ID (the token subject).

        Returns:
            The stored role, or None if the user row is absent.
        """
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT role FROM users WHERE id = $1",
                user_id,
            )
            return row["role"] if row else None


async def _insert_workspace_with_owner(
    conn: asyncpg.Connection,
    workspace_id: str,
    name: str,
    owner_id: str,
    workspace_type: str,
) -> None:
    """Insert a workspace row and its owner membership.

    The caller owns the transaction; both rows must commit together.

    Args:
        conn: Connection with an open transaction
        workspace_id: ID of the workspace to create
        name: Human-readable workspace name
        owner_id: User ID of the workspace owner
        workspace_type: Type of workspace (personal or team)
    """
    await conn.execute(
        """INSERT INTO workspaces
           (id, name, owner_id, workspace_type)
           VALUES ($1, $2, $3, $4)""",
        workspace_id,
        name,
        owner_id,
        workspace_type,
    )
    await conn.execute(
        """INSERT INTO user_workspace_memberships
           (user_id, workspace_id, role)
           VALUES ($1, $2, 'owner')""",
        owner_id,
        workspace_id,
    )
