"""PostgreSQL storage for agent definitions and execution history.

Implements IAgentStore protocol for persistence operations.

Requirements:
    - 1.1: Store agent with unique identifier, name, description, capability set
    - 1.3: Version definitions and maintain history on update
    - 1.4: Soft deletion retaining definition for audit trail
    - 5.1: Log all tool invocations with timestamps, parameters, results
    - 5.2: Support filtering by agent, user, workspace, time range, status
"""

from datetime import UTC, datetime
from typing import Any

import asyncpg

from fangorn.entmoot.domain.models.agent import (
    AgentDefinition,
    ExecutionMode,
    ExecutionRecord,
    ToolGroup,
)
from fangorn.entmoot.domain.models.llm import ModelRef
from fangorn.heartwood.logging import logger

ALLOWED_AGENT_COLUMNS = {
    "name",
    "description",
    "system_prompt",
    "tool_groups",
    "execution_mode",
    "model_id",
    "max_iterations",
    "metadata",
}

ALLOWED_EXECUTION_COLUMNS = {
    "completed_at",
    "status",
    "error",
    "input_messages",
    "output_message",
    "tool_calls",
    "token_usage",
    "duration_ms",
    "tool_call_count",
    "iteration_count",
    "resolved_model_ref",
    "attempted_model_refs",
}

#: ``execution_records(workspace_id, script_id) -> scripts`` (20261026001401).
EXECUTION_SCRIPT_FK = "fk_execution_records_script"


