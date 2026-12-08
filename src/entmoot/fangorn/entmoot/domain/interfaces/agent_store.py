"""Agent store protocol for persistence operations.

Defines the interface for agent definition and execution history storage.
Infrastructure implementations (PostgreSQL, etc.) must implement this protocol.
"""

from datetime import datetime
from typing import Any, Protocol

from fangorn.entmoot.domain.models.agent import AgentDefinition, ExecutionRecord


class IAgentStore(Protocol):
    """Domain interface for agent persistence.

    Defines CRUD operations for AgentDefinition and execution history.
    Infrastructure layer provides concrete implementations.

    Requirements:
        - 1.1: Store agent with unique identifier, name, description, capability set
        - 1.3: Version definitions and maintain history on update
        - 1.4: Soft deletion retaining definition for audit trail
        - 5.1: Log all tool invocations with timestamps, parameters, results
        - 5.2: Support filtering by agent, user, workspace, time range, status
    """

    async def get(self, agent_id: str) -> AgentDefinition | None:
        """Get an agent definition by ID (excludes soft-deleted).

        Args:
            agent_id: Unique agent identifier

        Returns:
            AgentDefinition if found and not deleted, None otherwise
        """
        ...

    async def get_including_deleted(self, agent_id: str) -> AgentDefinition | None:
        """Get an agent definition by ID (includes soft-deleted).

        Used for audit purposes to retrieve deleted agents.

        Args:
            agent_id: Unique agent identifier

        Returns:
            AgentDefinition if found (including deleted), None otherwise
        """
        ...

    async def save(self, agent: AgentDefinition) -> AgentDefinition:
        """Save a new agent definition.

        Args:
            agent: Agent definition to save

        Returns:
            Saved agent definition

        Raises:
            ValueError: If agent with same ID already exists
        """
        ...

    async def update(
        self, agent_id: str, updates: dict[str, Any]
    ) -> AgentDefinition | None:
        """Update an agent definition.

        Increments version number automatically on each update.
        Updates the updated_at timestamp.

        Args:
            agent_id: Agent to update
            updates: Dictionary of fields to update

        Returns:
            Updated AgentDefinition if found, None if not found or deleted
        """
        ...

    async def restore(
        self, agent_id: str, updates: dict[str, Any]
    ) -> AgentDefinition | None:
        """Restore a soft-deleted agent and update its fields.

        Clears deleted_at and applies the provided updates.
        Used by the template seeder to recover accidentally deleted system templates.

        Args:
            agent_id: Agent to restore
            updates: Dictionary of fields to update on the restored agent

        Returns:
            Restored AgentDefinition if found, None if agent doesn't exist
        """
        ...

    async def delete(self, agent_id: str) -> bool:
        """Soft-delete an agent definition.

        Sets deleted_at timestamp rather than removing the record.
        Preserves data for audit trail per Requirement 1.4.

        Args:
            agent_id: Agent to delete

        Returns:
            True if agent was deleted, False if not found or already deleted
        """
        ...

    async def list_agents(self) -> list[AgentDefinition]:
        """List all agent definitions (excludes soft-deleted).

        Returns:
            List of active agent definitions
        """
        ...

    async def log_execution(self, execution: ExecutionRecord) -> str:
        """Log an execution record.

        Creates a new execution record for audit trail.
        Per Requirement 5.1, logs tool invocations with timestamps,
        parameters, and results.

        Args:
            execution: Execution record to log

        Returns:
            Execution ID
        """
        ...

    async def update_execution(
        self, execution_id: str, updates: dict[str, Any]
    ) -> None:
        """Update an execution record.

        Used to update status, completion time, results, etc.

        Args:
            execution_id: Execution to update
            updates: Dictionary of fields to update
        """
        ...

    async def get_execution(self, execution_id: str) -> ExecutionRecord | None:
        """Get an execution record by ID.

        Args:
            execution_id: Execution identifier

        Returns:
            ExecutionRecord if found, None otherwise
        """
        ...

    async def list_executions(
        self,
        agent_id: str | None = None,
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

        Per Requirement 5.2, supports filtering by agent, user,
        workspace, time range, and status.

        Args:
            agent_id: Filter by agent
            user_id: Filter by user
            workspace_id: Filter by workspace
            status: Filter by status (running, completed, failed, cancelled)
            started_after: Filter by start time (after)
            started_before: Filter by start time (before)
            limit: Maximum records to return
            offset: Number of matching records to skip
            script_id: Filter to a single script's runs (scripts run-history feed)
            exclude_ids: Execution IDs supplied by a more current overlay
            visible_to: Keep only what this principal may read: their own
                executions and every script run.

        Returns:
            List of matching execution records
        """
        ...


__all__ = ["IAgentStore"]
