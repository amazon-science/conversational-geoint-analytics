"""Typed, chainable result handles for status/confirmation-shaped verbs.

``WorkspaceObject`` already turns every *dataset-shaped* tool result into a typed
handle (so the agent never indexes ``result["id"]``) — that covers ``artifacts``
saves and ``analytics`` results, which ARE workspace objects. But the ``scripts``
lifecycle and the ``*.check`` pre-flights also return *status/confirmation-shaped*
results — a run's outcome, a schedule confirmation, a static validation — and
those were still raw dicts, so the agent was back to ``result["status"]`` /
``result["ok"]`` string-indexing, the exact hallucination surface the handle
model exists to remove.

These are the same idea for those returns: typed attribute access (``run.ok``,
``sched.cron``, ``chk.errors``), a compact ``repr`` that states the outcome in
one line instead of dumping every field into context, and dict-habit self-heal
(``run["status"]`` / ``run.get(...)`` / ``"status" in run`` all work) so an
agent reaching for the old dict shape lands on the field rather than raising.
"""

from __future__ import annotations

import difflib
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from fangorn.entmoot.domain.models.build import BuildCompleted, BuildFailed, BuildResult
from fangorn.entmoot.infrastructure.sandbox.sdk.notices import notice_suffix

_BUILD_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})

# difflib tuning for one error message, deliberately NOT config: there is no
# environment in which a different number of spelling guesses is the right
# answer, and the reader of this module is the only one who ever cares.
_MAX_SUGGESTIONS = 3
_SUGGESTION_CUTOFF = 0.6


def _suggest_fields(name: str, fields: list[str]) -> list[str]:
    """Name the field the caller probably meant, for a wrong attribute guess.

    ``difflib`` alone handles misspellings but misses the commonest real shape:
    the caller reaches for the natural word and the field extends it (``.cron``
    for ``cron_schedule``). A containment pass covers that whole class without
    per-guess aliases.

    Args:
        name: The attribute that was not found.
        fields: The object's real public field names.

    Returns:
        Up to three candidates, closest first; empty when nothing plausibly
        matches (the caller still prints the full field list).
    """
    close = difflib.get_close_matches(
        name, fields, n=_MAX_SUGGESTIONS, cutoff=_SUGGESTION_CUTOFF
    )
    if close:
        return close
    lowered = name.lower()
    return [f for f in fields if lowered in f.lower() or f.lower() in lowered][
        :_MAX_SUGGESTIONS
    ]


def _final_error_line(error: str | None) -> str:
    """The last non-empty line of an error — ``XError: ...`` for a traceback.

    A Python traceback opens with ``Traceback (most recent call last):``, which
    names nothing; the exception is its final line.
    """
    lines = [ln.strip() for ln in (error or "").splitlines() if ln.strip()]
    return lines[-1][:300] if lines else "(no error text)"