class PostgresAgentStore:
    """PostgreSQL-backed storage for agents and executions.

    Implements IAgentStore protocol for agent persistence.
    Stores agent definitions and execution history for audit trail
    and replay capabilities.

    Requirements:
        - 1.1: Store agent with unique identifier, name, description, capability set
        - 1.3: Version definitions and maintain history on update
        - 1.4: Soft deletion retaining definition for audit trail
        - 5.1: Log all tool invocations with timestamps, parameters, results
    """

    def __init__(self, pool: asyncpg.Pool) -> None:
        """Initialize the store.

        Args:
            pool: The process's shared entmoot pool (``search_path=entmoot``).
                The entrypoint that built it owns its lifecycle.
        """
        self._pool = pool

    def _ensure_pool(self) -> asyncpg.Pool:
        """Return the shared pool."""
        return self._pool

    async def get(
        self, agent_id: str, workspace_id: str | None = None
    ) -> AgentDefinition | None:
        """Get an agent definition by ID (excludes soft-deleted).

        For workspace-scoped queries, returns the agent if it belongs to the
        specified workspace OR if it's a system agent (workspace_id IS NULL).
        System agents are shared across all workspaces.

        Args:
            agent_id: Unique agent identifier
            workspace_id: Optional workspace ID for scoped queries

        Returns:
            AgentDefinition if found and not deleted, None otherwise
        """
        pool = self._ensure_pool()
        async with pool.acquire() as conn:
            if workspace_id:
                # Return agent if it belongs to workspace OR is a system agent
                row = await conn.fetchrow(
                    """SELECT * FROM agent_definitions
                       WHERE id = $1 AND deleted_at IS NULL
                       AND (workspace_id = $2 OR workspace_id IS NULL)""",
                    agent_id,
                    workspace_id,
                )
            else:
                row = await conn.fetchrow(
                    "SELECT * FROM agent_definitions WHERE id = $1 AND deleted_at IS NULL",
                    agent_id,
                )
            if not row:
                return None
            return self._row_to_agent(row)

    async def get_including_deleted(self, agent_id: str) -> AgentDefinition | None:
        """Get an agent definition by ID (includes soft-deleted).

        Used for audit purposes to retrieve deleted agents.

        Args:
            agent_id: Unique agent identifier

        Returns:
            AgentDefinition if found (including deleted), None otherwise
        """
        pool = self._ensure_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM agent_definitions WHERE id = $1",
                agent_id,
            )
            if not row:
                return None
            return self._row_to_agent(row)

    async def save(self, agent: AgentDefinition) -> AgentDefinition:
        """Save a new agent definition.

        Args:
            agent: Agent definition to save

        Returns:
            Saved agent definition

        Raises:
            ValueError: If agent with same ID already exists in the workspace
        """
        pool = self._ensure_pool()
        async with pool.acquire() as conn:
            if agent.workspace_id:
                existing = await conn.fetchrow(
                    """SELECT id FROM agent_definitions
                       WHERE id = $1 AND workspace_id = $2
                       AND deleted_at IS NULL""",
                    agent.id,
                    agent.workspace_id,
                )
            else:
                existing = await conn.fetchrow(
                    """SELECT id FROM agent_definitions
                       WHERE id = $1 AND deleted_at IS NULL""",
                    agent.id,
                )
            if existing:
                raise ValueError(f"Agent with ID '{agent.id}' already exists")

            await conn.execute(
                """
                INSERT INTO agent_definitions
                (id, name, description, system_prompt, tool_groups,
                 execution_mode, model_id, max_iterations, version, created_at,
                 updated_at, created_by, deleted_at, metadata, workspace_id)
                VALUES ($1, $2, $3, $4, $5::jsonb, $6, $7, $8, $9, $10, $11, $12, $13, $14::jsonb, $15)
                """,
                agent.id,
                agent.name,
                agent.description,
                agent.system_prompt,
                [tg.model_dump(mode="json") for tg in agent.tool_groups],
                agent.execution_mode.value,
                agent.model_id,
                agent.max_iterations,
                agent.version,
                agent.created_at,
                agent.updated_at,
                agent.created_by,
                agent.deleted_at,
                agent.metadata,
                agent.workspace_id,
            )
        return agent

    async def update(
        self, agent_id: str, updates: dict[str, Any], workspace_id: str | None = None
    ) -> AgentDefinition | None:
        """Update an agent definition.

        Increments version number automatically on each update.
        Updates the updated_at timestamp.

        Args:
            agent_id: Agent to update
            updates: Dictionary of fields to update
            workspace_id: Optional workspace ID for scoped updates

        Returns:
            Updated AgentDefinition if found, None if not found or deleted
        """
        for key in updates:
            if key not in ALLOWED_AGENT_COLUMNS:
                raise ValueError(f"Invalid column for agent update: {key}")

        pool = self._ensure_pool()

        set_clauses = []
        values = []
        idx = 1

        for key, value in updates.items():
            if value is not None:
                if key == "tool_groups":
                    # tool_groups may be ToolGroup objects or dicts (from model_dump)
                    serialized = []
                    for tg in value:
                        if hasattr(tg, "model_dump"):
                            serialized.append(tg.model_dump(mode="json"))
                        else:
                            serialized.append(tg)
                    value = serialized
                    set_clauses.append(f"{key} = ${idx}::jsonb")
                elif key == "execution_mode":
                    value = value.value if hasattr(value, "value") else value
                    set_clauses.append(f"{key} = ${idx}")
                elif key == "metadata":
                    set_clauses.append(f"{key} = ${idx}::jsonb")
                else:
                    set_clauses.append(f"{key} = ${idx}")
                values.append(value)
                idx += 1

        if not set_clauses:
            return await self.get(agent_id, workspace_id=workspace_id)

        set_clauses.append(f"updated_at = ${idx}")
        values.append(datetime.now(UTC))
        idx += 1

        set_clauses.append("version = version + 1")

        values.append(agent_id)

        if workspace_id:
            values.append(workspace_id)
            query = f"""
                UPDATE agent_definitions
                SET {", ".join(set_clauses)}
                WHERE id = ${idx} AND deleted_at IS NULL
                AND (workspace_id = ${idx + 1} OR workspace_id IS NULL)
                RETURNING *
            """  # nosec B608 -- columns validated against ALLOWED_AGENT_COLUMNS, values parameterized
        else:
            query = f"""
                UPDATE agent_definitions
                SET {", ".join(set_clauses)}
                WHERE id = ${idx} AND deleted_at IS NULL
                RETURNING *
            """  # nosec B608

        async with pool.acquire() as conn:
            row = await conn.fetchrow(query, *values)
            if not row:
                return None
            return self._row_to_agent(row)

    async def restore(
        self, agent_id: str, updates: dict[str, Any], workspace_id: str | None = None
    ) -> AgentDefinition | None:
        """Restore a soft-deleted agent and update its fields.

        Clears deleted_at and applies the provided updates. Used by the
        template seeder to recover accidentally deleted system templates.

        Args:
            agent_id: Agent to restore
            updates: Dictionary of fields to update on the restored agent
            workspace_id: Optional workspace ID for scoped restores

        Returns:
            Restored AgentDefinition if found, None if agent doesn't exist
        """
        for key in updates:
            if key not in ALLOWED_AGENT_COLUMNS:
                raise ValueError(f"Invalid column for agent update: {key}")

        pool = self._ensure_pool()

        set_clauses = ["deleted_at = NULL"]
        values = []
        idx = 1

        for key, value in updates.items():
            if value is not None:
                if key == "tool_groups":
                    serialized = []
                    for tg in value:
                        if hasattr(tg, "model_dump"):
                            serialized.append(tg.model_dump(mode="json"))
                        else:
                            serialized.append(tg)
                    value = serialized
                    set_clauses.append(f"{key} = ${idx}::jsonb")
                elif key == "execution_mode":
                    value = value.value if hasattr(value, "value") else value
                    set_clauses.append(f"{key} = ${idx}")
                elif key == "metadata":
                    set_clauses.append(f"{key} = ${idx}::jsonb")
                else:
                    set_clauses.append(f"{key} = ${idx}")
                values.append(value)
                idx += 1

        set_clauses.append(f"updated_at = ${idx}")
        values.append(datetime.now(UTC))
        idx += 1

        set_clauses.append("version = version + 1")

        values.append(agent_id)

        if workspace_id:
            values.append(workspace_id)
            query = f"""
                UPDATE agent_definitions
                SET {", ".join(set_clauses)}
                WHERE id = ${idx} AND deleted_at IS NOT NULL
                AND (workspace_id = ${idx + 1} OR workspace_id IS NULL)
                RETURNING *
            """  # nosec B608 -- columns validated against ALLOWED_AGENT_COLUMNS, values parameterized
        else:
            query = f"""
                UPDATE agent_definitions
                SET {", ".join(set_clauses)}
                WHERE id = ${idx} AND deleted_at IS NOT NULL
                RETURNING *
            """  # nosec B608

        async with pool.acquire() as conn:
            row = await conn.fetchrow(query, *values)
            if not row:
                return None
            return self._row_to_agent(row)

    async def delete(self, agent_id: str, workspace_id: str | None = None) -> bool:
        """Soft-delete an agent definition.

        Sets deleted_at timestamp rather than removing the record.
        Preserves data for audit trail per Requirement 1.4.

        Args:
            agent_id: Agent to delete
            workspace_id: Optional workspace ID for scoped deletes

        Returns:
            True if agent was deleted, False if not found or already deleted
        """
        pool = self._ensure_pool()
        async with pool.acquire() as conn:
            if workspace_id:
                # Only delete if agent belongs to workspace (not system agents)
                result = await conn.execute(
                    """UPDATE agent_definitions
                       SET deleted_at = $1, updated_at = $1
                       WHERE id = $2 AND deleted_at IS NULL
                       AND workspace_id = $3""",
                    datetime.now(UTC),
                    agent_id,
                    workspace_id,
                )
            else:
                result = await conn.execute(
                    """UPDATE agent_definitions
                       SET deleted_at = $1, updated_at = $1
                       WHERE id = $2 AND deleted_at IS NULL""",
                    datetime.now(UTC),
                    agent_id,
                )
            return result == "UPDATE 1"

    async def list_agents(
        self, workspace_id: str | None = None
    ) -> list[AgentDefinition]:
        """List all agent definitions (excludes soft-deleted).

        If workspace_id is provided, returns agents belonging to that workspace
        plus system agents (workspace_id IS NULL).

        Args:
            workspace_id: Optional workspace ID for scoped queries

        Returns:
            List of active agent definitions
        """
        pool = self._ensure_pool()
        async with pool.acquire() as conn:
            if workspace_id:
                rows = await conn.fetch(
                    """SELECT * FROM agent_definitions
                       WHERE deleted_at IS NULL
                       AND (workspace_id = $1 OR workspace_id IS NULL)
                       ORDER BY created_at DESC""",
                    workspace_id,
                )
            else:
                rows = await conn.fetch(
                    """SELECT * FROM agent_definitions
                       WHERE deleted_at IS NULL
                       ORDER BY created_at DESC"""
                )
            return [self._row_to_agent(row) for row in rows]

    async def log_execution(self, execution: ExecutionRecord) -> str:
        """Log an execution record.

        Creates a new execution record for audit trail.
        Per Requirement 5.1, logs tool invocations with timestamps,
        parameters, and results.

        ``script_id`` is a foreign key to ``scripts`` (``20261026001401``,
        ``ON DELETE SET NULL``). A script deleted between dispatch and this write
        — or an id the interactive path was handed but never saved — fails that
        check; the run still happened, so its record is written unlinked rather
        than lost.

        Args:
            execution: Execution record to log

        Returns:
            Execution ID
        """
        pool = self._ensure_pool()

        input_messages = execution.input_messages or []
        output_message = execution.output_message or None
        tool_calls = execution.tool_calls or []
        token_usage = execution.token_usage or {}
        resolved_model_ref = (
            execution.resolved_model_ref.model_dump(mode="json")
            if execution.resolved_model_ref is not None
            else None
        )
        attempted_model_refs = [
            ref.model_dump(mode="json") for ref in execution.attempted_model_refs
        ]

        query = """
                INSERT INTO execution_records
                (id, user_id, workspace_id, started_at, completed_at,
                 status, execution_mode, input_messages, output_message, tool_calls,
                 token_usage, duration_ms, tool_call_count, error, iteration_count,
                 script_id, resolved_model_ref, attempted_model_refs)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb, $9::jsonb, $10::jsonb,
                        $11::jsonb, $12, $13, $14, $15, $16, $17::jsonb, $18::jsonb)
                ON CONFLICT (id) DO UPDATE SET
                    started_at = EXCLUDED.started_at,
                    completed_at = EXCLUDED.completed_at,
                    status = EXCLUDED.status,
                    execution_mode = EXCLUDED.execution_mode,
                    input_messages = CASE
                        WHEN EXCLUDED.input_messages = '[]'::jsonb THEN execution_records.input_messages
                        ELSE EXCLUDED.input_messages
                    END,
                    output_message = EXCLUDED.output_message,
                    tool_calls = EXCLUDED.tool_calls,
                    token_usage = EXCLUDED.token_usage,
                    duration_ms = EXCLUDED.duration_ms,
                    tool_call_count = EXCLUDED.tool_call_count,
                    error = EXCLUDED.error,
                    iteration_count = EXCLUDED.iteration_count,
                    script_id = COALESCE(EXCLUDED.script_id, execution_records.script_id),
                    resolved_model_ref = COALESCE(
                        EXCLUDED.resolved_model_ref,
                        execution_records.resolved_model_ref
                    ),
                    attempted_model_refs = CASE
                        WHEN EXCLUDED.attempted_model_refs = '[]'::jsonb
                            THEN execution_records.attempted_model_refs
                        ELSE EXCLUDED.attempted_model_refs
                    END
                """

        def _args(script_id: str | None) -> tuple:
            return (
                execution.id,
                execution.user_id,
                execution.workspace_id,
                execution.started_at,
                execution.completed_at,
                execution.status,
                execution.execution_mode,
                input_messages,
                output_message,
                tool_calls,
                token_usage,
                execution.duration_ms,
                execution.tool_call_count,
                execution.error,
                execution.iteration_count,
                script_id,
                resolved_model_ref,
                attempted_model_refs,
            )

        async with pool.acquire() as conn:
            try:
                await conn.execute(query, *_args(execution.script_id))
            except asyncpg.ForeignKeyViolationError as exc:
                if (
                    exc.constraint_name != EXECUTION_SCRIPT_FK
                    or execution.script_id is None
                ):
                    raise
                logger.warning(
                    f"Execution {execution.id}: script {execution.script_id} no "
                    "longer exists; recording the run without its script link"
                )
                await conn.execute(query, *_args(None))
        return execution.id

    async def create_execution(self, execution: ExecutionRecord) -> str:
        """Create an execution record (alias for log_execution).

        Args:
            execution: Execution record to create

        Returns:
            Execution ID
        """
        return await self.log_execution(execution)

    async def update_execution(
        self, execution_id: str, updates: dict[str, Any]
    ) -> None:
        """Update an execution record.

        Used to update status, completion time, results, etc.

        Args:
            execution_id: Execution to update
            updates: Dictionary of fields to update
        """
        for key in updates:
            if key not in ALLOWED_EXECUTION_COLUMNS:
                raise ValueError(f"Invalid column for execution update: {key}")

        pool = self._ensure_pool()

        jsonb_fields = {
            "input_messages",
            "output_message",
            "tool_calls",
            "token_usage",
            "resolved_model_ref",
            "attempted_model_refs",
        }

        set_clauses = []
        values = []
        idx = 1  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli

        for key, value in updates.items():
            if (
                key in jsonb_fields
            ):  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
                set_clauses.append(f"{key} = ${idx}::jsonb")
                if isinstance(value, ModelRef):
                    value = value.model_dump(mode="json")
                elif isinstance(value, list):
                    value = [
                        item.model_dump(mode="json")
                        if isinstance(item, ModelRef)
                        else item
                        for item in value
                    ]
                values.append(value)
            else:
                set_clauses.append(f"{key} = ${idx}")
                values.append(value)
            idx += 1

        values.append(execution_id)

        query = f"""
            UPDATE execution_records
            SET {", ".join(set_clauses)}
            WHERE id = ${idx}
        """  # nosec B608 -- columns from jsonb_fields constant set, values parameterized

        async with pool.acquire() as conn:
            await conn.execute(  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
                query, *values
            )  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli

    async def get_execution(self, execution_id: str) -> ExecutionRecord | None:
        """Get an execution record by ID.

        Args:
            execution_id: Execution identifier

        Returns:
            ExecutionRecord if found, None otherwise
        """
        pool = self._ensure_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM execution_records WHERE id = $1",
                execution_id,
            )
            if not row:
                return None
            return self._row_to_execution(row)

    async def list_executions(
        self,
        user_id: str | None = None,
        workspace_id: str | None = None,
        status: str | None = None,
        started_after: datetime | None = None,
        started_before: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
        script_id: str | None = None,
        exclude_ids: tuple[str, ...] = (),
        visible_to: str | None = None,
    ) -> list[ExecutionRecord]:
        """List execution records with optional filters.

        Per Requirement 5.2, supports filtering by user,
        workspace, time range, and status.

        Args:
            user_id: Filter by user
            workspace_id: Filter by workspace
            status: Filter by status (running, completed, failed, cancelled)
            started_after: Filter by start time (after)
            started_before: Filter by start time (before)
            limit: Maximum records to return
            offset: Number of matching records to skip
            script_id: Filter to a single script's runs (the scripts viewport's
                run-history feed; uses the partial idx_executions_script_id).
            exclude_ids: IDs represented by a more current ephemeral record.
            visible_to: Keep only what this principal may read: their own
                executions and every script run (``can_read_execution`` in SQL).

        Returns:
            List of matching execution records
        """
        pool = self._ensure_pool()

        conditions = []
        values = []
        idx = 1

        if user_id:
            conditions.append(f"user_id = ${idx}")
            values.append(user_id)
            idx += 1

        if workspace_id:
            conditions.append(f"workspace_id = ${idx}")
            values.append(workspace_id)
            idx += 1

        if script_id:
            conditions.append(f"script_id = ${idx}")
            values.append(
                script_id
            )  # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
            idx += 1

        if status:
            conditions.append(f"status = ${idx}")
            values.append(status)
            idx += 1

        if started_after:
            conditions.append(f"started_at >= ${idx}")
            values.append(started_after)
            idx += 1

        if started_before:
            # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
            conditions.append(f"started_at <= ${idx}")
            values.append(started_before)
            idx += 1

        if exclude_ids:
            conditions.append(f"NOT (id = ANY(${idx}::text[]))")
            values.append(list(exclude_ids))
            idx += 1

        if visible_to:
            conditions.append(f"(user_id = ${idx} OR script_id IS NOT NULL)")
            values.append(visible_to)
            idx += 1
        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        limit_idx = idx
        values.append(limit)
        idx += 1
        offset_idx = idx
        values.append(offset)

        query = f"""
            SELECT * FROM execution_records
            {where_clause}
            ORDER BY started_at DESC, id DESC
            LIMIT ${limit_idx}
            OFFSET ${offset_idx}
        """  # nosec B608 -- field names from hardcoded whitelist, values are parameterized

        async with pool.acquire() as conn:
            # nosemgrep: python.lang.security.audit.sqli.asyncpg-sqli.asyncpg-sqli
            rows = await conn.fetch(query, *values)
            return [self._row_to_execution(row) for row in rows]

    def _row_to_agent(self, row: asyncpg.Record) -> AgentDefinition:
        """Convert database row to AgentDefinition."""
        tool_groups_raw = row["tool_groups"] or []
        tool_groups = [ToolGroup(**tg) for tg in tool_groups_raw]
        metadata_raw = row["metadata"] or {}

        return AgentDefinition(
            id=row["id"],
            name=row["name"],
            description=row["description"],
            system_prompt=row["system_prompt"],
            workspace_id=row.get("workspace_id"),
            tool_groups=tool_groups,
            execution_mode=row.get("execution_mode", "chat")
            if row.get("execution_mode") in ExecutionMode._value2member_map_
            else "chat",
            model_id=row["model_id"] or "unknown",
            max_iterations=row["max_iterations"],
            version=row.get("version", 1),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            created_by=row["created_by"],
            deleted_at=row.get("deleted_at"),
            metadata=metadata_raw,
        )

    def _row_to_execution(self, row: asyncpg.Record) -> ExecutionRecord:
        """Convert database row to ExecutionRecord."""
        return ExecutionRecord(
            id=row["id"],
            user_id=row["user_id"],
            workspace_id=row["workspace_id"],
            script_id=row.get("script_id"),
            started_at=row["started_at"],
            completed_at=row["completed_at"],
            status=row["status"],
            execution_mode=row.get("execution_mode"),
            input_messages=row["input_messages"],
            output_message=row["output_message"],
            tool_calls=row["tool_calls"] or [],
            token_usage=row["token_usage"] or {},
            duration_ms=row.get("duration_ms"),
            tool_call_count=row.get("tool_call_count", 0),
            error=row["error"],
            iteration_count=row.get("iteration_count", 0),
            resolved_model_ref=(
                ModelRef.model_validate(row.get("resolved_model_ref"))
                if row.get("resolved_model_ref")
                else None
            ),
            attempted_model_refs=[
                ModelRef.model_validate(ref)
                for ref in (row.get("attempted_model_refs") or [])
            ],
        )
