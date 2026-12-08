"""What the client submitting a turn can do for the agent.

A browser showing a chat can answer requests the agent's sandbox sends back
through it; an API client, a scheduled script or an eval cannot. The client
declares its capabilities on every submission, and the platform offers the
agent an SDK method only when the client that has to serve it said it can.

Add a member here for the next "ask the client" feature, and map it to the SDK
methods it unlocks in ``CAPABILITY_GATED_METHODS``
(``infrastructure/sandbox/sdk_registry.py``).
"""

from __future__ import annotations

from enum import StrEnum


class ClientCapability(StrEnum):
    """A request the submitting client can answer during the turn."""

    MAP_SNAPSHOT = "map_snapshot"
    """The client shows this chat's map and answers ``ui.snapshot()``."""

    MAP_STATE = "map_state"
    """The client reports what its maps show (``ui_state`` on the turn and
    ``PUT /executions/{id}/ui-state`` after UI actions), so ``ui.state()`` can
    answer."""


__all__ = ["ClientCapability"]
