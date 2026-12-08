"""SDK ``alerts`` namespace — a script declares its own monitoring state.

A monitor is a named thing a script watches ("high-severity-quakes",
"ingest-freshness"). The script is the only thing that holds the rows and
understands them, so it declares the verdict directly:

    alerts.alarm("high-severity-quakes", reason="18 M>6 in 24h", sources=[quakes])
    alerts.ok("high-severity-quakes", reason="nothing above M6")

The judgement is data the script states once; nothing is persisted to re-derive
it, so there is no intermediate evidence dataset and no reaper.

The monitor's identity is INJECTED, never typed by the agent: the executor knows
which script is running and binds its id into this namespace, so the code says
``alerts.alarm("name", ...)`` with no id to transcribe. Two consequences:

* In a saved-script run the bound id is real, so the declaration is recorded and
  the monitoring card + feed update.
* In an interactive/authoring run there is no saved script yet, so the bound id
  is ``None`` and a declaration is a PREVIEW — it validates the shape and shows
  what WOULD be recorded, but writes nothing. That is what lets an author test
  ``alerts.alarm(...)`` in chat without leaving a monitor behind, using the exact
  same code that will run on the schedule.

Maps to (the agent never types this — it uses alerts.*):
    alerts.alarm/ok/set(...) → entmoot-local_SetAlertState → the local alert store
    alerts.clear(...)        → entmoot-local_ClearAlertState → the local alert store
    alerts.get(...)          → entmoot-local_GetAlertState → the local alert store

All three are served IN-PROCESS by ``LocalToolHandler``: alert state lives in
``entmoot.alerts``, so a declaration is a store write (and ``get`` a store read)
rather than a hop out to a roots MCP server and on to xylem. The tool names are resolved from
``domain/local_tool_suites`` via ``tool_for(...)``, not written here, so this module
cannot drift from the handler that serves the call.
"""

from __future__ import annotations

import json
from typing import Any

from fangorn.entmoot.domain.local_tool_suites import tool_for
from fangorn.entmoot.infrastructure.sandbox.sdk._refs import resolve_id
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SandboxNamespace,
    SDKToolInvoker,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.results import AlertStateResult

# Resolved from the one verb table (see sdk/scripts.py for why).
_SET_ALERT_STATE_TOOL = tool_for("alerts.alarm")
_CLEAR_ALERT_STATE_TOOL = tool_for("alerts.clear")
_GET_ALERT_STATE_TOOL = tool_for("alerts.get")

# Ceiling on the inline evidence a declaration carries, mirrored from xylem's
# server-side MAX_DETAIL_BYTES. Evidence rides inline in ``details`` precisely so
# no dataset is persisted to justify a state; that trade only holds while the
# payload stays small. Truncating here turns a would-be 413 into a clean,
# still-useful declaration (a summary, not a full result set) instead of a raised
# error mid-script.
_MAX_DETAIL_BYTES = 64_000


