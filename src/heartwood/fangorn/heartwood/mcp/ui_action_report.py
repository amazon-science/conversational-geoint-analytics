"""Shared wire format for the UIAction tool's per-action report.

Xylem's ``UIAction`` tool is the sole authority on whether a requested UI
action is legal, and it answers in free text: a header plus one numbered line
per action. Entmoot's sandbox ``ui`` namespace parses that report and emits a
browser effect ONLY for the lines reporting acceptance.

That makes the line format a load-bearing cross-service contract in an easy
place to break: Xylem and Entmoot are independent services with no dependency
between them, so if the producer's wording drifts the consumer's regex simply
stops matching — and the failure is silent and inverted. Every action parses as
rejected, so no UI effect is emitted, the dataset-surfacing latch never sets,
and the auto-surface net fires even when the agent did surface a dataset.

Both sides therefore build and read the format through this module — the one
place they can share, since each already depends on heartwood.
"""

from __future__ import annotations

import re

#: Matches an accepted line, capturing its 1-based index and action name.
#: Anchored and strict: anything else (a REJECTED line, a malformed report) must
#: NOT parse as an acceptance, since parsing is what authorizes a browser effect.
ACCEPTED_ACTION_PATTERN = re.compile(
    r"^(?P<index>\d+)\.\s+(?P<action>\S+)\s+—\s+UI action requested\.$"
)


def accepted_action_line(index: int, action: str) -> str:
    """Build the report line marking one action as accepted.

    Args:
        index: 1-based position of the action in the request array.
        action: The accepted action's name.

    Returns:
        The canonical accepted line, parseable by ACCEPTED_ACTION_PATTERN.
    """
    return f"{index}. {action} — UI action requested."


def rejected_action_line(index: int, action: str, reason: str) -> str:
    """Build the report line marking one action as rejected.

    Args:
        index: 1-based position of the action in the request array.
        action: The rejected action's name.
        reason: Why it was rejected — surfaced to the model to act on.

    Returns:
        The canonical rejected line. Deliberately NOT matched by
        ACCEPTED_ACTION_PATTERN.
    """
    return f"{index}. {action} — REJECTED: {reason}"


__all__ = [
    "ACCEPTED_ACTION_PATTERN",
    "accepted_action_line",
    "rejected_action_line",
]
