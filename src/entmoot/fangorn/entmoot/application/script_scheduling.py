"""Attaching a cron to a script.

A scheduled run executes with nobody watching, so it needs an identity. That
identity is DERIVED, not stored: the schedule records only its declared owner
(``principal_id``) and workspace, and at run time Warden mints a token acting as
that owner — but only while the owner is still a member of the (active)
workspace (see ``POST /api/v1/executions/scheduled``). There is no per-schedule
delegation grant to mint, rotate, revoke, or reap, so attaching a cron is a
single local write, and a schedule whose owner lost access or whose workspace
was archived simply stops running with nothing to clean up.

Concurrency is still guarded: the write is a null-safe compare-and-swap on the
script row's ``updated_at`` (the column is nullable, so the store compares with
``IS NOT DISTINCT FROM``). The scheduler reads the row, then asks the store to
apply the change only if ``updated_at`` is unchanged; because every schedule
write bumps ``updated_at``, two concurrent edits cannot clobber each other — the
loser's swap matches no row and surfaces as a conflict. A *successful* run does
not touch ``updated_at``; a FAILED scheduled run (which advances the auto-suspend
counter) and a code re-save do, so a reconfiguration racing one of those loses
the swap and must retry.
"""

from __future__ import annotations

import zoneinfo
from datetime import UTC, datetime, timedelta, tzinfo

from croniter import croniter

from fangorn.entmoot.domain.interfaces.script_store import ScriptStore
from fangorn.entmoot.domain.models.script import Script
from fangorn.heartwood import RequestContext
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models.delegation import (
    SCHEDULED_EXECUTION_SCOPES,
    SCHEDULER_DELEGATE_ID,
    DelegatedRequestContext,
)


class ScheduleError(Exception):
    """A schedule could not be applied.

    Raised on an invalid cron, a missing script, or a concurrent change — the
    compare-and-swap on the row's ``updated_at`` losing to another writer, which
    sets ``conflict=True`` (→ HTTP 409). No credential lifecycle is involved: a
    scheduled run holds no persisted grant, so there is nothing to revoke on
    failure.
    """

    def __init__(self, message: str, *, conflict: bool = False) -> None:
        """Record whether the failure was a concurrency conflict (→ HTTP 409)."""
        super().__init__(message)
        self.conflict = conflict


def validate_cron(expr: str) -> bool:
    """Whether ``expr`` is a valid 5-field cron.

    Structural *and* semantic: croniter rejects out-of-range values, not just
    malformed shapes. The 5-field check is separate because croniter accepts
    6-field (seconds) expressions the once-per-minute scheduler cannot honour.
    """
    if len(expr.split()) != 5:
        return False
    try:
        croniter(expr)
        return True
    except (ValueError, KeyError):
        return False