class AlertsNamespace(SandboxNamespace):
    """SDK alerts.* namespace — declare a script's monitoring state.

    Bound at build time to the running script's id (``None`` in an interactive
    run, which makes declarations previews) and its execution id (carried so a
    declaration is linked to the run whose lineage explains it).
    """

    def __init__(
        self,
        invoker: SDKToolInvoker,
        *,
        script_id: str | None = None,
        execution_id: str | None = None,
    ) -> None:
        self._invoker = invoker
        self._script_id = script_id
        self._execution_id = execution_id

    def alarm(
        self,
        name: str,
        *,
        reason: str = "",
        details: dict[str, Any] | None = None,
        sources: "list[Any] | Any | None" = None,
        description: str = "",
    ) -> AlertStateResult:
        """Declare a monitor to be in ALARM — something the user should see.

        Call this from a script when the condition it watches is bad (too many
        severe events, data gone stale, a metric out of range). The monitor turns
        red on the wall and enters the feed of everyone who has not dismissed it
        since it last changed. Repeated alarms across runs notify once, on the
        transition — declaring the same alarm every hour does not re-notify.

        Args:
            name: The monitor's name, stable across runs (e.g.
                "high-severity-quakes"). Same name each run = the same card; a new
                name = a new card. This is how the card is addressed, so keep it
                constant for a given thing watched.
            reason: One line explaining the current state — the headline the card
                shows (e.g. "18 quakes above M6 in the last 24h").
            details: Evidence to justify the state (counts, top rows, computed
                metrics) — rendered in the card's "why?" view. Carried inline, so
                keep it a summary, not a full result set; oversized payloads are
                truncated.
            sources: The dataset handle(s) the judgement was made about — pass the
                WorkspaceObject handles you already hold (not hand-typed ids).
                These are the entry points into the run's lineage for "where did
                that number come from?".
            description: What the monitor watches, for its first creation (shown
                in the UI). Optional on later declarations.

        Returns:
            An ``AlertStateResult`` (``.alarming`` is True). ``.persisted`` is
            False in an interactive run — the declaration previewed, nothing was
            recorded (see the module docstring).
        """
        return self._declare(
            name,
            "alarm",
            reason=reason,
            details=details,
            sources=sources,
            description=description,
        )

    def ok(
        self,
        name: str,
        *,
        reason: str = "",
        details: dict[str, Any] | None = None,
        sources: "list[Any] | Any | None" = None,
        description: str = "",
    ) -> AlertStateResult:
        """Declare a monitor to be OK — checked, and fine.

        The counterpart to :meth:`alarm`. Call it on the healthy path of the same
        check so a monitor that recovers turns green and clears the feed. Declaring
        ``ok`` is distinct from never declaring: a monitor with no declaration is
        "unknown" (the script has not run), which is not the same as "checked and
        fine". Same arguments as :meth:`alarm`.

        Returns:
            An ``AlertStateResult`` (``.alarming`` is False).
        """
        return self._declare(
            name,
            "ok",
            reason=reason,
            details=details,
            sources=sources,
            description=description,
        )

    def set(
        self,
        name: str,
        state: str,
        *,
        reason: str = "",
        details: dict[str, Any] | None = None,
        sources: "list[Any] | Any | None" = None,
        description: str = "",
    ) -> AlertStateResult:
        """Declare a monitor's state from a computed value — ``alarm`` or ``ok``.

        The general form of :meth:`alarm` / :meth:`ok` for when the state is the
        result of a branch you would otherwise write around the call:

            alerts.set("freshness", "alarm" if stale else "ok", reason=msg)

        Prefer the named methods when the branch is literal; use this when the
        state is already a variable.

        Args:
            state: ``"alarm"`` or ``"ok"``. Any other value is rejected — a
                monitor is either something to look at or not.
        """
        if state not in ("alarm", "ok"):
            raise ValueError(
                f"alerts.set state must be 'alarm' or 'ok', got {state!r}. "
                "Use alerts.alarm(...) / alerts.ok(...) for the literal cases."
            )
        return self._declare(
            name,
            state,
            reason=reason,
            details=details,
            sources=sources,
            description=description,
        )

    def clear(self, name: str) -> AlertStateResult:
        """Retire a monitor this script no longer watches.

        Use when a script stops monitoring something (the condition was removed,
        the watched thing went away): the monitor is deleted from the wall and
        everyone's feed. This is distinct from :meth:`ok` — ``ok`` says "checked,
        fine" and keeps the (green) card; ``clear`` removes the card entirely.

        Idempotent — clearing a monitor that was never declared is fine, so a
        script can unconditionally clear on a branch without first checking. Like
        the other verbs, this PREVIEWS in an interactive run with no saved script
        (nothing is deleted) and takes effect once the code runs as a saved
        script.

        Args:
            name: The monitor's name, as this script declared it.

        Returns:
            An ``AlertStateResult`` marking the monitor cleared (``state`` is
            None). ``.persisted`` is False in an interactive preview.
        """
        if not name or not name.strip():
            raise ValueError("alerts monitor name is required and cannot be empty.")
        if not self._script_id:
            return AlertStateResult(
                name=name, state=None, script_id=None, persisted=False
            )
        result = self._invoker.invoke(
            _CLEAR_ALERT_STATE_TOOL,
            {"script_id": self._script_id, "name": name},
        )
        data = result if isinstance(result, dict) else {}
        return AlertStateResult.model_validate({
            "name": name,
            "state": None,
            **data,
            "persisted": True,
        })

    def get(
        self, name: str | None = None, *, script: "Any | None" = None
    ) -> list[AlertStateResult]:
        """Read the stored state of a script's monitors — what is alarming now.

        Declaring is write-only; this is the read. Use it to check a scheduled
        script's monitors (``state``, ``reason``, ``last_run_at``) instead of
        inferring health from its runs.

        Args:
            name: One monitor's name; omit for all of the script's monitors.
            script: A script handle or id. Defaults to the script this code runs
                as; required in an interactive run, which has none bound.

        Returns:
            The matching ``AlertStateResult`` list (empty when nothing declared).

        Raises:
            ValueError: If no script is bound and none was passed.
        """
        script_id = (
            resolve_id(
                script,
                prefix="`script` must be a script handle (or its id).",
                suffix="Pass the handle from scripts.write / scripts.get.",
            )
            if script is not None
            else self._script_id
        )
        if not script_id:
            raise ValueError(
                "alerts.get needs a script: pass script=<handle or id> "
                "(an interactive run has no saved script bound)."
            )
        arguments: dict[str, Any] = {"script_id": script_id}
        if name:
            arguments["name"] = name
        result = self._invoker.invoke(_GET_ALERT_STATE_TOOL, arguments)
        rows = result.get("alerts", []) if isinstance(result, dict) else []
        return [
            AlertStateResult.model_validate({**row, "script_id": script_id})
            for row in rows
        ]

    def _declare(
        self,
        name: str,
        state: str,
        *,
        reason: str,
        details: dict[str, Any] | None,
        sources: "list[Any] | Any | None",
        description: str,
    ) -> AlertStateResult:
        """Shared path for alarm/ok/set — build the payload, declare or preview."""
        if not name or not name.strip():
            raise ValueError("alerts monitor name is required and cannot be empty.")

        source_ids = self._resolve_sources(sources)
        payload_details = self._bounded_details(details or {})

        # No bound script id => interactive/authoring run with no saved script to
        # attach the monitor to. Return a preview instead of calling the tool: the
        # author sees the exact shape that WILL be recorded once the code runs as a
        # saved script, and nothing is persisted from a test run.
        if not self._script_id:
            return AlertStateResult(
                name=name,
                state=state,
                reason=reason,
                script_id=None,
                persisted=False,
            )

        arguments: dict[str, Any] = {
            "script_id": self._script_id,
            "name": name,
            "state": state,
            "reason": reason,
            "details": payload_details,
            "source_dataset_ids": source_ids,
        }
        if description:
            arguments["description"] = description
        if self._execution_id:
            arguments["execution_id"] = self._execution_id

        result = self._invoker.invoke(_SET_ALERT_STATE_TOOL, arguments)
        data = result if isinstance(result, dict) else {}
        # The stored monitor read back — typed so the agent's ``.alarming`` /
        # ``.reason`` work and a near-miss self-heals via the base hint.
        return AlertStateResult.model_validate({**data, "persisted": True})

    def _resolve_sources(self, sources: "list[Any] | Any | None") -> list[str]:
        """Extract dataset id strings from the handle(s) the script is holding.

        Accepts a single handle or a list; pulls each ``.id`` via the shared
        resolver so the agent passes the objects it holds, never a transcribed
        id. ``None`` yields an empty list — sources are optional context, not
        required to declare a state.
        """
        if sources is None:
            return []
        items = sources if isinstance(sources, list) else [sources]
        return [
            resolve_id(
                s,
                prefix="Each item in `sources` must be a dataset handle (or its id).",
                suffix="Pass the handle you got back from data.sources.* / "
                "analytics.sql, e.g. alerts.alarm(name, sources=[my_dataset]).",
            )
            for s in items
        ]

    @staticmethod
    def _bounded_details(details: dict[str, Any]) -> dict[str, Any]:
        """Keep inline evidence within the byte budget the server enforces.

        Measured as serialized JSON because that is what gets stored and what the
        server's 413 checks. An oversized payload is replaced by a marker rather
        than raising: a monitor with a truncated ``details`` is far better than a
        script that crashes trying to attach one, and the reason line still tells
        the story.
        """
        try:
            encoded = json.dumps(details).encode()
        except (TypeError, ValueError):
            return {
                "_truncated": "details were not JSON-serializable; attach counts "
                "or top rows, not raw objects"
            }
        if len(encoded) <= _MAX_DETAIL_BYTES:
            return details
        return {
            "_truncated": (
                f"details exceeded {_MAX_DETAIL_BYTES} bytes and were dropped — "
                "attach a summary (counts, top rows), not a full result set"
            )
        }
