"""SDK ``scripts`` namespace — save, run, and schedule reusable code.

A script is just the Python you already write in ``execute_python``, saved so it
can run again — later, on a schedule, or on fresh data. The verbs form a
lifecycle:

  scripts.check(code, params=)     → static pre-flight: parses? params resolved? (no run)
  scripts.write(name, code, ...)   → persist authored code as a runnable script
  scripts.get(script)              → load saved code/params before editing
  scripts.invoke(script, ...)      → run a saved script now (verify / on demand)
  scripts.schedule(script, cron)   → attach a cron for unattended runs
  scripts.unschedule(script)       → turn the cron OFF (script itself is kept)

None of them generate code — YOU author it (grounded in the SDK calls you already
verified), and these verbs only check / persist / run / schedule it. This is the
sibling of ``artifacts.*`` (the document author-then-persist lifecycle): the
agent authors, thin no-LLM verbs persist. ``check`` is a cheap, side-effect-free
static gate (``ast.parse`` + ``$param`` scan) run locally before you commit —
scripts are executable code, so a parse gate is worth a distinct verb; documents
validate inline on ``artifacts.write``.

Maps to (agent never types these — it uses scripts.*):
    scripts.check(...)     → local only (ast.parse + $params scan; no tool call)
    scripts.list()         → entmoot-local_ListScripts
    scripts.get(...)       → entmoot-local_GetScript
    scripts.write(...)     → entmoot-local_SaveScript
    scripts.invoke(...)    → entmoot-local_ExecuteScript
    scripts.schedule(...)  → entmoot-local_ScheduleScript
    scripts.unschedule(...) → entmoot-local_UnscheduleScript

Every one of those except ``invoke`` is served IN-PROCESS by
``LocalToolHandler``: the script row lives in ``entmoot.scripts``, so these are
store reads and writes rather than hops out to a roots MCP server and on to
xylem. ``invoke`` is the exception by design — running a script is a job
submission onto the Valkey stream, so the worker fleet picks it up rather than
the calling process running it inline.

The tool names are not written here: they are resolved from
``domain/local_tool_suites`` via ``tool_for("scripts.write")`` and friends, so this
module and the handler that serves the call cannot drift apart.
"""

from __future__ import annotations

import ast
from typing import Any

from pydantic import ValidationError

from fangorn.entmoot.domain.local_tool_suites import EXECUTE_INVOKE_TIMEOUT, tool_for
from fangorn.entmoot.domain.script_parameters import (
    referenced_parameter_names,
    substitute_parameters,
)
from fangorn.entmoot.infrastructure.sandbox.sdk._refs import resolve_id
from fangorn.entmoot.infrastructure.sandbox.sdk.invoker import (
    SandboxNamespace,
    SDKToolInvoker,
)
from fangorn.entmoot.infrastructure.sandbox.sdk.results import (
    ScheduleResult,
    ScriptCheckResult,
    ScriptRef,
    ScriptRunResult,
)

# Resolved from the one verb table, so this module and the handler that serves
# these calls cannot drift apart. A typo raises at import, not inside a saved
# script on a cron.
_SAVE_SCRIPT_TOOL = tool_for("scripts.write")
_EXECUTE_TOOL = tool_for("scripts.invoke")
_SCHEDULE_TOOL = tool_for("scripts.schedule")
_UNSCHEDULE_TOOL = tool_for("scripts.unschedule")
_LIST_TOOL = tool_for("scripts.list")
_GET_TOOL = tool_for("scripts.get")


def _extract_id(script: Any) -> str:
    """Pull a script id from a handle, ref dict, or bare id string.

    ``scripts.write`` returns the saved-script handle; ``invoke``/``schedule``
    take that handle back. Accept the object the agent is holding — a handle
    with ``.id``, a ref dict with ``["id"]``, or a bare id string — so the agent
    never hand-transcribes an id. Thin wrapper over the shared ``resolve_id``
    (same resolution as ``artifacts._extract_id``, only the guidance differs).
    """
    return resolve_id(
        script,
        prefix="Pass the script handle you got back from scripts.write (or its id).",
    )