class ScriptScheduler:
    """Applies and removes a script's schedule as a single local write.

    See the module docstring for why a scheduled run needs no stored grant and
    how the compare-and-swap on the row's ``updated_at`` keeps two concurrent
    edits from clobbering each other.
    """

    def __init__(self, scripts: ScriptStore) -> None:
        """Create the service.

        Args:
            scripts: Local script store (the schedule row lives in this service).
        """
        self._scripts = scripts

    async def schedule(
        self,
        context: RequestContext,
        script_id: str,
        *,
        cron_schedule: str,
        schedule_timezone: str = "UTC",
    ) -> None:
        """Attach or replace a cron schedule.

        Records the declared owner in ``schedule_context``; the run's authority
        is derived from that owner's live membership at execution time, so no
        grant is minted here — a single local compare-and-swap write.

        Raises:
            ScheduleError: On invalid cron, missing script, or a concurrent
                reschedule (``conflict=True``).
        """
        if not validate_cron(cron_schedule):
            raise ScheduleError(
                f"Invalid cron expression: '{cron_schedule}'. Expected 5 fields: "
                "minute hour day month weekday (e.g. '0 8 * * MON-FRI')"
            )

        script = await self._scripts.get(context.workspace_id, script_id)
        if script is None:
            raise ScheduleError(f"Script '{script_id}' not found")

        schedule_context = DelegatedRequestContext(
            principal_id=context.principal_id,
            principal_type=context.principal_type,
            workspace_id=context.workspace_id,
            scopes=sorted(SCHEDULED_EXECUTION_SCOPES),
            delegate_id=SCHEDULER_DELEGATE_ID,
            resource_type="script",
            resource_id=script_id,
        )

        applied = await self._scripts.update_schedule(
            context.workspace_id,
            script_id,
            cron_schedule=cron_schedule,
            schedule_timezone=schedule_timezone,
            schedule_enabled=True,
            schedule_context=schedule_context.model_dump(mode="json"),
            expected_updated_at=script.updated_at,
        )
        if not applied:
            raise ScheduleError(
                "Script schedule changed concurrently; reload and retry",
                conflict=True,
            )

        logger.info(
            f"Schedule set on script {script_id}: {cron_schedule} "
            f"({schedule_timezone}), owner={context.principal_id}"
        )

    async def unschedule(self, context: RequestContext, script_id: str) -> None:
        """Turn a script's cron off. Keeps the script.

        Raises:
            ScheduleError: On a missing script or a concurrent change
                (``conflict=True``).
        """
        script = await self._scripts.get(context.workspace_id, script_id)
        if script is None:
            raise ScheduleError(f"Script '{script_id}' not found")

        cleared = await self._scripts.update_schedule(
            context.workspace_id,
            script_id,
            cron_schedule=None,
            schedule_timezone="UTC",
            schedule_enabled=False,
            schedule_context=None,
            expected_updated_at=script.updated_at,
        )
        if not cleared:
            raise ScheduleError(
                "Script schedule changed concurrently; reload and retry",
                conflict=True,
            )
        logger.info(f"Schedule removed from script {script_id}")

    async def schedule_cas_token(
        self, context: RequestContext, script_id: str
    ) -> datetime | None:
        """The CAS token to pass as ``expected_updated_at`` when deleting a script.

        Returns the script row's observed ``updated_at`` (``None`` only when the
        script does not exist) so a delete is a compare-and-swap against the state
        actually observed: a concurrent reschedule advances ``updated_at`` and
        makes the delete fail rather than racing it. No credential is revoked — a
        scheduled run holds no persisted grant.
        """
        script = await self._scripts.get(context.workspace_id, script_id)
        if script is None:
            return None
        return script.updated_at


def _schedule_tz(name: str | None, script_id: str) -> tzinfo:
    """The zone a schedule's cron is read in: ``name``, or UTC when it is unknown.

    An unknown zone does not stop the schedule; it runs on UTC time, so the
    fallback is logged with the script it belongs to.
    """
    try:
        return zoneinfo.ZoneInfo(name or "UTC")
    except Exception:
        logger.warning(
            "Script {script_id}: unknown schedule timezone {name!r}; "
            "reading its cron in UTC",
            script_id=script_id,
            name=name,
        )
        return UTC


def next_run_at(script: Script) -> datetime | None:
    """The next time a scheduled script will fire, as aware UTC — or None.

    Computed server-side so no caller parses cron: the scripts API feeds it to
    the viewport, and the script tool suite returns it to the agent, which gets
    weekday-only and non-UTC schedules wrong when it derives one. Returns None
    when the script isn't scheduled or the cron is invalid (never raises). The
    cron is read in the script's ``schedule_timezone`` exactly as ``due_window``
    reads it for the scheduler, so the time shown is the time the run fires.
    """
    if not (script.schedule_enabled and script.cron_schedule):
        return None
    try:
        base = datetime.now(_schedule_tz(script.schedule_timezone, script.id))
        return croniter(script.cron_schedule, base).get_next(datetime).astimezone(UTC)
    except (ValueError, KeyError):
        return None


def due_window(
    cron: str,
    tz_name: str | None,
    earliest: datetime,
    minute: datetime,
    *,
    script_id: str,
) -> datetime | None:
    """The minute a schedule's run is due for at the tick ``minute``, if any.

    That is the schedule's latest cron match at or before ``minute``, when it is
    no earlier than ``earliest``. Earlier matches a missed tick left behind are
    superseded by it.

    Args:
        cron: The schedule's cron expression.
        tz_name: The IANA zone the cron is read in (UTC when it is unknown).
        earliest: The earliest minute a run may be due for, as aware UTC.
        minute: The tick's minute, as aware UTC.
        script_id: The script the schedule belongs to, named in the log when
            its zone is unknown.

    Returns:
        The run's minute as aware UTC, or None when no run is due or the cron
        is invalid.
    """
    after = (minute + timedelta(minutes=1)).astimezone(_schedule_tz(tz_name, script_id))
    try:
        latest = croniter(cron, after).get_prev(datetime)
    except (ValueError, KeyError):
        return None
    if latest < earliest:
        return None
    return latest.astimezone(UTC)


__all__ = [
    "ScheduleError",
    "ScriptScheduler",
    "due_window",
    "next_run_at",
    "validate_cron",
]
