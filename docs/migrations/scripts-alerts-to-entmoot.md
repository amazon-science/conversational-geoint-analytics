# Scripts and Alerts Move to Entmoot

Scripts and the monitors their runs declare now live in `entmoot.scripts` and
`entmoot.alerts`. They were in `xylem.scripts` / `xylem.alerts`, and their
agent-facing verbs were MCP tools on a `roots-aspen` server that this change
deletes.

The SDK an author writes does not change — `scripts.*` and `alerts.*` are
untouched, so **stored script bodies keep working verbatim**: script code names SDK
verbs, never tool names.

The tool names do change, `roots-aspen_*` → `entmoot-local_*`, since the old prefix
named a server this change deletes. Nothing persisted references them (not script
code, not `provenance`, not a Warden grant), so there is no data migration — but the
eval datasets' `expected_tools` do, and they are updated here.

## Why

Every reader of a script row is an execution component — the executor that runs
the code, the scheduler that decides when, the viewport that reports what
happened — and its run history was already in entmoot
(`execution_records.script_id`). The row was the only part living elsewhere, so
each run paid a `GET /api/v1/scripts/{id}` to xylem before it could start, and
`scripts.invoke` round-tripped out to roots-aspen, which POSTed entmoot's own
execution API and polled it over HTTP.

It also removes a dependency-flow violation: roots-aspen called entmoot, which
inverts the intended direction. That count is now zero.

## Deploy order — TWO deploys

**This deploy** creates `entmoot.scripts` / `entmoot.alerts`, copies the script
rows, and cuts every reader over. `xylem.scripts` and `xylem.alerts` are left in
place on purpose:

- a rollback has somewhere to fall back to, and
- a straggler replica still serving the previous image keeps working.

