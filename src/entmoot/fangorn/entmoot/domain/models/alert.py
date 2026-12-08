"""Alert domain model — monitors whose scripts declare their own state.

An alert is a named monitor attached to a script. The script itself decides
whether the situation is bad, because the script is the only thing that holds the
rows and understands them; it says so via the sandbox ``alerts`` namespace and
this model stores the answer.

That inverts the previous design, which asked a separate service to re-derive the
judgement after the fact by evaluating a condition DSL against a persisted
artifact. Re-deriving required evidence to derive from, which is why scripts were
told to persist a filtered dataset per run just so a threshold could read its row
count — one catalogue row per run, forever. Declared state needs no evidence
artifact, so there is nothing to expire and no reaper.

An alert lives in ``entmoot.alerts``, next to the script that owns it, for the
same reason the script row lives here: state is *declared by a run*. The writer is
always the executor mid-run, the state is meaningless without the execution that
produced it, and ``(workspace_id, script_id, name)`` is the identity — so the
monitor is an aspect of a script, not an independent resource. Co-located, that
relationship is a real foreign key rather than an id pointing across a service.

There is deliberately no Notification model. A notification is a *view* over
alerts — "in alarm, and I haven't dismissed it since it last changed" — so the only
thing persisted per user is the dismissal, a row in ``alert_acknowledgements`` with
no domain model of its own. Storing a row per firing would restate what
``state_changed_at`` already knows and grow without bound, which is what the old
``alert_events`` table did.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

AlertState = Literal["ok", "alarm", "unknown"]
"""A monitor's current state.

``unknown`` is the honest initial value: the monitor exists but its script has not
run yet, which is distinct from "checked and fine". Rendering it as ok would claim
a reassurance nothing has earned.
"""


class Alert(BaseModel):
    """A named monitor whose state its script declares."""

    id: str = Field(description="Stable id, e.g. 'alert-<uuid>'.")
    workspace_id: str = Field(description="Owning workspace.")
    name: str = Field(
        description="Short human-readable name. Unique per (workspace, script) — "
        "it is how the script's own code addresses this monitor."
    )
    description: str = Field(default="", description="What the monitor watches.")
    script_id: str = Field(description="The script that declares this state.")
    state: AlertState = Field(
        default="unknown", description="Current state, as last declared."
    )
    reason: str = Field(
        default="",
        description="One line from the script explaining the current state — the "
        "headline the monitoring card shows.",
    )
    details: dict[str, Any] = Field(
        default_factory=dict,
        description="Evidence the script attached to justify the state (matched "
        "rows, computed metrics). Carried inline instead of persisted as a "
        "dataset; this is what the card's 'why?' view renders.",
    )
    source_dataset_ids: list[str] = Field(
        default_factory=list,
        description="Datasets the judgement was made about — the entry points into "
        "the lineage graph for 'where did that number come from?'. The run's full "
        "lineage is already reachable via last_execution_id; these narrow it to the "
        "inputs that actually mattered.",
    )
    state_changed_at: datetime | None = Field(
        default=None,
        description="When the state last CHANGED — not when it was last written. "
        "Repeated alarm declarations do not advance it. Compared against a user's "
        "acknowledgement to decide whether the monitor is in their feed.",
    )
    last_execution_id: str | None = Field(
        default=None,
        description="Execution id of the run that last declared state — the key "
        "into the lineage graph for that run's full dataset provenance.",
    )
    last_run_at: datetime | None = Field(
        default=None, description="When state was last declared."
    )
    created_at: datetime | None = Field(default=None)
    updated_at: datetime | None = Field(default=None)
