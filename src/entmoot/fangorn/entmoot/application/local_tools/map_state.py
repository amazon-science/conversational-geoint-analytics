"""The map-state suite: what the user's maps show, as the browser reported it.

Pairs with ``ui.state()`` in ``infrastructure/sandbox/sdk/ui.py``. Served
in-process because the state lives in this service's Valkey
(``application/ui_state.py``), written by ``PUT /executions/{id}/ui-state``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fangorn.entmoot.application.local_tools.results import err, ok
from fangorn.entmoot.application.ui_state import UIStateService
from fangorn.entmoot.config import EntmootConfig
from fangorn.entmoot.domain.map_state_render import render_map_state

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from fangorn.entmoot.domain.interfaces.kv_store import IKeyValueStore
    from fangorn.heartwood import RequestContext
    from fangorn.heartwood.models import ToolInvocationResult

_DEFAULT_WAIT_S: float = EntmootConfig.model_fields["map_state_wait_s"].default

NO_BROWSER_STATE = (
    "No map state is available: this turn was not sent from a browser with a "
    "map, so what the map shows is unknown. Do not describe the map."
)


class MapStateToolSuite:
    """Serves ``ui.state()`` from the state the browser reported."""

    def __init__(
        self,
        valkey: IKeyValueStore | None,
        *,
        wait_s: float = _DEFAULT_WAIT_S,
    ) -> None:
        """Create the suite.

        Args:
            valkey: Where the API stores reported state. When None the verb is
                refused with an actionable error.
            wait_s: Longest a call waits for the browser
                (``EntmootConfig.map_state_wait_s``).
        """
        self._wait_s = wait_s
        # Read-only: the API makes every write.
        self._service = UIStateService(valkey) if valkey is not None else None

    def bindings(
        self,
    ) -> dict[str, Callable[..., Awaitable[ToolInvocationResult]]]:
        """Tool name -> the method serving it."""
        return {"entmoot-local_GetMapState": self.get_state}

    async def get_state(
        self,
        args: dict[str, Any],
        context: RequestContext,
        execution_id: str | None = None,
    ) -> ToolInvocationResult:
        """Return the latest map state, after the browser applies the turn's actions.

        Args:
            args: ``min_applied`` (UI actions this turn emitted) and optional
                ``wait_seconds``.
            context: Caller's request context (unused: the execution id scopes
                the read to this turn's own browser).
            execution_id: The calling turn.

        Returns:
            ``{"text", "current"}``: the rendered (bounded) ``<map_state>``
            block, and whether the browser confirmed every action and finished
            loading.
        """
        del context
        if self._service is None:
            return err("ui.state() is unavailable: no state store is configured.")
        if not execution_id:
            return err("ui.state() needs a running execution.")
        try:
            min_applied = max(int(args.get("min_applied") or 0), 0)
            wait = float(args.get("wait_seconds", self._wait_s))
        except (TypeError, ValueError):
            return err("`min_applied` must be an int and `wait_seconds` a number.")
        wait = min(max(wait, 0.0), self._wait_s)
        stored, current = await self._service.wait_for(execution_id, min_applied, wait)
        if stored is None:
            return ok({"text": NO_BROWSER_STATE, "current": False})
        as_of = "after your UI actions" if stored.from_browser else "turn start"
        text = render_map_state(stored.state, as_of=as_of)
        if not current:
            text += (
                "\nThe browser has not confirmed all of this turn's UI actions "
                "yet (or data is still loading); this may be out of date."
            )
        return ok({"text": text, "current": current})


__all__ = ["NO_BROWSER_STATE", "MapStateToolSuite"]
