"""The monitor suite: a script declaring and retiring its own alert state.

Pairs with ``infrastructure/sandbox/sdk/alerts.py``. Unlike the script lifecycle
verbs these are NOT denied to saved scripts — a scheduled script declaring its own
monitor state mid-run is the whole point of the model, which is why the suites are
separate rather than one bag of nine verbs.
"""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING, Any

from fangorn.entmoot.application.local_tools.results import err, ok

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from fangorn.entmoot.domain.interfaces.alert_store import AlertStore
    from fangorn.heartwood import RequestContext
    from fangorn.heartwood.models import ToolInvocationResult

MAX_DETAIL_BYTES = 64_000
"""Ceiling on the evidence one declaration may carry. Mirrors the REST route."""


class AlertToolSuite:
    """Serves the monitor-state verbs against the local alert store."""

    def __init__(self, alerts: "AlertStore") -> None:
        """Create the suite.

        Args:
            alerts: Local alert store.
        """
        self._alerts = alerts

    def bindings(
        self,
    ) -> dict[str, "Callable[..., Awaitable[ToolInvocationResult]]"]:
        """Tool name -> the method serving it."""
        return {
            "entmoot-local_SetAlertState": self.set_state,
            "entmoot-local_ClearAlertState": self.clear,
            "entmoot-local_GetAlertState": self.get_state,
        }

    async def set_state(
        self,
        args: dict[str, Any],
        context: "RequestContext",
        execution_id: str | None = None,
    ) -> "ToolInvocationResult":
        """Record a monitor's state, creating it on first declaration."""
        script_id = (args.get("script_id") or "").strip()
        name = (args.get("name") or "").strip()
        if not script_id or not name:
            return err("SetAlertState needs a non-blank `script_id` and `name`.")
        state = args.get("state")
        if state not in ("ok", "alarm"):
            # 'unknown' is the initial value for a monitor whose script has not
            # run; a declaration is always a verdict. Storing it here would drop
            # the monitor off the feed, which filters state='alarm'.
            return err("state must be 'ok' or 'alarm'.")
        details = args.get("details") or {}
        if len(json.dumps(details, default=str).encode()) > MAX_DETAIL_BYTES:
            return err(
                f"details exceeds {MAX_DETAIL_BYTES} bytes — attach a summary "
                "(counts, top rows), not a full result set."
            )
        alert = await self._alerts.declare(
            context.workspace_id,
            script_id,
            name,
            state=state,
            reason=args.get("reason") or "",
            details=details,
            source_dataset_ids=args.get("source_dataset_ids") or [],
            description=args.get("description") or "",
            execution_id=execution_id,
            alert_id=f"alert-{uuid.uuid4()}",
        )
        return ok({
            "id": alert.id,
            "name": alert.name,
            "state": alert.state,
            "reason": alert.reason,
            "state_changed_at": alert.state_changed_at,
        })

    async def clear(
        self, args: dict[str, Any], context: "RequestContext"
    ) -> "ToolInvocationResult":
        """Retire a monitor a script has stopped declaring. Idempotent."""
        script_id = (args.get("script_id") or "").strip()
        name = (args.get("name") or "").strip()
        if not script_id or not name:
            return err("ClearAlert needs a non-blank `script_id` and `name`.")
        await self._alerts.delete_by_name(context.workspace_id, script_id, name)
        return ok({"script_id": script_id, "name": name, "cleared": True})

    async def get_state(
        self, args: dict[str, Any], context: "RequestContext"
    ) -> "ToolInvocationResult":
        """Read a script's stored monitors — the read half of Set/ClearAlertState."""
        script_id = (args.get("script_id") or "").strip()
        if not script_id:
            return err("GetAlertState needs a non-blank `script_id`.")
        name = (args.get("name") or "").strip()
        monitors = await self._alerts.list_for_script(
            context.workspace_id, script_id, name or None
        )
        return ok({
            "script_id": script_id,
            "alerts": [
                {
                    "id": a.id,
                    "name": a.name,
                    "state": a.state,
                    "reason": a.reason,
                    "state_changed_at": a.state_changed_at,
                    "last_run_at": a.last_run_at,
                    "last_execution_id": a.last_execution_id,
                }
                for a in monitors
            ],
            "count": len(monitors),
        })


__all__ = ["MAX_DETAIL_BYTES", "AlertToolSuite"]