class SDKResult(BaseModel):
    """Base for typed, forgiving status/confirmation results.

    Mirrors the ergonomics of :class:`WorkspaceObject` for non-dataset returns:
    ``extra="allow"`` so a field the tool adds later still round-trips, dict-style
    access so the agent's ``result["x"]`` habit self-heals into the typed field,
    and — for a genuinely wrong attribute guess — ONE general ``__getattr__``
    handler that names the real fields (and the likely-meant one) instead of a
    bare ``AttributeError``. Same self-heal the dataset handle uses, so a
    dead-ended turn becomes a one-turn recovery for any result field without a
    per-guess accessor.
    """

    model_config = ConfigDict(extra="allow")

    def __getitem__(self, key: str) -> Any:
        try:
            return getattr(self, key)
        except AttributeError as exc:
            raise KeyError(key) from exc

    def get(self, key: str, default: Any = None) -> Any:
        """Dict-style accessor over the result's fields."""
        return getattr(self, key, default)

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and hasattr(self, key)

    def __getattr__(self, name: str) -> Any:
        # Runs only after normal lookup fails, so real fields/properties never
        # reach here. Delegate to Pydantic first (private attrs, extra="allow"
        # fields); only a true miss falls through to the hint.
        try:
            return super().__getattr__(name)
        except AttributeError:
            pass
        if name.startswith("_"):
            raise AttributeError(name)
        raise AttributeError(self._attribute_hint(name))

    def _summary(self) -> str:
        """The one-line outcome; subclasses override. Notices are added by repr."""
        return BaseModel.__repr__(self)

    def __repr__(self) -> str:
        # Every result's repr is what the agent reads back, so attached notices
        # (a replayed call, a cap) ride on a second line here rather than being
        # re-implemented per subclass — see ``sdk/notices.py``.
        return self._summary() + notice_suffix(self)

    def __str__(self) -> str:
        return self.__repr__()

    def _public_field_names(self) -> list[str]:
        names = set(type(self).model_fields)
        if self.model_extra:
            names.update(self.model_extra)
        # Include @property accessors (e.g. ScriptRunResult.ok) — they're real
        # attributes the agent may reach for.
        names.update(
            n
            for n in dir(type(self))
            if isinstance(getattr(type(self), n, None), property)
        )
        return sorted(names)

    def _attribute_hint(self, name: str) -> str:
        fields = self._public_field_names()
        close = _suggest_fields(name, fields)
        msg = f"'{type(self).__name__}' has no attribute '{name}'."
        if close:
            msg += f" Did you mean: {', '.join(close)}?"
        msg += f" Available: {', '.join(fields)}."
        return msg


class ScriptRef(SDKResult):
    """Handle for a saved script — what ``scripts.write`` returns.

    A typed handle (``.id`` / ``.name`` / ``.schedule_enabled``) rather than a
    raw dict, so the agent's ``saved.name`` / ``saved.id`` reads work and a near
    miss self-heals via the base hint instead of ``'dict' object has no
    attribute ...`` (which, on live traces, made the agent think the save failed
    and re-save — persisting a DUPLICATE). Pass it straight back to
    ``scripts.invoke`` / ``scripts.schedule`` (``_extract_id`` accepts the
    handle).
    """

    id: str
    name: str | None = None
    description: str | None = None
    code: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    sdk_scopes: list[str] = Field(default_factory=list)
    schedule_enabled: bool = False
    cron_schedule: str | None = None
    # Server-computed (croniter, in the script's timezone) — carried so the agent
    # can REPORT the next fire time instead of deriving it from the cron. Given
    # only the cron it does the arithmetic itself and gets weekday-vs-weekend and
    # timezone cases wrong confidently, while also disagreeing with the number the
    # viewport shows for the same script.
    next_run_at: str | None = None

    def _summary(self) -> str:
        # Lead with the server's next fire time, not the raw cron (see
        # ``next_run_at`` above): the repr is what the agent reads back.
        if self.schedule_enabled and self.next_run_at:
            sched = f" next_run={self.next_run_at}"
        elif self.schedule_enabled:
            sched = f" scheduled={self.cron_schedule!r}"
        else:
            sched = " unscheduled"
        # The repr is prime real estate: the agent reads it right after saving,
        # exactly when it's deciding what to do next. Name the two follow-ups so
        # it edits THIS script (not a duplicate — the orphan footgun) and doesn't
        # forget the dry-run: an edit is scripts.update(<this handle>), and a
        # saved-but-unscheduled script still needs scripts.invoke to verify before
        # scripts.schedule. Keep the handle in a variable to pass it back.
        return (
            f"<Script {self.id} {self.name!r}{sched} — edit: "
            "scripts.update(this); verify: scripts.invoke>"
        )


class ScriptCheckResult(SDKResult):
    """Result of ``scripts.check`` — a static, side-effect-free pre-flight.

    ``ok`` is the gate: fix everything in ``errors`` before ``scripts.write``;
    ``warnings`` are advisory. Nothing ran, so this can't catch runtime errors.
    """

    ok: bool
    errors: list[str] = []
    warnings: list[str] = []

    def _summary(self) -> str:
        if self.ok:
            w = f" ({len(self.warnings)} warning(s))" if self.warnings else ""
            return f"<ScriptCheck ok{w}>"
        return f"<ScriptCheck FAILED: {len(self.errors)} error(s): {'; '.join(self.errors)}>"