The copy preserves script ids verbatim. That is load-bearing: a scheduled
script's `schedule_context` is bound to `resource_id` = the script id, so
re-keying would leave every schedule pointing at a nonexistent script and the
scheduler would silently stop firing. Cron, timezone, and `schedule_context`
(which carries the schedule's declared owner) are carried over the same way.

`xylem.alerts` and `xylem.alert_acknowledgements` are copied too, but
**filtered**: only monitors whose `script_id` resolves in `entmoot.scripts` come
across. `xylem.alerts.script_id` was an unenforced string, so live rows may point
at a script that no longer exists — exactly the permanently-stale cards the new
foreign key exists to make impossible. An unfiltered `INSERT ... SELECT` would
violate that constraint and abort the whole migration, taking the table creation
with it. Skipped rows are reported in the migration's `NOTICE` rather than
dropped silently.

Dismissals are the reason the alert copy matters at all: monitor *state* is
re-declared by the next run of its script, so a missed monitor self-heals, but an
acknowledgement is the one genuinely per-user fact here — losing it makes every
previously-dismissed card re-notify at once.

> **If an environment deployed this branch mid-development, check the backfill.**
> `20260810000002` shipped without its copy block at first, and dbmate never re-runs
> an applied migration — so that environment has it recorded as applied and never
> carried the rows over. `20260812000001_backfill_entmoot_alerts.sql` exists for
> exactly that case: it is idempotent, so it is a no-op on a database that already
> has the rows, and it does the work on one that does not. Confirm with
> `SELECT count(*) FROM entmoot.alert_acknowledgements` — 0 while
> `xylem.alert_acknowledgements` is non-empty means the backfill has not run.

**A LATER deploy** drops the xylem tables. That migration is deliberately NOT in
this change: `dbmate up` applies every pending migration in one job, so shipping
it here would delete the source rows in the same deploy that created the copy —
destroying the rollback path this ordering exists to preserve.

Before writing that migration, confirm the copy landed — including that no script
lost its id, which a bare count would not catch:

```sql
-- Scripts: every source id must be present in the destination — EXCEPT ids a user
-- has deleted since the copy. A delete removes the entmoot row and leaves the
-- frozen xylem row behind, so this query is "investigate each", not "must be 0".
-- (Observed on the dev cluster: 15 such rows, all deletions during testing.)
-- Cross-check a hit against the audit log before assuming the copy dropped it.
SELECT s.workspace_id, s.id, s.created_at
FROM xylem.scripts s
WHERE NOT EXISTS (
    SELECT 1 FROM entmoot.scripts e
    WHERE e.workspace_id = s.workspace_id AND e.id = s.id
);

-- Monitors: the only acceptable absences are the orphans the FK cannot hold.
-- Expect 0 rows; anything here is a monitor whose script DID resolve and still
-- did not copy.
SELECT a.workspace_id, a.id
FROM xylem.alerts a
WHERE EXISTS (
        SELECT 1 FROM entmoot.scripts s
        WHERE s.workspace_id = a.workspace_id AND s.id = a.script_id
      )
  AND NOT EXISTS (
        SELECT 1 FROM entmoot.alerts e
        WHERE e.workspace_id = a.workspace_id AND e.id = a.id
      );
```

## Verification after deploying

**Automated.** `packages/ui/app/tests/e2e/entmoot-scripts-alerts.spec.ts` runs in the
normal E2E suite and is the regression guard: it drives the plan and alerts
viewports and asserts on the NETWORK — at least one `/scripts` or `/alerts` request
was made (so it cannot pass vacuously), every one went to `/entmoot/`, and none
returned 404 or 5xx. That matters because xylem no longer serves those routes at
all, so a missed call site renders as an empty list rather than an error.

**By hand, once per deploy of this change.** The automated spec creates a fresh
workspace, so it proves the empty state. A 200 carrying a shape the component cannot
read still draws an empty list, so also look at populated data:

1. Seed a workspace you own (the E2E user is not a member of anyone else's, and a
   raw REST call 401s because the app attaches its bearer client-side):

   ```sql
   INSERT INTO entmoot.scripts
     (workspace_id, id, name, description, code, sdk_scopes,
      cron_schedule, schedule_timezone, schedule_enabled, last_run_at)
   VALUES ('<ws>', 'script-verify-1', 'Daily digest', 'verification',
           'print(1)', '["workspace","data","alerts","tools"]',
           '0 8 * * *', 'UTC', TRUE, NOW() - interval '2 hours');

   INSERT INTO entmoot.alerts
     (workspace_id, id, name, description, script_id, state, reason, details,
      source_dataset_ids)
   VALUES ('<ws>', 'alert-verify-1', 'verify-monitor', 'verification',
           'script-verify-1', 'alarm', '3 anomalies in the window',
           '{"count":3}', '[]');
   ```

2. Open the workspace and switch the viewport to **Plans**, then **Alerts**.

Expect: the scheduled script showing `Scheduled`, a humanized cron (`At 08:00`), a
`next in …` estimate and its last run; an unscheduled one showing `Not scheduled /
Never run`; and in Alerts, the alarming monitor red with its reason, an ok one green,
an `N alarming` count, and alarming-first ordering. Confirmed this way on the dev
cluster for this change.

> An env-gated Playwright spec for step 2 was deliberately NOT kept: the suite's
> no-skip reporter fails the run on any skip ("a skipped test is a silent coverage
> hole masquerading as a pass"), and a spec that always skips in CI is worse than a
> documented procedure.


1. **Scheduled scripts still fire.** Watch the scheduler CronJob for one tick and
   confirm a due script produces an execution. A silent stop is the failure mode
   an id change would cause, so this is the check that matters most.
2. **Scheduled authority still resolves.** For a scheduled script,
   `schedule_context` names the owner (`principal_id`) and workspace, and
   `grant_id` is null; a run mints a token from that owner's live membership via
   `POST /api/v1/executions/scheduled` — there is no stored grant to resolve.
3. **The viewport reads entmoot.** The scripts and alerts viewports now call
   `client.entmoot.*`; a 404 from `/xylem/api/v1/scripts` in the browser console
   means a stale UI bundle, not a data problem.
4. **Monitors cascade.** Deleting a script removes its monitors (a real FK now).
   Previously they lingered as permanently-stale cards.

## Operational changes

- `roots-aspen` is gone: no Deployment, no `/roots/aspen` gateway route, no
  server registration. Remove any external monitoring that health-checks it.
- The script scheduler CronJob now needs a database credential
  (`ENTMOOT_SCHEDULER_POSTGRES_DSN`, wired to entmoot's existing secret) so it
  can read scheduled scripts directly. There is NO HTTP fallback (xylem no longer
  serves that endpoint), so the scheduler refuses to start without it: the CronJob
  fails with a message naming the variable, and the pod shows `Error`. A tick that
  records errors now exits non-zero too — a scheduler that fires nothing must not
  report `Completed` every minute.
- `ScriptExecutor`'s thread pool is sized to `worker_concurrency` instead of 1.
  Concurrent script jobs used to serialize through a single thread regardless of
  how many slots the worker handed out.
- A scheduled script is no longer started while its previous run is still in
  flight. A 5-minute cron on a 20-minute script previously stacked concurrent
  copies of itself.
