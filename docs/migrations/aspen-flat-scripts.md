# Aspen Flat-Script Migration

Aspen now stores and executes a workflow as one agent-authored Python script.
The former plan generator, JSON DAG model, `PLAN`/`TEMPLATE` execution modes,
and DAG scheduler have been removed.

## Compatibility

Existing plans and plan schedules are not converted automatically. Their DAG
nodes and parameter-resolution semantics do not have a lossless mapping to a
single script, and copying delegated schedule credentials into a new resource
would cross an authorization boundary without user consent.

Scheduled-run authority is no longer a persisted credential. At run time Warden
mints a token acting **as** the schedule's declared owner, authorized against
that owner's current workspace membership — so there is no delegation grant to
convert, reuse, revoke, or restore. The `delegation_grants` table is dropped by
a forward-only migration (roll forward — re-deploy — rather than back past it).
A former plan schedule therefore simply does not run until its workflow is
recreated as a script; nothing needs to be revoked or restored by hand.

During a rolling deployment, Entmoot may encounter queued jobs with
`job_type=plan`. The worker marks those executions failed with an explicit
migration message and acknowledges the queue entry. It does not reinterpret or
retry the legacy payload.

## Required Action

For each workflow that must continue to run:

1. Recreate the workflow as a script through Aspen `SaveScript`.
2. Validate it with an on-demand `ExecuteScript` run.
3. Recreate its schedule with `ScheduleScript`.
4. Confirm the next-run time and execution history in the viewport the UI still
   labels **Plans** (the backend calls these scripts; the UI label has not caught up).

Recreating the schedule is required because it re-declares the script's owner in
the new script-bound `schedule_context`; scheduled runs then derive their
authority from that owner's live workspace membership at run time. After
validation, legacy plan records can be retained for audit or removed according to
the deployment's data-retention policy.