class ScriptRunResult(SDKResult):
    """Result of ``scripts.invoke`` — a script run's outcome.

    ``ok`` (ran to completion) and ``failed`` are the outcome gates; on failure
    ``error`` carries the real traceback so you can fix the code and re-save.

    ``output_summary`` is what the script PRINTED (its stdout). Read it to report
    the run's answer — do NOT re-query the output dataset to recover a number the
    script already printed, which is wasted work on a result you are holding.

    To act on what the run PRODUCED, read the dataset refs directly rather than
    re-hunting them from the summary:

    * ``.outputs`` → the list of produced dataset refs (``[{"id": ...}, ...]``).
    * ``.output`` → the single most-relevant produced ref (the last one), or
      ``None`` when the run produced no datasets.

    Each ref is a compact dict (``id`` plus ``title``/``name`` when known); pass
    its ``["id"]`` on to the data SDK to work with the dataset.
    """

    execution_id: str | None = None
    script_id: str | None = None
    status: str | None = None
    output_summary: str | None = None
    output_refs: list[dict] = []
    error: str | None = None

    @field_validator("output_refs", mode="before")
    @classmethod
    def _none_refs_to_empty(cls, v: Any) -> Any:
        # A run that registered no output sends ``output_refs: null`` (the status
        # endpoint's ``list[dict] | None``). The field is a non-optional list, so
        # an explicit None would fail validation — coerce it to [] so
        # ``scripts.invoke`` never raises on a no-output run and ``.output``
        # returns None cleanly.
        return [] if v is None else v

    @property
    def ok(self) -> bool:
        """True only when the run completed successfully."""
        return self.status == "completed"

    @property
    def failed(self) -> bool:
        """True when the run reached a terminal failure."""
        return self.status == "failed"

    @property
    def outputs(self) -> list[dict]:
        """The datasets this run produced, in creation order (may be empty)."""
        return self.output_refs

    @property
    def output(self) -> dict | None:
        """The single most-relevant produced dataset ref, or None.

        The last ref the run persisted — mirrors the executor's ``output_ref``.
        """
        return self.output_refs[-1] if self.output_refs else None

    def _summary(self) -> str:
        sid = self.script_id or self.execution_id or "?"
        if self.failed:
            head = _final_error_line(self.error)
            return f"<ScriptRun {sid} FAILED: {head}>"
        return f"<ScriptRun {sid} status={self.status}>"


class AlertStateResult(SDKResult):
    """Result of ``alerts.alarm`` / ``alerts.ok`` / ``alerts.get`` — a monitor's state.

    The script declares what it found; this is the stored monitor read back. Its
    ``state`` / ``reason`` are what the monitoring card shows and what the feed is
    derived from, so branch on ``.alarming`` rather than re-checking the data.

    ``alerts.get`` returns a list of these read from the store (always
    ``persisted=True``).

    ``persisted`` is False in a chat/authoring run: there is no saved script yet,
    so the declaration is a PREVIEW — the call validates the shape and shows what
    WOULD be recorded, but writes nothing (an interactive test can't leave a
    monitor behind). It flips True the moment the code runs as a saved script.
    """

    id: str | None = None
    name: str | None = None
    script_id: str | None = None
    state: str | None = None
    reason: str | None = None
    persisted: bool = True

    @property
    def alarming(self) -> bool:
        """True when the declared state is alarm."""
        return self.state == "alarm"

    def _summary(self) -> str:
        if not self.persisted:
            # The agent reads this back in the notebook, so tell it not just that
            # nothing persisted but the exact next step to make the monitor real
            # — otherwise it either thinks the call failed, or claims a live
            # monitor exists when it doesn't (the preview-vs-persist trap).
            return (
                f"<AlertState {self.name!r} state={self.state} — PREVIEW, NOT "
                "saved: this only shows what WOULD record. To make it a live "
                "monitor, save this code with scripts.write and schedule it.>"
            )
        return f"<AlertState {self.name!r} state={self.state} — recorded>"


