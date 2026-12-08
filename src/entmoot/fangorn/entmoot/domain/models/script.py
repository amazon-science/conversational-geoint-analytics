"""Script domain model — agent-authored plans-as-code.

A script is a flat unit of repeatable work: metadata + Python ``code`` + optional
cron. The ScriptExecutor runs the code in the sandbox.

Scripts live in ``entmoot.scripts`` because a script is an *execution* concern:
the only things that read a script row are the executor that runs it, the
scheduler that decides when, and the viewport that reports what happened. Its run
history is already here (``execution_records.script_id``), so co-locating the row
with the runs removes a per-job HTTP hop from the hot path and lets the two be
joined instead of stitched together across a service boundary.

This is the single storage-side model — there is no second view of it elsewhere.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from fangorn.entmoot.domain.models.script_params import ScriptParamValue


class Script(BaseModel):
    """A stored, runnable script (plans-as-code)."""

    id: str = Field(description="Stable id, e.g. 'script-<uuid>'.")
    workspace_id: str = Field(default="", description="Owning workspace.")
    name: str = Field(default="", description="Short human-readable name.")
    description: str = Field(default="", description="What the script does.")
    code: str = Field(default="", description="The Python source the executor runs.")
    params: dict[str, ScriptParamValue] = Field(
        default_factory=dict,
        description="Default parameter values, keyed by name; substituted for "
        "$params.<name> at run time and overridable per run.",
    )
    sdk_scopes: list[str] = Field(
        default_factory=list,
        description="SDK namespaces the sandbox exposes to the code.",
    )
    version: str = Field(
        default="0.0.1",
        description=(
            "Revision of this script's content. Distinct from "
            "``provenance.sdk_version``, which records the SDK surface the code "
            "was authored against: a script can be edited many times without the "
            "SDK moving, and the SDK can move without the script changing. "
            "Defaults rather than being required so rows written before the field "
            "existed still load."
        ),
    )
    cron_schedule: str | None = Field(
        default=None,
        description="5-field cron for scheduled runs; None if unscheduled.",
    )
    schedule_timezone: str = Field(
        default="UTC", description="IANA timezone the cron is evaluated in."
    )
    schedule_enabled: bool = Field(
        default=False, description="Whether the scheduler should fire this script."
    )
    schedule_context: dict[str, Any] | None = Field(
        default=None,
        description="Serialized DelegatedRequestContext carrying the delegation "
        "grant the scheduler submits the run under.",
    )
    provenance: dict[str, Any] | None = Field(
        default=None,
        description="Authoring provenance (source execution id, sdk_version).",
    )
    last_execution_id: str | None = Field(
        default=None, description="Execution id of the most recent run."
    )
    last_run_at: datetime | None = Field(
        default=None, description="When the script last ran."
    )
    schedule_consecutive_failures: int = Field(
        default=0,
        description="Consecutive failed scheduled runs. Reset to 0 by any "
        "successful run; the auto-suspend backstop trips when it reaches the "
        "configured threshold.",
    )
    schedule_suspended_at: datetime | None = Field(
        default=None,
        description="When the auto-suspend backstop last disabled this schedule "
        "for too many consecutive failures; None if not auto-suspended. Set "
        "alongside schedule_enabled=False, so an auto-suspend is distinguishable "
        "from a user disabling the schedule.",
    )
    schedule_suspend_reason: str | None = Field(
        default=None,
        description="Human-readable reason the schedule was auto-suspended.",
    )
    created_at: datetime | None = Field(default=None)
    updated_at: datetime | None = Field(default=None)

    # Rows written before a field existed still load, and a payload carrying
    # extra keys (e.g. a client echoing back a projection) does not hard-fail.
    model_config = {"extra": "ignore"}
