"""The script lifecycle suite: save, read, list, delete, schedule, run.

Pairs with ``infrastructure/sandbox/sdk/scripts.py`` — that module is the SDK face
of these verbs, and both sides read the same table
(``domain/local_tool_suites.SCRIPTS_SUITE``) so a name cannot drift between them.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from opentelemetry import propagate

from fangorn.entmoot.application.job_handoff import (
    JOB_STREAM,
    job_fields,
    stash_auth_token,
)
from fangorn.entmoot.application.lifecycle import ExecutionLifecycle
from fangorn.entmoot.application.local_tools.results import err, ok
from fangorn.entmoot.application.resource_grants import check_script_grant
from fangorn.entmoot.application.script_scheduling import ScriptScheduler, next_run_at
from fangorn.entmoot.domain.local_tool_suites import EXECUTE_WAIT_SECONDS
from fangorn.entmoot.domain.models.script import Script
from fangorn.entmoot.domain.models.script_job import ScriptJobPayload
from fangorn.entmoot.utils import nanoid
from fangorn.heartwood.exceptions import ErrorCode
from fangorn.heartwood.logging import logger

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from fangorn.entmoot.domain.interfaces.script_store import ScriptStore
    from fangorn.heartwood import RequestContext
    from fangorn.heartwood.models import ToolInvocationResult
    from fangorn.warden.client import WardenClient

_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "timed_out"})
"""States a run never leaves. Mirrors ExecutionStatus.is_terminal."""

# How long ``scripts.invoke`` blocks before handing back a non-terminal status.
# Generous because a script legitimately fetches sources and runs SQL, but bounded:
# a caller told "still running, here is the id" can act; one that waits forever
# cannot. The sandbox call has its own timeout above this.
_EXECUTE_WAIT_INTERVAL_S = 2.0
_EXECUTE_WAIT_ATTEMPTS = int(EXECUTE_WAIT_SECONDS / _EXECUTE_WAIT_INTERVAL_S)

# Kept static rather than parsed from the code.
#
# ``scripts`` is deliberately EXCLUDED. A script is durable, scheduled code, and
# there is no recursion guard in the executor: a script that can call
# ``scripts.invoke`` can invoke another script, which can invoke another, and a
# cycle self-DDOSes the worker pool. It could also write/schedule new cron work on
# every run, multiplying load with no human in the loop. Defence in depth: the
# script executor ALSO passes the deny-list to its sandbox, so even a legacy row
# that still carries the scope is refused at the invoker.
DEFAULT_SDK_SCOPES: tuple[str, ...] = (
    "workspace",
    "data",
    "capabilities",
    "analytics",
    "geo",
    "spatial",
    # ``artifacts`` is the post-rename name of the old ``reports`` namespace. A
    # script that authors a document calls ``artifacts.write(...)``, so granting
    # the dead ``reports`` scope would give it a namespace the registry no longer
    # builds AND withhold the one it needs — a NameError at run time, after the
    # script was saved and scheduled. test_sdk_scope_agreement pins it.
    "artifacts",
    # A script declares its own monitor state mid-run, so this is the whole point
    # of the alerts rework — without it every ``alerts.alarm(...)`` in a saved
    # script dies with a NameError at run time, after the script was saved and
    # scheduled. test_sdk_scope_agreement pins it.
    "alerts",
    "tools",
)


def new_script_row(
    *,
    script_id: str,
    workspace_id: str,
    name: str,
    code: str,
    description: str = "",
    params: dict[str, Any] | None = None,
    version: str = "0.0.1",
    sdk_version: str = "",
    source_execution_id: str | None = None,
    provenance: dict[str, Any] | None = None,
) -> Script:
    """Build a script row with the scopes and provenance the SERVER decides.

    The single place a persisted script is constructed. There are two write
    entry points — the SDK verb an agent calls and the REST route the viewport
    calls — and both must agree on the fields a caller has no business choosing:

    * ``sdk_scopes`` is what the sandbox builds the script's namespaces from. A
      caller that omits it stores ``[]``, and the run then dies on
      ``NameError: name 'data' is not defined`` — after the script was saved and
      scheduled. This already happened once via a hand-rolled REST body, and the
      workaround was to make that caller send the list, which fixes one caller
      rather than the hole. Derived here instead, so it cannot be omitted or
      contradicted.
    * ``provenance.sdk_version`` is a claim about which SDK surface the code was
      authored against, used to decide whether a script predates a breaking
      change. Only the platform can honestly answer that, so it is stamped, not
      accepted.

    Re-deriving the scopes on every save also HEALS a stale set: a script stored
    before the ``reports`` -> ``artifacts`` rename picks up the current namespaces
    the next time it is written, instead of carrying a dead scope forever.
    """
    return Script(
        id=script_id,
        workspace_id=workspace_id,
        name=name,
        description=description or name,
        code=code,
        params=params or {},
        sdk_scopes=list(DEFAULT_SDK_SCOPES),
        version=version,
        provenance={
            **(provenance or {}),
            "source_execution_id": source_execution_id,
            "sdk_version": sdk_version,
        },
    )


def _decode_refs(raw: Any) -> list[dict]:
    """Output refs as a list. ``lifecycle.complete`` JSON-encodes them in the hash."""
    if raw is None:
        return []
    if isinstance(raw, list):
        return raw
    try:
        decoded = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return decoded if isinstance(decoded, list) else []


class ScriptToolSuite:
    """Serves the script lifecycle verbs against the local store and job queue."""

    def __init__(
        self,
        scripts: "ScriptStore",
        scheduler: ScriptScheduler,
        *,
        sdk_version: str = "",
        valkey: Any | None = None,
        warden: "WardenClient | None" = None,
    ) -> None:
        """Create the suite.

        Args:
            scripts: Local script store.
            scheduler: Shared scheduler, owning the schedule lifecycle.
            sdk_version: SDK surface stamped into a saved script's provenance.
            valkey: Job queue, for submitting a run and reading its status. When
                None the run verb is refused with an actionable error rather than
                silently doing nothing.
            warden: Answers the per-script grant each verb needs, as the script
                routes ask it. When None every verb that names a script is
                refused.
        """
        self._scripts = scripts
        self._scheduler = scheduler
        self._sdk_version = sdk_version
        self._valkey = valkey
        self._warden = warden

    async def _grant_refusal(
        self, context: "RequestContext", script_id: str, action: str
    ) -> "ToolInvocationResult | None":
        """The refusal when the caller holds no ``action`` grant on the script."""
        if self._warden is None:
            return err(
                "Script grants cannot be checked: no Warden client is configured.",
                ErrorCode.SERVICE_UNAVAILABLE,
            )
        if await check_script_grant(self._warden, context, script_id, action):
            return None
        return err(
            f"No {action} grant for script {script_id}", ErrorCode.PERMISSION_DENIED
        )

    def bindings(
        self,
    ) -> dict[str, "Callable[..., Awaitable[ToolInvocationResult]]"]:
        """Tool name -> the method serving it.

        Keys come from the domain table, so a suite cannot silently stop serving a
        declared verb (``test_every_declared_verb_is_bound`` pins both directions).
        """
        return {
            "entmoot-local_SaveScript": self.save,
            "entmoot-local_GetScript": self.get,
            "entmoot-local_ListScripts": self.list,
            "entmoot-local_DeleteScript": self.delete,
            "entmoot-local_ScheduleScript": self.schedule,
            "entmoot-local_UnscheduleScript": self.unschedule,
            "entmoot-local_ExecuteScript": self.execute,
        }

    async def save(
        self,
        args: dict[str, Any],
        context: "RequestContext",
        execution_id: str | None = None,
    ) -> "ToolInvocationResult":
        """Persist agent-authored code. Does not generate anything."""
        code = args.get("code") or ""
        if not code.strip():
            return err(
                "SaveScript needs non-empty `code`. Author and run the script in "
                "execute_python first, then save the code that worked."
            )
        name = args.get("name") or "Untitled script"
        params = args.get("params") or {}
        script_id = args.get("script_id")
        if not (isinstance(script_id, str) and script_id.strip()):
            # Resolve by NAME before minting a new id. The SDK docstring promises
            # this ("a same-named re-save won't duplicate"), the name index exists
            # for it, and the store port documents it — but the port dropped it, so
            # a follow-up `scripts.write("daily brief", edited)` minted a SECOND row
            # and left the cron on the first. The version
            # the user sees then is not the version that runs, which is the
            # duplicate-card failure this backstop exists to prevent.
            existing_by_name = await self._scripts.get_by_name(
                context.workspace_id, name
            )
            script_id = (
                existing_by_name.id
                if existing_by_name is not None
                else f"script-{uuid.uuid4().hex}"
            )
        if refusal := await self._grant_refusal(context, script_id, "write"):
            return refusal

        existing = await self._scripts.get(context.workspace_id, script_id)
        script = new_script_row(
            script_id=script_id,
            workspace_id=context.workspace_id,
            name=name,
            description=args.get("description") or name,
            code=code,
            params=params,
            sdk_version=self._sdk_version,
            source_execution_id=execution_id,
        )
        await self._scripts.put(script)
        stored = await self._scripts.get(context.workspace_id, script_id) or script
        logger.info(
            f"Saved script '{name}' as {script_id} "
            f"({len(code)} chars, {len(params)} param(s))"
        )
        return ok({
            "id": stored.id,
            "name": stored.name,
            "description": stored.description,
            "params": stored.params,
            "created": existing is None,
        })

    async def get(
        self, args: dict[str, Any], context: "RequestContext"
    ) -> "ToolInvocationResult":
        """Load a saved script's code and params before editing it."""
        script_id = args.get("script_id") or ""
        if refusal := await self._grant_refusal(context, script_id, "read"):
            return refusal
        script = await self._scripts.get(context.workspace_id, script_id)
        if script is None:
            return err(f"Script '{script_id}' not found.")
        return ok({
            "id": script.id,
            "name": script.name,
            "description": script.description,
            "code": script.code,
            "params": script.params,
            "cron_schedule": script.cron_schedule,
            "schedule_enabled": script.schedule_enabled,
            "next_run_at": _iso(next_run_at(script)),
            "last_execution_id": script.last_execution_id,
            "schedule_consecutive_failures": script.schedule_consecutive_failures,
            "schedule_suspended_at": _iso(script.schedule_suspended_at),
            "schedule_suspend_reason": script.schedule_suspend_reason,
        })

    async def list(
        self, args: dict[str, Any], context: "RequestContext"
    ) -> "ToolInvocationResult":
        """List the workspace's scripts, or resolve one by exact name."""
        name = args.get("name")
        if isinstance(name, str) and name.strip():
            match = await self._scripts.get_by_name(context.workspace_id, name.strip())
            rows = [match] if match else []
        else:
            limit = args.get("limit")
            rows = await self._scripts.list(
                [context.workspace_id],
                limit=int(limit) if isinstance(limit, int) else 50,
            )
        return ok({
            "scripts": [
                {
                    "id": s.id,
                    "name": s.name,
                    "description": s.description,
                    "cron_schedule": s.cron_schedule,
                    "schedule_enabled": s.schedule_enabled,
                    "next_run_at": _iso(next_run_at(s)),
                    "last_run_at": s.last_run_at,
                    "last_execution_id": s.last_execution_id,
                    "schedule_consecutive_failures": s.schedule_consecutive_failures,
                    "schedule_suspended_at": _iso(s.schedule_suspended_at),
                    "schedule_suspend_reason": s.schedule_suspend_reason,
                }
                for s in rows
            ],
            "count": len(rows),
        })

    async def delete(
        self, args: dict[str, Any], context: "RequestContext"
    ) -> "ToolInvocationResult":
        """Delete a script (compare-and-swap against its observed updated_at)."""
        script_id = args.get("script_id") or ""
        if refusal := await self._grant_refusal(context, script_id, "write"):
            return refusal
        # CAS the delete against the row's observed updated_at.
        expected_updated_at = await self._scheduler.schedule_cas_token(
            context, script_id
        )
        deleted = await self._scripts.delete(
            context.workspace_id, script_id, expected_updated_at=expected_updated_at
        )
        if not deleted:
            if await self._scripts.get(context.workspace_id, script_id) is not None:
                return err("Script schedule changed concurrently; reload and retry.")
            return err(f"Script '{script_id}' not found.")
        logger.info(f"Deleted script {script_id}")
        return ok({"id": script_id, "deleted": True})

    async def schedule(
        self, args: dict[str, Any], context: "RequestContext"
    ) -> "ToolInvocationResult":
        """Attach or replace a cron schedule (a single compare-and-swap write)."""
        script_id = args.get("script_id") or ""
        if refusal := await self._grant_refusal(context, script_id, "write"):
            return refusal
        cron = args.get("cron_schedule") or ""
        tz = args.get("schedule_timezone") or "UTC"
        await self._scheduler.schedule(
            context, script_id, cron_schedule=cron, schedule_timezone=tz
        )
        script = await self._scripts.get(context.workspace_id, script_id)
        return ok({
            "id": script_id,
            "cron_schedule": cron,
            "schedule_timezone": tz,
            "schedule_enabled": bool(script and script.schedule_enabled),
            "next_run_at": _iso(next_run_at(script)) if script else None,
        })

    async def unschedule(
        self, args: dict[str, Any], context: "RequestContext"
    ) -> "ToolInvocationResult":
        """Turn a script's cron off. Keeps the script."""
        script_id = args.get("script_id") or ""
        if refusal := await self._grant_refusal(context, script_id, "write"):
            return refusal
        await self._scheduler.unschedule(context, script_id)
        return ok({"id": script_id, "schedule_enabled": False})

    async def execute(
        self, args: dict[str, Any], context: "RequestContext"
    ) -> "ToolInvocationResult":
        """Put a saved script on the job stream and wait for it to finish.

        Dispatch and blocking are separate concerns here. The run always happens
        on the worker fleet — enqueue, never inline — which is what lets many
        scripts be queued at once and burned off in parallel. But the *call*
        blocks until the run reaches a terminal status, because that is the
        contract ``scripts.invoke`` advertises to the agent: its docstring
        promises a finished run, and ``ScriptRunResult.ok`` / ``.output_summary``
        are meaningless before then. Pass ``wait_for_completion=False`` to get the
        queued execution id back immediately instead.

        Returning early by default is not a cheap win — it moves the waiting into
        the agent, which then hand-rolls a poll loop and spends its call budget on
        it rather than on the task.
        """
        if self._valkey is None:
            return err(
                "Script execution is unavailable: no job queue is configured.",
                "SERVER_UNREACHABLE",
            )
        script_id = (args.get("script_id") or "").strip()
        if not script_id:
            return err("ExecuteScript needs a `script_id`.")
        if refusal := await self._grant_refusal(context, script_id, "execute"):
            return refusal
        script = await self._scripts.get(context.workspace_id, script_id)
        if script is None:
            return err(f"Script '{script_id}' not found.")

        overrides = args.get("parameter_overrides")
        execution_id = nanoid()
        # Carry the caller's trace across the queue, as every other enqueue site
        # in this service does. Without it the payload's traceparent defaults to
        # "", the worker links no parent, and the run opens a DISCONNECTED root
        # span — so a scheduled-from-chat run cannot be followed back to the turn
        # that launched it. Easy to lose here specifically: this verb used to hop
        # out over HTTP, and that hop was where the context re-established itself.
        #
        # The scheduler tick is a legitimate fresh root and deliberately does not
        # do this; only a caller-initiated run has a parent to inherit.
        carrier: dict[str, str] = {}
        propagate.inject(carrier)
        token_ref, request_context = await stash_auth_token(
            self._valkey, execution_id, context
        )
        payload = ScriptJobPayload(
            execution_id=execution_id,
            script_id=script_id,
            workspace_id=context.workspace_id,
            user_id=context.principal_id,
            request_context=request_context,
            parameter_overrides=overrides if isinstance(overrides, dict) else {},
            traceparent=carrier.get("traceparent", ""),
        )
        await ExecutionLifecycle.create_and_enqueue(
            self._valkey,
            execution_id,
            execution_type="script",
            workspace_id=context.workspace_id,
            user_id=context.principal_id,
            script_id=script_id,
            stream_key=JOB_STREAM,
            job_fields=job_fields(payload, token_ref),
        )
        logger.info(f"Queued script {script_id} as execution {execution_id}")
        wait = args.get("wait_for_completion")
        if wait is False:
            return ok({
                "execution_id": execution_id,
                "script_id": script_id,
                "status": "queued",
            })

        state = await self._await_terminal(execution_id)
        return ok({
            "execution_id": execution_id,
            "script_id": script_id,
            "status": state.get("status", "running"),
            "output_summary": state.get("output_summary"),
            "output_refs": _decode_refs(state.get("output_refs")),
            "error": state.get("error"),
        })

    async def _await_terminal(self, execution_id: str) -> dict[str, Any]:
        """Poll the execution hash until the run is terminal, or the budget ends.

        Reads Valkey directly — the state the worker writes — rather than an HTTP
        status endpoint in another service.

        On timeout it returns the last state seen (status ``running``) instead of
        raising: the run is real and still going, and the caller can poll the
        execution id. Raising would look like a failed script when nothing failed.
        """
        state: dict[str, Any] = {}
        for _ in range(_EXECUTE_WAIT_ATTEMPTS):
            state = await self._valkey.hgetall(f"exec:{execution_id}")
            if (state or {}).get("status") in _TERMINAL_STATUSES:
                return state
            await asyncio.sleep(_EXECUTE_WAIT_INTERVAL_S)
        logger.warning(
            f"Script execution {execution_id} still running after "
            f"{_EXECUTE_WAIT_ATTEMPTS * _EXECUTE_WAIT_INTERVAL_S:.0f}s; "
            "returning non-terminal state"
        )
        return state or {"status": "running"}


def _iso(moment: datetime | None) -> str | None:
    """A tool reply carries datetimes as ISO 8601 strings."""
    return moment.isoformat() if moment else None


__all__ = ["DEFAULT_SDK_SCOPES", "ScriptToolSuite"]