class ScheduleResult(SDKResult):
    """Result of ``scripts.schedule`` / ``scripts.unschedule``.

    The fields are the schedule the server stored, under the names the
    ScheduleScript and UnscheduleScript tools reply with. ``cron`` /
    ``timezone`` / ``enabled`` / ``script_id`` read them without the
    ``schedule_`` prefix. ``next_run_at`` is computed by the server in the
    script's timezone: report it rather than deriving a time from ``cron``,
    which gets weekday-only and non-UTC schedules wrong.
    """

    id: str | None = None
    cron_schedule: str | None = None
    schedule_timezone: str | None = None
    schedule_enabled: bool = False
    next_run_at: str | None = None

    @property
    def script_id(self) -> str | None:
        """The scheduled script's id."""
        return self.id

    @property
    def cron(self) -> str | None:
        """The confirmed cron expression."""
        return self.cron_schedule

    @property
    def timezone(self) -> str | None:
        """The confirmed schedule timezone."""
        return self.schedule_timezone

    @property
    def enabled(self) -> bool:
        """Whether the schedule is active."""
        return self.schedule_enabled

    def _summary(self) -> str:
        sid = self.id or "?"
        state = "enabled" if self.enabled else "disabled"
        nxt = f" next_run={self.next_run_at}" if self.next_run_at else ""
        return f"<Schedule {sid} cron={self.cron!r} {self.timezone} {state}{nxt}>"


class BuildStatusResult(SDKResult):
    """Where a capability build stands — what every ``automl`` verb returns.

    ``done`` is True once the build will not change again. ``completed`` means
    the capability is registered; ``result`` then carries its name and the
    holdout metric. A failed build's ``result`` names the ``stage`` it stopped
    at, the ``error``, for a training failure the ``log_tail``, and whether the
    cluster rather than the spec caused it (``cluster``).
    """

    build_id: str
    status: str
    result: BuildResult | None = None
    spec: dict[str, Any] = Field(default_factory=dict)

    @property
    def done(self) -> bool:
        """True when the build has finished, failed or been cancelled."""
        return self.status in _BUILD_TERMINAL_STATUSES

    @property
    def completed(self) -> bool:
        """True only when the build registered its capability."""
        return self.status == "completed"

    def _summary(self) -> str:
        head = f"<Build {self.build_id} {self.spec.get('capability_name', '?')}"
        outcome = self.result
        if isinstance(outcome, BuildCompleted):
            metric = (
                f" {outcome.primary_metric}={outcome.metric_value:.4g}"
                if outcome.metric_value is not None
                else ""
            )
            if outcome.baseline_value is not None:
                metric += f" (random guessing: {outcome.baseline_value:.4g})"
            return f"{head} COMPLETED{metric}>"
        if isinstance(outcome, BuildFailed):
            error = outcome.error.strip().splitlines()[0][:200] if outcome.error else ""
            line = f"{head} {self.status.upper()} at {outcome.stage.value}: {error}"
            if outcome.cluster:
                # The agent decides here whether to build again, so say what to do.
                line += (
                    ". This came from the cluster, not the build: tell the user, "
                    "and do not build again unless they ask"
                )
            return f"{line}>"
        if not self.done:
            # The agent decides here whether to check again, so say what to do.
            return (
                f"{head} status={self.status}: not done. It keeps going after "
                "this turn ends, so report that and end the turn instead of "
                "checking again.>"
            )
        return f"{head} status={self.status}>"


__all__ = [
    "AlertStateResult",
    "BuildStatusResult",
    "SDKResult",
    "ScheduleResult",
    "ScriptCheckResult",
    "ScriptRef",
    "ScriptRunResult",
]
