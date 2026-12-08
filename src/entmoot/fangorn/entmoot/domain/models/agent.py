"""Agent definition and execution models.

Agents are persistent configurations that define how an AI agent behaves,
what tools it can access, and its system prompt. Execution history tracks
all invocations for audit and replay.
"""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from fangorn.entmoot.domain.models.llm import ModelRef


class ExecutionMode(StrEnum):
    """Execution framework selector.

    Determines which executor class handles a job. Neither mode is
    agent-specific -- both are orchestration frameworks that happen to be
    dispatched through entmoot's worker.

    Attributes:
        CHAT: Strands-based conversational agent with full tool discovery
        SCRIPT: Runs an agent-authored script in the sandbox
    """

    CHAT = "chat"
    SCRIPT = "script"


class ExecutionStatus(StrEnum):
    """Execution status for agent invocations.

    Attributes:
        QUEUED: Submitted but not yet picked up by a worker
        RUNNING: Execution is in progress
        AWAITING_TRAINING: Legacy. No execution enters this state any more —
            a long training job is polled, not suspended. Retained so an
            execution_records row written before that change still
            deserializes, and so an operator can close one out.
        COMPLETED: Execution finished successfully
        FAILED: Execution failed with an error
        CANCELLING: Cancellation requested, worker has not yet stopped
        CANCELLED: Execution was cancelled by user or system
    """

    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_TRAINING = "awaiting_training"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        """True if no further transition out of this status is possible.

        "Which statuses are final" is a property of the status itself, so it
        belongs on the enum rather than being restated by each caller. It had
        been written out twice — ``_TERMINAL`` in ``application/lifecycle.py``
        and ``_TERMINAL_EXECUTION_STATUSES`` in ``api/routes/history.py`` — two
        copies of one domain rule that agreed only by coincidence. Adding a
        terminal status would have had to be remembered in both places, and the
        route's copy would silently keep polling an execution that had finished.

        Note ``CANCELLING`` is deliberately NOT terminal: cancellation has been
        requested but the worker has not stopped yet, so the execution is still
        live and still transitions (to ``CANCELLED``).
        """
        return self in _TERMINAL_STATUSES


# Defined after the class because a StrEnum body cannot reference its own
# members in a frozenset while the class is still being constructed.
_TERMINAL_STATUSES = frozenset({
    ExecutionStatus.COMPLETED,
    ExecutionStatus.FAILED,
    ExecutionStatus.CANCELLED,
})


class ToolGroup(BaseModel):
    """A named group of tools associated with an agent.

    Tool groups are ADVISORY metadata — a description of which servers an
    agent is expected to work with, useful for documentation, UI display,
    and prompt construction. They are NOT an authorization boundary: nothing
    enforces them at discovery or invocation time. Authorization policy
    belongs to Warden (``ResourcePermission``) when it is wired in; until
    then agents can reach every registered server. The enforced exceptions
    are the deny-lists in the SDK invoker: ``SCRIPT_DENIED_TOOL_PATTERNS``
    keeps a cron from minting scripts or model infrastructure, and
    ``CHAT_DENIED_TOOL_PATTERNS`` keeps chat from training or serving a model
    except through a build.

    Attributes:
        name: Tool group identifier (e.g., "xylem-workspace", "roots-geospatial-esri")
        description: Human-readable description
        tools: List of specific tool names (empty = all tools in group)
    """

    model_config = ConfigDict(frozen=True)

    name: str = Field(description="Tool group identifier")
    description: str | None = Field(default=None, description="Description")
    tools: list[str] = Field(
        default_factory=list,
        description="Specific tools (empty = all)",
    )


class BasePromptState(StrEnum):
    """Which base prompt a built-in agent runs with, as the agent listing shows it."""

    SHIPPED = "shipped"
    """The prompt that ships with Entmoot."""

    OVERRIDDEN = "overridden"
    """A platform admin's override (its text is on the admin route only)."""

    INVALID = "invalid"
    """An override that no longer renders; chats with it fail with 503."""


