"""DTOs for dynamic worker dispatch.

The lead agent gets a ``spawn`` tool that fans out goal-scoped worker subagents
at runtime. ``ChatSpawnTask`` is one such request — the lead inlines the goal,
the SDK scopes, and an optional prompt. ``WorkerResult`` is what each worker
reports back, with the datasets it made as ``WorkspaceRef`` references; the
lead reasons over a JSON array of them to decide its next move.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from fangorn.entmoot.domain.models.execution import ToolErrorSummary
from fangorn.heartwood.models import WorkspaceRef


class SpawnRole(BaseModel):
    """A worker the lead asks for by name instead of describing it.

    The role fixes the worker's SDK scopes and instructions; the lead supplies
    only the goal. Because the lead cannot widen a role, a role may hold a scope
    that no free-form worker is given.
    """

    model_config = ConfigDict(frozen=True)

    name: str = Field(description="Role name the lead passes to spawn.")
    scopes: tuple[str, ...] = Field(
        description="SDK scopes the worker gets. The role runs only when all of "
        "them are active in the session."
    )
    brief: str = Field(description="Instructions added to the default worker prompt.")
    description: str = Field(
        description="What the lead reads about this role in the spawn tool's "
        "description. Shown only while the role can run."
    )

    def is_available(self, active_scopes: Collection[str]) -> bool:
        """Whether every scope the role needs is among ``active_scopes``."""
        return set(self.scopes) <= set(active_scopes)


class ChatSpawnTask(BaseModel):
    """A validated, normalized chat worker request.

    Built from the free-form dict the lead passes to chat's ``spawn`` tool: the
    lead supplies the goal, the SDK scopes it should get (a subset of the lead's
    allowed scopes), and optionally a custom system prompt. There is
    deliberately no per-task model override — a worker runs the same model as
    the lead, so there's no unvalidated model id flowing to the provider.
    """

    role: str = Field(description="Short kebab-case worker label (event tagging).")
    goal: str = Field(description="Self-contained instructions the worker sees.")
    scopes: list[str] = Field(
        default_factory=list,
        description="SDK namespace scopes granted to the worker's sandbox.",
    )
    requested_scopes: list[str] | None = Field(
        default=None,
        description="Scopes the lead asked for (None: the lead named none).",
    )
    dropped_scopes: list[str] = Field(
        default_factory=list,
        description="Requested scopes that are not available, so not granted.",
    )
    system_prompt: str = Field(
        description="Worker system prompt (default worker prompt when unset).",
    )


class WorkerResult(BaseModel):
    """The outcome a spawned worker reports back to the lead."""

    role: str = Field(description="Worker role that ran.")
    goal: str = Field(description="Goal the worker was given.")
    status: Literal["completed", "incomplete", "stopped", "failed", "skipped"] = Field(
        description=(
            "'completed' if the worker finished cleanly, 'incomplete' if its "
            "last model stop was not clean (guardrail, content filter, "
            "max_tokens, a loop broken mid tool call), 'stopped' if it was "
            "hard-stopped (see stop_reason; its summary is partial), 'failed' "
            "if it raised, 'skipped' if it never ran (see reason)."
        )
    )
    reason: str | None = Field(
        default=None, description="Why the task was skipped (set when skipped)."
    )
    stop_reason: str | None = Field(
        default=None,
        description=(
            "Why the worker ended early: the hard-stop reason (e.g. "
            "'tool_budget_exhausted') or the model's stop reason when incomplete."
        ),
    )
    tool_errors: ToolErrorSummary | None = Field(
        default=None,
        description="The worker's errored SDK calls (count, tools, first error).",
    )
    requested_scopes: list[str] | None = Field(
        default=None, description="Scopes the lead asked for, if it named any."
    )
    granted_scopes: list[str] = Field(
        default_factory=list, description="Scopes the worker's sandbox received."
    )
    dropped_scopes: list[str] = Field(
        default_factory=list,
        description="Requested scopes that are not available, so not granted.",
    )
    summary: str | None = Field(
        default=None, description="Trimmed worker output (set when completed)."
    )
    error: str | None = Field(
        default=None, description="Error message (set when failed/rejected)."
    )
    datasets: list[WorkspaceRef] = Field(
        default_factory=list,
        description=(
            "Datasets the worker's SDK calls persisted, in creation order. "
            "Harvested whatever the status, so a worker that failed or was "
            "stopped still hands back what it made."
        ),
    )
    datasets_omitted: int = Field(
        default=0,
        description=(
            "Persisted outputs not listed: older ones past the cap, or ones whose "
            "receipt was unreadable. Find them with workspace.find."
        ),
    )


__all__ = ["ChatSpawnTask", "SpawnRole", "WorkerResult"]