class ScriptsNamespace(SandboxNamespace):
    """SDK scripts.* namespace — persist, run, and schedule authored code."""

    def __init__(self, invoker: SDKToolInvoker) -> None:
        self._invoker = invoker

    def check(
        self,
        code: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> ScriptCheckResult:
        """Pre-flight a script WITHOUT running it — cheap, zero side effects.

        Static checks only (no execution, nothing persisted): the body parses as
        Python, and every ``$params.<name>`` it references has a value in
        ``params``. Use it as a fast gate before ``scripts.write`` — it catches
        syntax slips and missing params instantly. It does NOT run the code, so it
        can't catch runtime/logic errors (a bad column, an empty result); for that
        you still ``scripts.invoke`` the saved script. Think ``s3 cp --dryrun``'s
        cheaper cousin: structure now, real run next.

        NOT a true dry run. ``scripts.invoke`` is a LITERAL run: it executes
        against live sources and persists whatever datasets the code writes. So
        "does this script actually work?" still costs real side effects — there is
        no ephemeral workspace, no rollback, no no-op mode. This static gate makes
        the authoring loop cheaper, not side-effect-free.

        Args:
            code: The script source you're about to ``scripts.write``.
            params: The ``params`` you'll save with it (defaults for
                ``$params.<name>``).

        Returns:
            A ``ScriptCheckResult`` with ``.ok`` / ``.errors`` / ``.warnings``.
            Fix everything in ``errors`` before ``scripts.write``; ``warnings``
            are advisory.
        """
        params = params or {}
        errors: list[str] = []
        warnings: list[str] = []

        if not code or not code.strip():
            return ScriptCheckResult(ok=False, errors=["code is empty"], warnings=[])

        # Every $params.<name> used must have a provided value; flag unused
        # provided params as a warning (likely a typo in the body or the dict).
        referenced = referenced_parameter_names(code)
        missing = sorted(referenced - set(params))
        if missing:
            errors.append(
                f"code references $params.{{{', '.join(missing)}}} not in params — "
                f"add them to params or fix the name(s)."
            )
        unused = sorted(set(params) - referenced)
        if unused:
            warnings.append(
                f"params {unused} are never referenced as $params.<name> in the code."
            )

        # Parse as Python. Substitute each $params.<name> with a placeholder
        # lookup first — the raw ``$`` is not valid Python, and this mirrors what
        # the executor does at run time, so a body that parses here parses there.
        try:
            substituted = substitute_parameters(code, params)
            ast.parse(substituted)
        except ValueError as e:
            errors.append(str(e))
        except SyntaxError as e:
            errors.append(f"SyntaxError: {e.msg} (line {e.lineno})")

        return ScriptCheckResult(ok=not errors, errors=errors, warnings=warnings)

    def list(self, *, name: str | None = None) -> list[ScriptRef]:
        """List the scripts already saved in this workspace.

        Use this to FIND a script you (or an earlier turn) already saved before
        you ``invoke``/``schedule``/edit it — do NOT re-``write`` a script that
        exists, or you create a duplicate. Match on ``name`` to get its ``id``,
        then pass that id to ``scripts.invoke`` / ``scripts.schedule``.

        Args:
            name: Optional case-insensitive exact-name filter. Omit to list all.

        Returns:
            A list of ``ScriptRef`` handles (``.id`` / ``.name`` /
            ``.cron_schedule`` / ``.schedule_enabled`` / ``.next_run_at``),
            newest-run first. Empty when the workspace has no scripts (or none
            match ``name``). Pass a handle straight to ``scripts.invoke`` /
            ``scripts.schedule``.

        When reporting WHEN a script next runs, read ``.next_run_at`` — the
        server computed it from the cron in the script's own timezone. Do not
        work it out from ``.cron_schedule`` yourself: that is how weekday-only
        and timezone schedules get reported wrong, and it disagrees with the time
        the user sees in the viewport for the same script.
        """
        result = self._invoker.invoke(_LIST_TOOL, {})
        # ALWAYS a list of dicts. `.get("scripts", [])` returns whatever sits
        # under the key, so a null or scalar payload used to escape as-is and the
        # agent's `for s in scripts:` / `len(scripts)` blew up one frame later —
        # a return-shape mismatch, the most reliable source of agent thrash. The
        # degenerate answer to "which scripts exist" is "none", never None.
        raw = result.get("scripts") if isinstance(result, dict) else None
        rows = [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []
        if name is not None:
            wanted = name.strip().casefold()
            rows = [
                r for r in rows if str(r.get("name", "")).strip().casefold() == wanted
            ]
        # Typed handles, not raw dicts — symmetric with every other scripts.*
        # verb. A raw dict dead-ends a near-miss key (`row["schedule"]` ->
        # bare KeyError); ScriptRef names the field the agent meant
        # ("Did you mean: cron_schedule, schedule_enabled?") and can be passed
        # straight back to invoke/schedule. A row missing `id` is dropped rather
        # than raising: the answer to "which scripts exist" degrades to fewer
        # rows, never to an exception mid-listing.
        refs: list[ScriptRef] = []
        for row in rows:
            try:
                refs.append(ScriptRef.model_validate(row))
            except ValidationError:
                continue
        return refs

    def get(self, script: Any) -> ScriptRef:
        """Load one saved script, including code and parameter defaults.

        Use this after ``scripts.list(name=...)`` and before changing a script.
        The returned handle can be passed directly to ``scripts.update``,
        ``scripts.invoke``, or ``scripts.schedule``.
        """
        result = self._invoker.invoke(
            _GET_TOOL,
            {"script_id": _extract_id(script)},
        )
        return ScriptRef.model_validate(result if isinstance(result, dict) else {})

    def write(
        self,
        name: str,
        code: str,
        *,
        params: dict[str, Any] | None = None,
        description: str = "",
    ) -> ScriptRef:
        """Persist code YOU authored as a reusable, runnable script.

        This only STORES the code — it does not run or generate anything. Author
        and run the code in ``execute_python`` until it works, then save the code
        that worked. Lift the few things that should vary per run into ``params``
        and reference them in the code as ``$params.<name>`` (e.g.
        ``where=f"hoursOld <= {$params.hours}"``); pin concrete dataset ids/versions
        rather than relying on "latest".

        After writing, ALWAYS ``scripts.invoke`` the saved script once to confirm
        the persisted version runs end-to-end before you ``scripts.schedule`` it.

        Editing a script that already exists? Keep its HANDLE and ``scripts.
        update(handle, ...)`` — that edits in place, keeping the id/schedule/run
        history. If you saved it earlier this conversation, the handle is still
        bound (session variables persist across turns), so
        ``mon = scripts.write("watch", code)`` then later
        ``scripts.update(mon, "watch", new_code)`` edits the same script even
        after a rename. As a backstop the server also treats a ``write`` whose
        NAME matches an existing script as an update of that script, so a
        same-named re-save won't duplicate. Distinct names = distinct scripts, so
        authoring several scripts in one session Just Works — give each its own
        name.

        Args:
            name: Short human-readable name for the script.
            code: The complete Python source. Uses the same SDK namespaces as
                ``execute_python``. Reference parameters as ``$params.<name>``.
            params: Default parameter values keyed by name (substituted for
                ``$params.<name>``; overridable per run via ``scripts.invoke``).
            description: What the script does (shown in the UI/catalogue).

        Returns:
            A ``ScriptRef`` handle for the saved script (``.id`` / ``.name`` /
            ``.schedule_enabled``) — bind it to a variable and pass it straight to
            ``scripts.invoke`` / ``scripts.schedule`` / ``scripts.update``.
        """
        arguments: dict[str, Any] = {"name": name, "code": code}
        if description:
            arguments["description"] = description
        if params:
            arguments["params"] = params
        result = self._invoker.invoke(_SAVE_SCRIPT_TOOL, arguments)
        # SaveScript returns the flat script row as a dict; wrap it in a typed
        # handle so the agent's ``saved.name`` / ``saved.id`` works and a near
        # miss self-heals — a raw dict here caused an AttributeError → re-save →
        # duplicate on live traces.
        data = result if isinstance(result, dict) else {}
        return ScriptRef.model_validate(data)

    def update(
        self,
        script: Any,
        name: str,
        code: str,
        *,
        params: dict[str, Any] | None = None,
        description: str = "",
    ) -> ScriptRef:
        """Edit a script that already exists, keeping its id.

        Use this — not ``scripts.write`` — whenever the script is already saved:
        changing its code, fixing a bug, adding a column. ``write`` always mints a
        NEW id, so re-writing an existing script leaves the user with two rows of
        the same name in their viewport and a schedule still attached to the old
        one. Editing in place keeps the id, the schedule and the run history
        intact.

        Args:
            script: The handle from ``scripts.write``/``scripts.list``, or its id.
            name: The script's name (unchanged, or a rename).
            code: The complete new source — this REPLACES the stored code.
            params: New parameter defaults. Omit to leave the saved ones as-is.
            description: What the script does.

        Returns:
            A ``ScriptRef`` for the same id, now carrying the updated content.
        """
        arguments: dict[str, Any] = {
            "script_id": _extract_id(script),
            "name": name,
            "code": code,
        }
        if description:
            arguments["description"] = description
        if params is not None:
            arguments["params"] = params
        result = self._invoker.invoke(_SAVE_SCRIPT_TOOL, arguments)
        return ScriptRef.model_validate(result if isinstance(result, dict) else {})

    def invoke(
        self,
        script: Any,
        *,
        params: dict[str, Any] | None = None,
        wait: bool = True,
    ) -> ScriptRunResult:
        """Run a saved script now — the dry-run before you schedule it.

        Runs the persisted script end-to-end and (by default) blocks until it
        finishes, returning the final status and the datasets it produced. Use
        this to verify a script you just wrote actually runs as a unit before
        trusting it to a cron; re-run with different ``params`` for on-demand
        runs on fresh inputs.

        Args:
            script: The handle from ``scripts.write`` (or its id).
            params: Per-run overrides for the script's parameters. Omit to use
                the defaults saved with the script.
            wait: Block until the run completes (default). False submits and
                returns immediately with an execution id to poll.

        Returns:
            A ``ScriptRunResult``. Read ``.output_summary`` for what the script
            PRINTED — that is the run's answer, so there is no need to re-query
            the output dataset to recover a value it already reported. Check
            ``.ok`` / ``.failed``; on failure
            ``.error`` carries the real traceback. For a successful run,
            ``.output`` is the dataset ref it produced (the most-relevant one)
            and ``.outputs`` is the full list — read those directly instead of
            parsing what the run made out of ``.output_summary``.
        """
        arguments: dict[str, Any] = {
            "script_id": _extract_id(script),
            "wait_for_completion": wait,
        }
        if params:
            arguments["parameter_overrides"] = params
        # Ask the bridge for MORE time than the handler will wait, or its timeout
        # fires first, cancels the coroutine, and discards the execution id.
        result = self._invoker.invoke(
            _EXECUTE_TOOL, arguments, timeout=EXECUTE_INVOKE_TIMEOUT
        )
        return ScriptRunResult.model_validate(result)

    def schedule(
        self,
        script: Any,
        cron: str,
        *,
        timezone: str = "UTC",
    ) -> ScheduleResult:
        """Attach a cron schedule to a saved script for unattended runs.

        Only schedule a script you have already ``scripts.invoke``d
        successfully — a schedule is a promise it runs unattended, so earn it
        with a green dry-run first.

        Args:
            script: The handle from ``scripts.write`` (or its id).
            cron: 5-field cron expression (e.g. ``"0 6 * * 1"`` = Mon 06:00).
            timezone: IANA timezone for the schedule (default "UTC").

        Returns:
            A ``ScheduleResult`` — ``.cron`` / ``.timezone`` / ``.enabled`` read
            straight off the confirmed schedule.
        """
        result = self._invoker.invoke(
            _SCHEDULE_TOOL,
            {
                "script_id": _extract_id(script),
                "cron_schedule": cron,
                "schedule_timezone": timezone,
            },
        )
        return ScheduleResult.model_validate(result)

    def unschedule(self, script: Any) -> ScheduleResult:
        """Turn a script's schedule OFF so it stops running automatically.

        Use this when asked to stop / pause / disable / cancel a recurring run.
        The script is KEPT — it can still be ``invoke``d on demand and
        ``schedule``d again later. To remove the script entirely, delete it
        instead. Idempotent: unscheduling an unscheduled script is fine.

        Args:
            script: The handle from ``scripts.write`` (or its id).

        Returns:
            A ``ScheduleResult`` with ``.enabled`` False.
        """
        result = self._invoker.invoke(
            _UNSCHEDULE_TOOL, {"script_id": _extract_id(script)}
        )
        return ScheduleResult.model_validate(result)