class AgentDefinition(BaseModel):
    """Definition of an agent's configuration.

    Stored in the Agent Registry and used to configure agent behavior
    during invocation.

    Attributes:
        id: Unique agent identifier
        name: Human-readable name
        description: What this agent does
        system_prompt: Base system prompt for the agent
        tool_groups: Tool groups this agent can access
        execution_mode: Execution framework to use (chat, script)
        model_id: LLM model ID for this agent
        max_iterations: Maximum tool call iterations
        version: Version number for tracking updates
        created_at: When the agent was created
        updated_at: When the agent was last modified
        created_by: User who created the agent
        deleted_at: Soft delete timestamp
        metadata: Additional configuration
        workspace_id: Workspace for multi-tenant isolation (None for system agents)
    """

    id: str = Field(description="Unique agent identifier")
    name: str = Field(description="Human-readable name")
    description: str = Field(description="What this agent does")
    system_prompt: str = Field(description="Base system prompt")
    workspace_id: str | None = Field(
        default=None,
        description="Workspace ID for multi-tenant isolation (None for system agents)",
    )
    tool_groups: list[ToolGroup] = Field(
        default_factory=list,
        description="Advisory tool groups associated with this agent "
        "(documentation/UI metadata, not an enforced boundary).",
    )
    execution_mode: ExecutionMode = Field(
        default=ExecutionMode.CHAT,
        description="Execution framework to use when invoking this agent",
    )
    model_id: str = Field(
        default="",
        description="LLM model ID for this agent (e.g., Bedrock model ARN)",
    )
    max_iterations: int = Field(
        default=10,
        ge=1,
        le=50,
        description="Maximum tool call iterations",
    )
    version: int = Field(
        default=1,
        ge=1,
        description="Version number for tracking updates",
    )

    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Creation timestamp",
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Last update timestamp",
    )
    created_by: str | None = Field(
        default=None,
        description="Creator user ID",
    )
    deleted_at: datetime | None = Field(
        default=None,
        description="Soft delete timestamp",
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Additional configuration",
    )
    base_prompt_state: BasePromptState | None = Field(
        default=None,
        description="Built-in agents in a listing only: whether system_prompt "
        "(always the shipped prompt there) is replaced by an admin override, or "
        "by one that no longer renders. Null for stored agents.",
    )


class AgentCreateRequest(BaseModel):
    """Request to create a new agent definition."""

    id: str = Field(description="Unique agent identifier")
    name: str = Field(description="Human-readable name")
    description: str = Field(description="What this agent does")
    system_prompt: str = Field(description="Base system prompt")
    tool_groups: list[ToolGroup] = Field(
        default_factory=list,
        description="Advisory tool groups associated with this agent",
    )
    execution_mode: ExecutionMode = Field(
        default=ExecutionMode.CHAT,
        description="Execution framework to use when invoking this agent",
    )
    model_id: str | None = Field(
        default=None, description="LLM model ID (None = use server default)"
    )
    max_iterations: int = Field(default=10, ge=1, le=50)
    metadata: dict[str, Any] = Field(default_factory=dict)


class AgentUpdateRequest(BaseModel):
    """Request to update an agent definition."""

    name: str | None = Field(default=None)
    description: str | None = Field(default=None)
    system_prompt: str | None = Field(default=None)
    tool_groups: list[ToolGroup] | None = Field(default=None)
    execution_mode: ExecutionMode | None = Field(default=None)
    model_id: str | None = Field(default=None)
    max_iterations: int | None = Field(default=None, ge=1, le=50)
    metadata: dict[str, Any] | None = Field(default=None)


class ExecutionRecord(BaseModel):
    """Record of an execution for audit trail.

    Attributes:
        id: Unique execution identifier
        user_id: User who invoked the execution
        workspace_id: Workspace context
        started_at: Execution start time
        completed_at: Execution end time
        status: Execution status (running, completed, failed, cancelled)
        execution_mode: Executor mode used
        input_messages: Messages provided to the agent
        output_message: Agent's response
        tool_calls: Tools invoked during execution
        token_usage: LLM token consumption
        duration_ms: Total execution duration in milliseconds
        tool_call_count: Number of tool calls made
        error: Error message if failed
        iteration_count: Number of iterations used during execution
    """

    id: str = Field(description="Execution ID")
    user_id: str = Field(description="User who invoked")
    workspace_id: str = Field(description="Workspace context")
    session_id: str | None = Field(
        default=None,
        description=(
            "Chat session this execution belongs to, when submitted from a "
            "chat. Lets the client discover in-flight generations for a chat "
            "server-side (resume after refresh) instead of trusting "
            "localStorage."
        ),
    )
    script_id: str | None = Field(
        default=None,
        description=(
            "The script this run executed, for script-mode runs (NULL for "
            "chat). Lets the scripts viewport list a script's run history."
        ),
    )
    started_at: datetime = Field(description="Start time")
    completed_at: datetime | None = Field(default=None, description="End time")
    status: ExecutionStatus = Field(description="Execution status")
    execution_mode: str | None = Field(default=None, description="Executor mode used")
    input_messages: list[dict[str, Any]] = Field(description="Input messages")
    output_message: dict[str, Any] | None = Field(
        default=None, description="Output message"
    )
    tool_calls: list[dict[str, Any]] = Field(
        default_factory=list, description="Tool calls made"
    )
    token_usage: dict[str, int] = Field(default_factory=dict, description="Token usage")
    duration_ms: int | None = Field(default=None, description="Total duration in ms")
    tool_call_count: int = Field(default=0, description="Number of tool calls made")
    error: str | None = Field(default=None, description="Error if failed")

    iteration_count: int = Field(
        default=0,
        ge=0,
        description="Number of iterations used during execution",
    )
    resolved_model_ref: ModelRef | None = Field(
        default=None,
        description="Model bound after the first successful stream event",
    )
    attempted_model_refs: list[ModelRef] = Field(
        default_factory=list,
        description="Ordered model candidates attempted before binding",
    )
