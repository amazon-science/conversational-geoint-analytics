"""Script scheduler — evaluates cron schedules and submits due scripts.

Runs as a K8s CronJob every 60 seconds. Reads scheduled scripts from entmoot's
own schema (one indexed query over the ``schedule_enabled`` partial index),
finds each script's latest cron match since the last clean tick, and writes
script execution jobs directly to the Valkey stream.

A tick that did not run (a node drain, a slow pod start, a failed tick) delays a
run instead of dropping it. ``scheduler:last_tick`` holds the last minute a tick
fully handled, and the next tick fires each schedule's latest match after it,
reaching back at most ``catch_up_minutes``. Of a schedule's missed matches only
the latest fires: a run over live data supersedes a backlog of stale ones.

Two guards, answering different questions:

* **Idempotency** — a Valkey sorted-set ledger keyed (workspace, script, window)
  ensures one script+minute is never submitted twice, even if the CronJob pod is
  retried part-way through a tick or a later tick reaches back over the window.
* **Overlap** — a per-script in-flight ledger ensures a run is never started
  while the previous one is still going. Without it a 5-minute cron on a
  20-minute script stacks four concurrent copies of itself and one misconfigured
  schedule can saturate the worker pool.

Reading the store directly rather than over HTTP also removes xylem from the
scheduler's critical path: an unreachable xylem no longer stops every scheduled
script in the deployment.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from fangorn.entmoot.application.job_handoff import JOB_STREAM
from fangorn.entmoot.application.lifecycle import ExecutionLifecycle
from fangorn.entmoot.application.script_scheduling import due_window
from fangorn.entmoot.domain.models.agent import ExecutionStatus
from fangorn.entmoot.domain.models.script_job import ScriptJobPayload
from fangorn.entmoot.infrastructure.clients.valkey import ValkeyClient
from fangorn.heartwood.logging import logger
from fangorn.heartwood.models.delegation import (
    SCHEDULED_EXECUTION_SCOPES,
    SCHEDULER_DELEGATE_ID,
    DelegatedRequestContext,
)

LEDGER_KEY = "scheduler:submitted"
LAST_TICK_KEY = "scheduler:last_tick"
WINDOW_FORMAT = "%Y-%m-%dT%H:%M"
_LEDGER_MARGIN_SECONDS = 300

# How long a submitted run may stay in the in-flight ledger before the overlap
# guard assumes it is abandoned. Deliberately above the hard job ceiling
# (worker_job_timeout), so a legitimately long run is never treated as abandoned
# while it is still executing — this is a backstop against a lost terminal write
# (worker OOM-killed mid-run), not a job-duration limit.
_IN_FLIGHT_ABANDON_SECONDS = 6 * 3600


def _in_flight_key(script_id: str) -> str:
    """Ledger of a script's submitted-but-unfinished scheduled runs.

    Keyed per script so the overlap check is one small read, rather than a scan
    of every in-flight execution in the deployment.
    """
    return f"scheduler:inflight:{script_id}"


class SchedulerConfig(BaseSettings):
    """Configuration for the script scheduler CronJob."""

    model_config = SettingsConfigDict(
        env_prefix="ENTMOOT_SCHEDULER_",
        case_sensitive=False,
        hide_input_in_errors=True,
    )

    valkey_url: str = "redis://fangorn-data-valkey:6379"
    valkey_prefix: str = "entmoot:"
    max_concurrent_submissions: int = 10

    # Fairness: bound how many due scripts a single tick enqueues so a backlog of
    # leaked every-minute schedules cannot flood the worker pool and starve a
    # freshly-scheduled script. Selection round-robins across workspaces, so every
    # workspace with due work gets a slot before any takes a second — one
    # workspace's backlog can never crowd another out. Within a single
    # oversubscribed workspace there is no such guarantee: selection is positional
    # against a freshly-rebuilt due list, so the same head scripts win each tick
    # and a tail beyond the budget can go unrun indefinitely. That is acceptable
    # only because sustained single-workspace oversubscription is the leaked-
    # schedule pathology we are draining, not a shape legitimate workloads take.
    # Sized around the 8-wide worker pool: keep the pipe full without flooding it.
    max_submissions_per_tick: int = 24
    catch_up_minutes: int = Field(
        default=15,
        ge=0,
        description=(
            "How late a scheduled run may still fire when the tick for its "
            "minute did not run or failed. A tick fires each schedule's latest "
            "cron match since the last clean tick, reaching back at most this "
            "many minutes; 0 fires only the current minute."
        ),
    )

    # Scheduled-script discovery reads entmoot's own schema directly. REQUIRED:
    # there is no HTTP fallback (xylem no longer serves /scripts/scheduled), so
    # scheduler_main refuses to start without it rather than ticking and firing
    # nothing.
    postgres_dsn: SecretStr = SecretStr("")
    db_iam_auth: bool = False
    db_region: str | None = None


class TickResult(BaseModel):
    """Result of a single scheduler tick."""

    scripts_queried: int = 0
    scripts_due: int = 0
    scripts_submitted: int = 0
    scripts_skipped: int = 0
    errors: list[str] = Field(default_factory=list)


class SchedulerService:
    """Evaluates script cron schedules and submits due scripts to the job stream.

    Args:
        config: Scheduler configuration.
        valkey: Valkey client for stream writes and idempotency ledger.
        script_store: Local script store the schedules are read from.
    """

    def __init__(
        self,
        config: SchedulerConfig,
        valkey: ValkeyClient,
        script_store: Any | None = None,
    ) -> None:
        self._config = config
        self._valkey = valkey
        # Local script store: one indexed query over the schedule_enabled partial
        # index. Typed optional ONLY so tests can construct the service without a
        # database — in a real process scheduler_main requires the DSN.
        self._script_store = script_store
        self._semaphore = asyncio.Semaphore(config.max_concurrent_submissions)

    async def tick(self) -> TickResult:
        """Run a single scheduler tick.

        Queries the local store for scheduled scripts, finds the runs due since
        the last clean tick, submits them to the Valkey stream, and cleans old
        ledger entries.

        A tick evaluates one minute. The clock is read once, here, and every
        script's due check uses that minute, so a tick that runs across a minute
        boundary cannot check a script against the next minute while recording
        it under this one.

        The tick records its minute as ``last_tick`` only when it is clean: no
        error, and no due run left over by the per-tick budget. Otherwise the
        next tick reaches back past this minute and fires what this one did not;
        the ledger stops it firing what this one did.
        """
        result = TickResult()
        minute = datetime.now(UTC).replace(second=0, microsecond=0)

        try:
            scripts = await self._get_scheduled_scripts()
        except Exception as e:
            logger.error(f"Failed to query scheduled scripts: {e}")
            result.errors.append(f"script discovery failed: {e}")
            return result

        result.scripts_queried = len(scripts)
        earliest = await self._earliest_window(minute)

        due: list[dict[str, Any]] = []
        for script in scripts:
            run_at = due_window(
                script["cron_schedule"],
                script["schedule_timezone"],
                earliest,
                minute,
                script_id=script["id"],
            )
            if run_at is None:
                continue
            window = run_at.strftime(WINDOW_FORMAT)
            if await self._is_already_submitted(script, window):
                result.scripts_skipped += 1
                continue
            due.append({**script, "window": window})

        result.scripts_due = len(due)

        selected = self._select_fair_slice(due)

        submissions = await asyncio.gather(
            *[self._submit_script(s, s["window"]) for s in selected],
            return_exceptions=True,
        )

        for i, sub in enumerate(submissions):
            if isinstance(sub, Exception):
                script_id = selected[i].get("id", "unknown")
                logger.error(f"Failed to submit script {script_id}: {sub}")
                result.errors.append(f"submit {script_id}: {sub}")
            elif sub is False:
                result.scripts_skipped += 1
            else:
                result.scripts_submitted += 1

        await self._clean_ledger()
        if not result.errors and len(selected) == len(due):
            await self._valkey.put(LAST_TICK_KEY, minute.strftime(WINDOW_FORMAT))

        return result

    def _select_fair_slice(self, due: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Pick a bounded, per-workspace-fair subset of due scripts to submit.

        Round-robins across workspaces until ``max_submissions_per_tick`` is
        reached: pass ``n`` takes each workspace's ``n``-th due script, so every
        workspace with due work is served before any takes a second. One
        workspace's backlog therefore cannot monopolise a tick and starve
        another's due script. The unselected remainder is not submitted — it
        carries no ledger claim, and the tick leaves ``last_tick`` behind so the
        next tick fires it late.
        """
        budget = self._config.max_submissions_per_tick
        if len(due) <= budget:
            return due

        by_ws: dict[str, list[dict[str, Any]]] = {}
        for script in due:
            by_ws.setdefault(script.get("workspace_id", ""), []).append(script)

        selected: list[dict[str, Any]] = []
        pass_index = 0
        while len(selected) < budget:
            progressed = False
            for scripts in by_ws.values():
                if pass_index < len(scripts):
                    selected.append(scripts[pass_index])
                    progressed = True
                    if len(selected) >= budget:
                        break
            if not progressed:
                break
            pass_index += 1
        return selected

    async def _get_scheduled_scripts(self) -> list[dict[str, Any]]:
        """Discover every script with scheduling enabled, across all workspaces.

        Paged indexed reads over the ``schedule_enabled`` partial index — no
        per-workspace fan-out and no network hop on the 60s tick. This also takes
        xylem off the scheduler's critical path: an unreachable xylem no longer
        stops every scheduled script in the deployment.

        Paged rather than one large limit because a missed page is a scheduled
        script that silently never fires, which is the failure mode nobody notices.
        The loop runs until a short page, so there is no cap to outgrow.

        Authority is derived per-script at run time, not here: seeing a
        private-workspace script in this scan does not mean it will execute. The
        run proceeds only if Warden can still mint a token for the schedule's
        declared owner from that owner's live membership (see ``_submit_script``
        and ``POST /api/v1/executions/scheduled``); there is no stored grant.

        Raises:
            RuntimeError: If no store was injected. There is deliberately no HTTP
                fallback — xylem does not serve ``/scripts/scheduled`` any more, so
                a fallback could only return an empty due-list, and a scheduler
                that silently fires nothing is far worse than one that fails
                loudly at startup.
        """
        if self._script_store is None:
            raise RuntimeError(
                "Scheduler has no script store — set ENTMOOT_SCHEDULER_POSTGRES_DSN. "
                "Scheduled scripts live in entmoot's schema; there is no HTTP "
                "fallback because xylem no longer serves /scripts/scheduled."
            )

        scripts: list[dict[str, Any]] = []
        page_size = 500
        offset = 0
        while True:
            rows = await self._script_store.list_scheduled(
                None, limit=page_size, offset=offset
            )
            scripts.extend(
                {
                    "id": s.id,
                    "workspace_id": s.workspace_id,
                    "cron_schedule": s.cron_schedule or "",
                    "schedule_timezone": s.schedule_timezone,
                    "schedule_context": s.schedule_context or {},
                }
                for s in rows
                if s.cron_schedule and s.schedule_context
            )
            if len(rows) < page_size:
                return scripts
            offset += page_size

    async def _earliest_window(self, minute: datetime) -> datetime:
        """The earliest minute whose run this tick still fires.

        The minute after ``last_tick``, but no more than ``catch_up_minutes``
        before ``minute`` and never after it. With no readable ``last_tick`` (the
        first tick, or Valkey lost it along with the ledger) it is ``minute``
        itself: reaching back then could fire again a run the ledger no longer
        holds.

        Args:
            minute: The tick's minute, as aware UTC.

        Returns:
            An aware UTC minute no later than ``minute``.
        """
        stored = await self._valkey.get(LAST_TICK_KEY)
        if stored is None:
            return minute
        try:
            last_tick = datetime.strptime(stored, WINDOW_FORMAT).replace(tzinfo=UTC)
        except ValueError:
            logger.warning(f"Ignoring unreadable {LAST_TICK_KEY} {stored!r}")
            return minute
        catch_up_floor = minute - timedelta(minutes=self._config.catch_up_minutes)
        return min(minute, max(catch_up_floor, last_tick + timedelta(minutes=1)))

    async def _is_already_submitted(self, script: dict[str, Any], window: str) -> bool:
        """Check the idempotency ledger for this script+window."""
        member = self._ledger_member(script, window)
        score = await self._valkey.zscore(LEDGER_KEY, member)
        return score is not None

    async def _has_run_in_flight(self, script_id: str) -> bool:
        """Whether a previous scheduled run of this script is still running.

        Reads the in-flight ledger this scheduler maintains (one sorted set,
        member = execution id, score = submission time) and CONFIRMS each
        candidate against its execution hash before believing it. The ledger is a
        hint; the hash is the truth.

        Three ways a stale member is dropped rather than blocking the schedule
        forever — the failure mode of a sticky marker is "this script never runs
        again", which is worse than an occasional overlap:

        * the execution reached a terminal status;
        * its hash is gone (expired, or the worker died before writing it);
        * it is older than the abandon window, so even a run whose hash somehow
          persists non-terminally cannot wedge the schedule permanently.

        Fails OPEN on a Valkey error: this guard prevents pile-up, and letting an
        unrelated Valkey blip silently stop all scheduled work would be worse.
        """
        key = _in_flight_key(script_id)
        try:
            cutoff = time.time() - _IN_FLIGHT_ABANDON_SECONDS
            # Drop anything older than the abandon window in one call, then read
            # what remains.
            await self._valkey.zremrangebyscore(key, "-inf", cutoff)
            members = await self._valkey.zrangebyscore(key, "-inf", "+inf")
        except Exception as e:
            logger.warning(f"Overlap check failed for {script_id}: {e}; allowing run")
            return False

        for execution_id in members:
            try:
                state = await self._valkey.hgetall(f"exec:{execution_id}")
            except Exception:
                continue
            status = state.get("status") if state else None
            terminal = True
            if status:
                try:
                    terminal = ExecutionStatus(status).is_terminal
                except ValueError:
                    # Unrecognized status — treat as not-running rather than wedge
                    # the schedule on a value this scheduler cannot interpret.
                    terminal = True
            if terminal:
                await self._valkey.zrem(key, execution_id)
                continue
            return True
        return False

    async def _submit_script(self, script: dict[str, Any], window: str) -> bool:
        """Submit a single script execution to the Valkey stream.

        Returns True if submitted, False if skipped: a missing or invalid
        context, a window already claimed, or a previous run still in flight.
        Raises on infrastructure failures.
        """
        async with self._semaphore:
            script_id = script.get("id", "")
            schedule_ctx_raw = script.get("schedule_context")

            if not schedule_ctx_raw:
                logger.warning(f"Script {script_id} has no schedule_context, skipping")
                return False

            try:
                schedule_ctx = DelegatedRequestContext.model_validate(schedule_ctx_raw)
            except Exception as e:
                logger.warning(
                    f"Script {script_id} has invalid schedule_context: {e}, skipping"
                )
                return False

            if (
                schedule_ctx.workspace_id != script.get("workspace_id")
                or schedule_ctx.resource_type != "script"
                or schedule_ctx.resource_id != script_id
                or schedule_ctx.delegate_id != SCHEDULER_DELEGATE_ID
                or set(schedule_ctx.scopes) != SCHEDULED_EXECUTION_SCOPES
            ):
                logger.warning(
                    f"Script {script_id} schedule context does not match the "
                    "script, workspace, delegate, and required scopes; skipping"
                )
                return False

            # Overlap guard: never start a run while the previous one is still in
            # flight. A 5-minute cron on a script that takes 20 minutes would
            # otherwise stack four concurrent copies of itself, each holding a
            # sandbox thread and re-reading the same sources — a self-inflicted
            # DDOS that grows until the worker pool is saturated by ONE
            # misconfigured schedule.
            #
            # Skipping (rather than queueing) is deliberate: these are periodic
            # runs over live data, so the next tick's run is strictly more useful
            # than a backlog of stale ones. The skipped window is still claimed
            # below, so a later tick that reaches back over it skips it too
            # instead of firing it late.
            in_flight = await self._has_run_in_flight(script_id)

            execution_id = self._execution_id(script, window)

            payload = ScriptJobPayload(
                execution_id=execution_id,
                script_id=script_id,
                workspace_id=schedule_ctx.workspace_id,
                user_id=schedule_ctx.principal_id,
            )

            # CLAIM BEFORE ENQUEUE, atomically. `nx=True` only adds a member that
            # doesn't exist and returns how many were added, so exactly one
            # caller can win a given script+window.
            #
            # Claiming afterwards left a window where the job was already on the
            # stream but unclaimed: the tick is a CronJob with backoffLimit=1, so
            # a pod killed by activeDeadlineSeconds part-way through a tick gets
            # retried, re-reads the same due scripts, sees no ledger entry, and
            # enqueues them a SECOND time. concurrencyPolicy=Forbid stops two
            # ticks overlapping but does nothing about the retry of one tick.
            claimed = await self._valkey.zadd(
                LEDGER_KEY,
                {self._ledger_member(script, window): time.time()},
                nx=True,
            )
            if not claimed:
                logger.info(
                    f"Scheduled script {script_id} already claimed for {window}; "
                    "skipping duplicate submission"
                )
                return False
            if in_flight:
                logger.info(
                    f"Scheduled script {script_id} still running from an earlier "
                    f"window; skipping {window} to avoid overlapping runs"
                )
                return False

            ledger_member = self._ledger_member(script, window)
            job_fields = {
                "job_type": "script",
                "execution_id": execution_id,
                "payload": payload.model_dump_json(),
                "delegated_context": schedule_ctx.model_dump_json(),
            }
            try:
                existing = await self._valkey.hgetall(f"exec:{execution_id}")
                if existing:
                    expected = {
                        "execution_type": "script",
                        "workspace_id": schedule_ctx.workspace_id,
                        "user_id": schedule_ctx.principal_id,
                        "script_id": script_id,
                    }
                    if any(
                        existing.get(key) != value for key, value in expected.items()
                    ):
                        raise RuntimeError(
                            f"Scheduled execution id collision for {execution_id}"
                        )
                    if existing.get("status") != "queued":
                        logger.info(
                            f"Scheduled execution {execution_id} is already "
                            f"{existing.get('status', 'unknown')}; skipping retry"
                        )
                        return False
                    # The prior XADD may have committed even if its response was
                    # lost. Re-enqueueing the SAME execution id is harmless:
                    # the worker lease excludes concurrent processing and the
                    # terminal lifecycle rejects a later duplicate message.
                    await self._valkey.xadd(JOB_STREAM, job_fields)
                else:
                    await ExecutionLifecycle.create_and_enqueue(
                        self._valkey,
                        execution_id,
                        execution_type="script",
                        workspace_id=schedule_ctx.workspace_id,
                        user_id=schedule_ctx.principal_id,
                        script_id=script_id,
                        stream_key=JOB_STREAM,
                        job_fields=job_fields,
                    )
            except Exception:
                # A retry reuses the deterministic execution id and never
                # overwrites an existing lifecycle, so releasing this claim is
                # safe even when the enqueue result was ambiguous.
                await self._valkey.zrem(LEDGER_KEY, ledger_member)
                raise

            # Record the run as in flight so the NEXT tick's overlap guard can see
            # it. After the enqueue, deliberately: a member added before a failed
            # enqueue would block the schedule for a run that never started.
            # Best-effort — failing to record must not fail a run that is already
            # queued, it only means the guard misses this one.
            try:
                await self._valkey.zadd(
                    _in_flight_key(script_id), {execution_id: time.time()}
                )
            except Exception as e:
                logger.warning(
                    f"Could not record {execution_id} as in-flight for {script_id}: "
                    f"{e}; overlap guard may allow a concurrent run"
                )

            logger.info(
                f"Submitted scheduled script {script_id} as execution {execution_id}"
            )
            return True

    async def _clean_ledger(self) -> None:
        """Remove ledger entries no tick can reach back to.

        A tick reaches back up to ``catch_up_minutes`` for a missed run, so an
        entry is kept that long plus ``_LEDGER_MARGIN_SECONDS``, which covers the
        minute a tick runs in, the retry of a failed tick, and clock skew between
        pods. A run a later tick fires late is therefore still claimed.
        """
        retention = self._config.catch_up_minutes * 60 + _LEDGER_MARGIN_SECONDS
        cutoff = time.time() - retention
        try:
            await self._valkey.zremrangebyscore(LEDGER_KEY, "-inf", cutoff)
        except Exception as e:
            logger.warning(f"Ledger cleanup failed: {e}")

    @staticmethod
    def _ledger_member(script: dict[str, Any], window: str) -> str:
        """Build the idempotency ledger member key.

        Format: {workspace_id}:{script_id}:{window_minute}
        e.g. ws-1:script-abc:2026-04-27T15:30
        """
        workspace_id = script.get("workspace_id")
        if not workspace_id:
            context = script.get("schedule_context")
            if isinstance(context, dict):
                workspace_id = context.get("workspace_id")
        script_id = script.get("id", "unknown")
        return f"{workspace_id or 'unknown'}:{script_id}:{window}"

    @classmethod
    def _execution_id(cls, script: dict[str, Any], window: str) -> str:
        """Return the stable execution id for one scheduled cron window."""
        member = cls._ledger_member(script, window)
        digest = hashlib.sha256(member.encode()).hexdigest()[:32]
        return f"sched-{digest}"
