# Database command-timeout audit: which queries the 10 s default would kill

**Date:** 2026-10-24
**Status:** Audit complete. It gates the per-service pool consolidations (`fork#17`
entmoot, `fork#18` xylem, `fork#19` roots), which inherit the factory's default
`command_timeout`. This note changes no runtime behaviour.
**Follow-ups without an issue:** see
[Follow-ups that need an owner](#follow-ups-that-need-an-owner).
**Affected:** every asyncpg statement in the xylem, entmoot and roots stores
**Trigger:** `fork#16`. `heartwood.db.build_pool` (`fork#15`,
`src/heartwood/fangorn/heartwood/db/pool.py`) gives every pool `command_timeout=10`
(`DEFAULT_COMMAND_TIMEOUT_S`). Today only warden's pool has one; the xylem,
entmoot and roots pools have none, so their queries can run for as long as they
like. Once `fork#17`–`fork#19` move them onto the factory, a slow query that works today
fails with `TimeoutError` instead.

## TL;DR

The stores contain **87 functions that issue SQL**. 62 are fast-path (primary-key
or indexed point lookups, single-row writes, small bounded pages). 25 can be
slow (scans, aggregates, unbounded reads, recursive walks, bulk writes, large
payloads). Those 25, plus `list_chats` as a fast-path control, were measured in
39 worst-case scenarios, seeded at about 10x the observed dev volume:

1. **One query exceeds 10 s: `get_lineage_for_dataset` with
   `direction="both"`** (the REST default, `depth=10`). Its traversal statement
   took **42.9 s** from a heavily reused dataset and **25.6 s** from an ordinary
   one. On the ordinary one the follow-up edge query added another 30.8 s, so the
   call took about a minute. At 0.1x the same calls take **1.1 s** and
   **0.8 s**: 10x the data costs 38x the time. Directed traversals over the same
   graph take 6–17 ms. **The remedy is a query rewrite, not a longer timeout**
   (see [Flagged queries](#flagged-queries-and-remedies)). The 0.1x figure is
   *not* a measurement of today's lineage: only the dataset count comes from
   real data, the graph shape is assumed, and this query's cost depends on the
   shape. So it gives no headroom figure for today (see
   [The lineage shape is assumed](#the-lineage-shape-is-assumed-not-measured)).
2. **Two are in the 1–10 s "watch" band, and need no action for the rollout:**
   `search_datasets` (a full-text term matching every row: 1.0 s; the AND miss
   that falls back to OR: 1.5 s), and the same lineage traversal at `depth=3`
   (4.6 s).
3. **Everything else finishes under 1 s at 10x, and most under 100 ms.** Where
   time does build up (`list_tools`, `_blend_semantic`), almost all of it is the
   client decoding the jsonb codec's output, not server work.
4. **No pool needs a command_timeout other than the default, and no call needs a
   per-call override.** Xylem's metadata and registry pools can share one pool
   (`fork#18`), but `fork#18` must not enable the default before the lineage route turns a
   timeout into a 503/504 (or the traversal is rewritten). Entmoot opens six
   pools in the API process and six in the worker (26 connections each), plus
   one in the scheduler; `fork#17` should give each process one pool, not just the
   API (see [`fork#17`](#17-entmoot-one-pool-per-process-factory-defaults-no-overrides)).
   Roots has nothing flagged (`fork#19`).

## Method

**Volumes.** At 1x, `packages/tests/loadtest/db_timeout_audit.py` seeds:

| Table | Rows | Basis |
|---|---|---|
| `xylem.dataset_metadata` | 20,000 in one workspace, plus 20,000 across 50 more | `fork#11`: 1,850 in one workspace, x10 |
| `xylem.tool_invocations` / `dataset_lineage` / `dataset_reads` | 40,000 / ~101,000 / ~61,000 | **Assumed, not measured:** 2 producers per dataset; 1–2 inputs from the last 50 outputs; 3% of calls also read one shared reference dataset (the "hub"). See [The lineage shape is assumed](#the-lineage-shape-is-assumed-not-measured) |
| `xylem.mcp_servers` / `mcp_tools` | 60 / 5,000 (400 on one server), each with a 1,024-dim embedding | semantic search enabled, the worst case for row width |
| `entmoot.execution_records` | 50,000, ~6 kB of jsonb each | 60% in the hot workspace |
| `entmoot.sessions` / `messages` | 2,000 / 100,000, one chat with 5,000 messages | |
| `entmoot.scripts` / `alerts` | 2,000 / 4,000 | |
| `entmoot.offloaded_payloads` | one 8 MiB payload | |
| `capabilities.capabilities` | 500 | |

**What was timed.** The script drives the real store methods (no hand-copied SQL),
through pools built by `build_pool` and connected as the service roles with each
service's `search_path`. An asyncpg query logger records each statement's
client-side duration. That is the same interval asyncpg measures against
`command_timeout`: prepare, execute, transfer and row decoding, including the
jsonb codec. The slowest statement of each case is then re-run under
`EXPLAIN (ANALYZE, BUFFERS)` in a rolled-back transaction, which gives the
server-side time. Each case ran 3 times and the worst run is reported. A
statement still running at 120 s would have been cancelled and reported as timed
out; none reached that.

**Where.** PostgreSQL 17.11 in a local container (`shared_buffers=128MB`,
`work_mem=4MB`) on a 32-vCPU AMD EPYC 9R14 EC2 instance, with no network hop.
Aurora behind RDS Proxy adds a round trip per statement and may run on a slower
instance class. Treat these numbers as lower bounds and keep at least 5x
headroom under the 10 s default before calling a query safe.

**Reproduce.** Point it at a throwaway PostgreSQL. It provisions its own
database with the migrations-suite harness
(`packages/tests/migrations/dbmate_harness.py`), runs `dbmate up`, seeds, measures
and drops the database. It refuses to run against a cluster that holds a
deployed `fangorn` database.

```bash
uv run python -m packages.tests.loadtest.db_timeout_audit \
    --admin-dsn postgres://postgres:postgres@localhost:55433/postgres \
    --repeats 3 --json /tmp/audit.json      # --scale 0.1 for about today's row counts
```

`packages/tests/migrations/test_db_timeout_audit.py` runs the script at 0.01x in
the `migrations:sql` job, so it keeps working against the current schema.
`packages/tests/docs/test_db_timeout_audit.py` fails when a store gains a SQL site
this note does not classify, or when a potentially-slow site here is one the
script does not time.

## What `command_timeout` does and does not bound

- **Each statement is timed separately.** One `fetch`/`execute` gets the whole
  budget, including the time to transfer and decode its rows. A transaction of
  several statements is not bounded as a whole.
- **An `executemany` batch shares one budget.** `put_tools` inserts a server's
  whole tool set under a single 10 s budget: 392 ms for 400 embedded tools.
- **Waiting for a lock counts.** `FOR UPDATE` in `atomic_update`,
  `_lock_server_for_tool_write` and `record_scheduled_failure` waits for the
  current lock holder within the same 10 s. The longest measured holder is
  `put_tools`, at about 0.4 s.
- **Not covered:** waiting for `pool.acquire()`, connection setup (that is the
  factory's separate `timeout=10`), and Python-side model parsing after the rows
  arrive. That last one matters for latency: `get_session_messages` spends 71 ms
  in the driver and about 1 s building 5,000 `Message` models. `command_timeout`
  ignores that time.
- **On timeout,** asyncpg raises `TimeoutError` and the connection stays usable.
  The audit's own cap test returns in under 2 s from a 5 s `pg_sleep`, and a
  connection whose statement timed out runs the next statement normally.
- **Migrations are out of scope.** db-init runs them through dbmate, not through
  these pools. That includes `fork#14`'s orphan purges.

## Query inventory

Classes: **fast-path** means a primary-key or indexed point lookup, a single-row
write, or a small page served in index order. **potentially-slow** means work
that grows with the data: a scan, an aggregate, an unbounded read, a recursive
walk, a bulk write or a large payload. The worst figures are the slowest
statement over 3 runs, client-observed, at 1x (about 10x dev) and at 0.1x (about
today's row counts; for lineage the graph shape is assumed, so 0.1x is not
today's cost). Verdicts against 10 s: **ok** is under 1 s, **watch** is 1–10 s,
**exceeds** is 10 s or more. Fast-path rows were not timed (marked —); their
plans are PK or unique-index lookups.

### `src/xylem/fangorn/xylem/infrastructure/persistence/postgres_metadata.py`

| Function | Class | Worst @1x | Worst @0.1x | Verdict | Notes / remedy |
|---|---|---|---|---|---|
| `_write_meta` | fast-path | — | — | ok | PK upsert; the trigger recomputes the tsvector for one row |
| `atomic_update` | fast-path | — | — | ok | PK `FOR UPDATE`; waits only on a concurrent update of the same dataset |
| `_list` | potentially-slow | 589 ms | 42 ms | ok | Unbounded (`limit=None`), 17k visible rows; 38 ms for a page deep into the workspace. Every caller passes a limit |
| `list_datasets_keyset` | potentially-slow | 20 ms | 2.4 ms | ok | 1.6 ms for one workspace (ordered index scan); `= ANY` over 51 workspaces sorts |
| `count_datasets` | potentially-slow | 14 ms | 0.8 ms | ok | Aggregate over the workspace's visible rows |
| `list_stale_dataset_ids` | potentially-slow | 11 ms | 7.9 ms | ok | GC batch: datasets older than N days by `created_at`, oldest first, stopping at the limit (the existing rule; retention is being redesigned separately as a global TTL with expiry rather than deletion) |
| `get_dataset` | fast-path | — | — | ok | PK |
| `get_datasets_by_ids` | potentially-slow | 17 ms | 1.4 ms | ok | 500 ids x 51 workspaces; index scan on the PK |
| `put_dataset` | fast-path | — | — | ok | PK upsert |
| `delete_dataset` | fast-path | — | — | ok | PK delete. Once `fork#14` cascades lineage, also the dataset's edges via `idx_lineage_dataset` |
| `search_datasets` | potentially-slow | 1.46 s | 79 ms | watch | See [Flagged queries](#flagged-queries-and-remedies) |

### `src/xylem/fangorn/xylem/infrastructure/persistence/lineage_queries.py`

| Function | Class | Worst @1x | Worst @0.1x | Verdict | Notes / remedy |
|---|---|---|---|---|---|
| `record_invocation` | fast-path | — | — | ok | One upsert plus `executemany` of this call's own edges and reads |
| `get_read_dataset_ids` | potentially-slow | 7.8 ms | 1.7 ms | ok | Join over one execution's reads (500 invocations) |
| `producing_invocation_id` | fast-path | — | — | ok | `idx_lineage_dataset` lookup, `LIMIT 1`; a dataset has few producers |
| `get_lineage_for_dataset` | potentially-slow | 42.9 s | 1.13 s | exceeds | See [Flagged queries](#flagged-queries-and-remedies) |
| `get_invocations_for_execution` | potentially-slow | 8.6 ms | 1.4 ms | ok | One execution's invocations and edges |

### `src/xylem/fangorn/xylem/infrastructure/persistence/postgres_registry.py`

| Function | Class | Worst @1x | Worst @0.1x | Verdict | Notes / remedy |
|---|---|---|---|---|---|
| `list_servers` | fast-path | — | — | ok | One row per server (tens) |
| `get_server` | fast-path | — | — | ok | PK |
| `put_server` | fast-path | — | — | ok | PK upsert |
| `update_server` | fast-path | — | — | ok | PK update |
| `delete_server` | fast-path | — | — | ok | PK delete; cascades only that server's tools |
| `list_tools` | potentially-slow | 687 ms | 64 ms | ok | Every tool. Server time 4.3 ms; the rest is decoding `SELECT *`, which includes 5,000 embeddings it never uses |
| `enumerate_tools` | potentially-slow | 73 ms | 8.8 ms | ok | Every authorized tool joined to its server, with no LIMIT by design |
| `put_tools` | potentially-slow | 392 ms | 47 ms | ok | The `executemany` of 400 embedded tools is one statement under one budget. A claimed write adds two PK statements under the server lock: the `tools_snapshot_committed` read and its update |
| `claim_tools_snapshot` | fast-path | — | — | ok | `nextval` on `mcp_tools_snapshot_seq` over a PK lookup; takes no lock |
| `_lock_server_for_tool_write` | fast-path | — | — | ok | PK `FOR UPDATE`; waits behind a concurrent `put_tools` on the same server (~0.4 s) |
| `put_tool_override` | fast-path | — | — | ok | PK read and update under the server lock |
| `count_tools_by_server` | potentially-slow | 1.2 ms | 0.5 ms | ok | `GROUP BY` over the whole table |
| `list_curated_tools` | potentially-slow | 53 ms | 5.4 ms | ok | One server's tools (`SELECT *`, so embeddings come along) |
| `get_tool_curation` | fast-path | — | — | ok | PK |
| `_fetch_overrides` | fast-path | — | — | ok | Partial index `idx_mcp_tools_override` |
| `delete_tools` | fast-path | — | — | ok | One server's tools |
| `search_tools` | potentially-slow | 181 ms | 18 ms | ok | Lexical FTS. A term matching every tool ranks all 5k |
| `_blend_semantic` | potentially-slow | 688 ms | 68 ms | ok | Reads every candidate's 1,024-float embedding (~50 MB at 5k tools); 4.7 ms on the server. See [Flagged queries](#flagged-queries-and-remedies) |
| `get_tool` | fast-path | — | — | ok | PK |

### `src/entmoot/fangorn/entmoot/infrastructure/persistence/postgres_store.py`

| Function | Class | Worst @1x | Worst @0.1x | Verdict | Notes / remedy |
|---|---|---|---|---|---|
| `get` | fast-path | — | — | ok | PK |
| `get_including_deleted` | fast-path | — | — | ok | PK |
| `save` | fast-path | — | — | ok | PK existence check + insert |
| `update` | fast-path | — | — | ok | PK |
| `restore` | fast-path | — | — | ok | PK |
| `delete` | fast-path | — | — | ok | PK soft-delete |
| `list_agents` | fast-path | — | — | ok | No LIMIT, but bounded by the agent count (system templates plus workspace agents: tens) |
| `log_execution` | fast-path | — | — | ok | PK upsert of one record |
| `update_execution` | fast-path | — | — | ok | PK |
| `get_execution` | fast-path | — | — | ok | PK |
| `list_executions` | potentially-slow | 232 ms | 26 ms | ok | 18 ms for the first page; the deep `OFFSET` (~25k rows) costs 232 ms. Keyset paging later if history grows |

### `src/entmoot/fangorn/entmoot/infrastructure/persistence/session_store.py`

| Function | Class | Worst @1x | Worst @0.1x | Verdict | Notes / remedy |
|---|---|---|---|---|---|
| `create_chat` | fast-path | — | — | ok | PK insert |
| `ensure_session` | fast-path | — | — | ok | PK upsert |
| `get_chat` | fast-path | — | — | ok | PK, plus the owner and workspace predicates |
| `claim_chat` | fast-path | — | — | ok | `ensure_session`'s PK upsert, then a PK `EXISTS` on owner and workspace |
| `list_chats` | fast-path | 1.7 ms | 1.2 ms | ok | `idx_sessions_updated` + LIMIT (timed as a control) |
| `update_chat` | fast-path | — | — | ok | PK |
| `delete_chat` | fast-path | — | — | ok | PK |
| `create_message` | fast-path | — | — | ok | PK insert + session touch |
| `save_message` | fast-path | — | — | ok | PK |
| `get_session_messages` | potentially-slow | 71 ms | 7.0 ms | ok | No LIMIT: 5,000 messages, ~20 MB. Then ~1 s of Python model building, which `command_timeout` does not see |
| `get_scoped_request_message` | fast-path | — | — | ok | PK join |
| `get_conversation_path` | potentially-slow | 87 ms | 8.9 ms | ok | Recursive walk of 5,000 parent links, one PK probe each |

### `src/entmoot/fangorn/entmoot/infrastructure/persistence/postgres_scripts.py`

| Function | Class | Worst @1x | Worst @0.1x | Verdict | Notes / remedy |
|---|---|---|---|---|---|
| `put` | fast-path | — | — | ok | PK upsert |
| `get` | fast-path | — | — | ok | PK |
| `get_by_name` | fast-path | — | — | ok | `idx_scripts_workspace_name` |
| `list` | potentially-slow | 3.4 ms | 2.1 ms | ok | `= ANY` + sort, LIMIT 100 |
| `list_scheduled` | potentially-slow | 1.3 ms | 0.8 ms | ok | Scheduler view across every workspace; partial index on `schedule_enabled` |
| `update_schedule` | fast-path | — | — | ok | PK compare-and-swap |
| `mark_run` | fast-path | — | — | ok | PK |
| `record_scheduled_failure` | fast-path | — | — | ok | PK `FOR UPDATE` in a CTE |
| `delete` | fast-path | — | — | ok | PK compare-and-swap |

### `src/entmoot/fangorn/entmoot/infrastructure/persistence/postgres_alerts.py`

| Function | Class | Worst @1x | Worst @0.1x | Verdict | Notes / remedy |
|---|---|---|---|---|---|
| `declare` | fast-path | — | — | ok | Unique-index upsert |
| `get` | fast-path | — | — | ok | PK |
| `list` | potentially-slow | 12 ms | 2.4 ms | ok | `= ANY` + sort, LIMIT 100 |
| `list_for_script` | fast-path | — | — | ok | `idx_alerts_script_name` prefix (workspace, script); one script's alerts |
| `_delete_by_id` | fast-path | — | — | ok | PK deletes |
| `delete_by_name` | fast-path | — | — | ok | `idx_alerts_script_name` |
| `list_feed` | fast-path | — | — | ok | Partial index `idx_alerts_alarming` + ack PK, LIMIT |
| `acknowledge` | fast-path | — | — | ok | PK upsert |

### `src/entmoot/fangorn/entmoot/infrastructure/persistence/offload_store.py`

| Function | Class | Worst @1x | Worst @0.1x | Verdict | Notes / remedy |
|---|---|---|---|---|---|
| `_store` | potentially-slow | 64 ms | 9.9 ms | ok | 8 MiB payload upload |
| `_retrieve` | potentially-slow | 13 ms | 1.8 ms | ok | 8 MiB payload download |

### `src/entmoot/fangorn/entmoot/infrastructure/persistence/postgres_llm_settings.py`

| Function | Class | Worst @1x | Worst @0.1x | Verdict | Notes / remedy |
|---|---|---|---|---|---|
| `get` | fast-path | — | — | ok | Singleton row |
| `update` | fast-path | — | — | ok | Singleton `FOR UPDATE` + history insert |
| `history` | fast-path | — | — | ok | PK descending + LIMIT |
| `_append_history` | fast-path | — | — | ok | Insert |

### `src/entmoot/fangorn/entmoot/infrastructure/persistence/postgres_model_catalog.py`

| Function | Class | Worst @1x | Worst @0.1x | Verdict | Notes / remedy |
|---|---|---|---|---|---|
| `load` | fast-path | — | — | ok | PK |
| `save` | fast-path | — | — | ok | PK upsert |
| `update` | fast-path | — | — | ok | PK `SELECT … FOR UPDATE`, then a PK update or insert, in one transaction (`fork#23`). A concurrent refresher waits on the row lock inside its 10 s budget; the holder runs only the in-memory merge between its two statements |

### `src/entmoot/fangorn/entmoot/infrastructure/persistence/postgres_skills.py`

Not measured: added after the audit, on tables an admin curates by hand (tens
of rows, each body capped by `ENTMOOT_SKILL_*_MAX_CHARS`).

| Function | Class | Worst @1x | Worst @0.1x | Verdict | Notes / remedy |
|---|---|---|---|---|---|
| `list_all` | fast-path | — | — | ok | Whole `skills` table, ordered by PK |
| `list_enabled` | fast-path | — | — | ok | Whole `skills` table, filtered, ordered by PK |
| `get` | fast-path | — | — | ok | PK |
| `reset` | fast-path | — | — | ok | PK `SELECT … FOR UPDATE` then a PK update |
| `delete` | fast-path | — | — | ok | PK |
| `seed_builtins` | fast-path | — | — | ok | Startup only: advisory lock, whole-table `FOR UPDATE`, PK writes (see [Lock waits](#lock-waits-the-measurements-do-not-cover)) |
| `_insert` | fast-path | — | — | ok | Insert |
| `_refresh` | fast-path | — | — | ok | PK update |

### `src/entmoot/fangorn/entmoot/infrastructure/persistence/postgres_context_blocks.py`

Not measured: added after the audit; admin-curated rows whose combined enabled
body is capped by `ENTMOOT_CONTEXT_MAX_CHARS`.

| Function | Class | Worst @1x | Worst @0.1x | Verdict | Notes / remedy |
|---|---|---|---|---|---|
| `list_all` | fast-path | — | — | ok | Whole `context_blocks` table, sorted |
| `list_enabled` | fast-path | — | — | ok | Whole `context_blocks` table, filtered, sorted |
| `get` | fast-path | — | — | ok | PK |
| `create` | fast-path | — | — | ok | Insert, after `_check_budget` |
| `update` | fast-path | — | — | ok | PK read, then `_check_budget` and a PK update |
| `delete` | fast-path | — | — | ok | PK |
| `_check_budget` | fast-path | — | — | ok | Advisory lock, then `SUM` over the small table (see [Lock waits](#lock-waits-the-measurements-do-not-cover)) |

### `src/entmoot/fangorn/entmoot/infrastructure/persistence/postgres_system_prompts.py`

Not measured: added after the audit; one row per built-in agent.

| Function | Class | Worst @1x | Worst @0.1x | Verdict | Notes / remedy |
|---|---|---|---|---|---|
| `get` | fast-path | — | — | ok | PK |
| `put` | fast-path | — | — | ok | PK insert `ON CONFLICT DO NOTHING`, else a revisioned PK update |
| `delete` | fast-path | — | — | ok | PK + revision |
| `_revision` | fast-path | — | — | ok | PK |

### `src/entmoot/fangorn/entmoot/infrastructure/persistence/postgres_tool_settings.py`

Not measured: added after the audit; one singleton row plus an append-only
history an admin writes by hand.

| Function | Class | Worst @1x | Worst @0.1x | Verdict | Notes / remedy |
|---|---|---|---|---|---|
| `get` | fast-path | — | — | ok | Singleton row |
| `update` | fast-path | — | — | ok | Singleton `FOR UPDATE`, a revisioned upsert, then a history insert, in one transaction |
| `history` | fast-path | — | — | ok | PK descending + LIMIT/OFFSET over admin edits |

### `src/entmoot/fangorn/entmoot/infrastructure/persistence/postgres_workspace_skills.py`

Not measured: added after the audit; rows a workspace owner curates by hand,
capped per workspace by `ENTMOOT_WORKSPACE_SKILLS_MAX`.

| Function | Class | Worst @1x | Worst @0.1x | Verdict | Notes / remedy |
|---|---|---|---|---|---|
| `list_all` | fast-path | — | — | ok | One workspace's rows on the `(workspace_id, name)` PK, ordered by it |
| `list_enabled` | fast-path | — | — | ok | One workspace's rows on the PK, filtered |
| `get` | fast-path | — | — | ok | PK |
| `create` | fast-path | — | — | ok | Per-workspace advisory lock, a capped `count(*)` of the workspace's rows, then a PK insert (see [Lock waits](#lock-waits-the-measurements-do-not-cover)) |
| `delete` | fast-path | — | — | ok | PK |

### `src/entmoot/fangorn/entmoot/infrastructure/persistence/revisioned_update.py`

| Function | Class | Worst @1x | Worst @0.1x | Verdict | Notes / remedy |
|---|---|---|---|---|---|
| `update_at_revision` | fast-path | — | — | ok | Compare-and-swap PK update; on a miss, a PK read of the current revision |

### `packages/roots/mlops/fangorn/roots/mlops/capabilities/store.py`

| Function | Class | Worst @1x | Worst @0.1x | Verdict | Notes / remedy |
|---|---|---|---|---|---|
| `list_all` | potentially-slow | 13 ms | 4.9 ms | ok | Every capability in every workspace (startup tool rebuild), no LIMIT |
| `list_for_workspace` | fast-path | — | — | ok | `idx_capabilities_workspace`; a workspace has few capabilities |
| `get` | fast-path | — | — | ok | Unique `(workspace_id, name)` |
| `upsert` | fast-path | — | — | ok | Unique-key upsert |
| `delete` | fast-path | — | — | ok | Unique key |
| `_unchanged` | fast-path | — | — | ok | Unique `(workspace_id, name)` `FOR UPDATE`, then a PK read of the active version; waits only on a concurrent registration of the same capability |
| `list_versions` | fast-path | — | — | ok | Unique `(workspace_id, name)` join to `capability_versions` on the `(capability_id, version)` unique index; a capability has few versions |
| `endpoints_in_use` | potentially-slow | — | — | ok | `UNION` of every published capability's endpoint, every candidate's and every version's retired within the drain (endpoint reaper), no LIMIT; the same scan as `list_all` plus the partial `idx_capability_versions_candidate_endpoints` and `idx_capability_versions_retired_at`, unmeasured |
| `endpoint_users` | fast-path | — | — | ok | Added after the audit, unmeasured: one workspace's capabilities and candidates on one endpoint (`idx_capabilities_workspace`, the partial candidate index) |
| `drained_endpoints` | fast-path | — | — | ok | Added after the audit, unmeasured: a `retired_at` window on the partial `idx_capability_versions_retired_at`, grouped by endpoint; every workspace (endpoint reaper), bounded by the window |
| `name_taken_elsewhere` | fast-path | — | — | ok | Added after the audit, unmeasured: `EXISTS` on the `uq_capabilities_canonical_name` expression index |
| `fail_candidates` | fast-path | — | — | ok | Added after the audit, unmeasured: one workspace's candidates on a deleted endpoint, then PK `FOR UPDATE` and delete of the capabilities left empty; waits only on a candidate being added to the same capability |
| `add_candidate` | fast-path | — | — | ok | Added after the audit, unmeasured: unique-key insert `ON CONFLICT DO NOTHING`, else a unique-key `FOR UPDATE`, then one version insert numbered by `MAX(version)` over the capability's few versions |
| `_matching_candidate` | fast-path | — | — | ok | Added after the audit, unmeasured: one capability's candidates on one endpoint |
| `get_version` | fast-path | — | — | ok | Added after the audit, unmeasured: unique `(workspace_id, name)` join on the `(capability_id, version)` unique index |
| `_insert_owned` | fast-path | — | — | ok | Added after the audit, unmeasured: the capability insert in a savepoint; on a canonical-name violation, one lookup on the `uq_capabilities_canonical_name` expression index |
| `record_evaluation` | fast-path | — | — | ok | Added after the audit, unmeasured: the same lookup `FOR UPDATE OF v`, then a PK update; waits only on a concurrent evaluation of the same version |
| `publish_candidate` | fast-path | — | — | ok | Added after the audit, unmeasured: the `get_version` lookup `FOR UPDATE OF v`, a PK `FOR UPDATE` of the capability, then PK updates (retire, activate, copy); waits only on a concurrent publish or failure of the same capability |

## Flagged queries and remedies

### `get_lineage_for_dataset`: exceeds; rewrite it, do not raise its timeout

| Case (depth 10 unless noted) | Statements, in order (ms) @1x | Call @1x | Worst @0.1x |
|---|---|---|---|
| hub, `both`, depth 3 | 4,563 / 48 / 76 / 282 | 5.4 s | 83 ms |
| hub, `both` | **42,925** / 51 / 94 / 161 | 74 s | 1.13 s |
| mid-graph, `both` | **25,580** / 77 / **30,850** / 168 | 57 s | 827 ms |
| mid-graph, `descendants` | 5.9 / 1.0 / 1.5 / 2.3 | 14 ms | 1.3 ms |
| newest, `ancestors` | 5.7 / 1.1 / 16.5 / 1.9 | 28 ms | 3.9 ms |

There are two causes, and neither is a missing index:

1. **The recursive CTE de-duplicates on `(dataset_id, invocation_id, depth)`,
   not on the dataset.** When a dataset is reached through k invocations, it is
   expanded k times at every depth. The hub has ~1,200 consumers. At depth 3 its
   walk emits 50k path rows for 16k distinct datasets and reads 8M buffers.
2. **`both` alternates direction at every hop**: down to a consumer, up to that
   consumer's other inputs, down again. So it explores the dataset's whole
   connected component instead of its ancestors plus its descendants. One link
   to a shared reference dataset pulls in everything else that used it, which
   is why an ordinary dataset blows up as well. The same graph walked one way
   (`ancestors`, `descendants`) takes milliseconds.

The edge query that follows (`invocation_id = ANY($2) AND dataset_id = ANY($3)`,
with tens of thousands of ids in each array) then becomes a seq scan: 30.8 s in
the mid-graph case.

**Remedy.** Rewrite the traversal in a follow-up issue (lineage UI, outside
`fork#17`–`fork#19`; no issue exists yet, see
[Follow-ups that need an owner](#follow-ups-that-need-an-owner)). Use a
breadth-first walk with a visited set keyed by dataset. Treat
`both` as the union of an `ancestors` walk and a `descendants` walk, not an
alternating walk. Fetch edges by the reachable invocation set, joined rather
than passed as two large arrays. **Give it no per-call `timeout=` override.**
Today a single call holds a pool connection for a minute, and five concurrent
lineage-panel opens exhaust a five-connection xylem pool. Under the 10 s default
it fails fast. How far today's data is from that cliff is **not known** (see
below): the seeded graph took 1.1 s at 0.1x, but a dev workspace with a busier
shared dataset could already exceed 10 s on the lineage panel's default request
(`direction=both`, `depth=10`). So the REST route (`depth` default 10, `le=50`)
must translate the timeout into a 503 or 504 with a message, not a 500, before
the default reaches the xylem pool (`fork#18`).

#### The lineage shape is assumed, not measured

Only the dataset count in the seed comes from real data (`fork#11`'s 1,850 per
workspace). The lineage topology is invented: about 2.5 edges per dataset, 1–2
inputs drawn from the last 50 outputs, and a hub read by 3% of invocations
(`HUB_DATASET` and the `dataset_lineage (inputs ...)` seed step in
`db_timeout_audit.py`). The traversal's cost follows the graph's shape, not its
row count (10x the rows cost 38x the time, and one link to the hub pulls in the
whole connected component), so the gap between 1.1 s and 10 s depends mostly on
the assumed hub degree (~120 consumers at 0.1x, ~1,200 at 1x). Nobody has
counted it on a deployed environment.

Before the 1.1 s figure is quoted as today's headroom, take read-only counts
from dev (as `xylem_user`, `search_path=xylem`) and compare them with the seed:

```sql
-- Edges and datasets per workspace (seed: ~2.5 edges per dataset).
SELECT workspace_id, count(*) AS edges, count(DISTINCT dataset_id) AS datasets
FROM dataset_lineage GROUP BY workspace_id ORDER BY edges DESC LIMIT 10;

-- Highest consumer in-degree (seed hub: ~120 at 0.1x, ~1,200 at 1x).
SELECT workspace_id, dataset_id, count(*) AS consumers
FROM dataset_lineage WHERE direction = 'input'
GROUP BY workspace_id, dataset_id ORDER BY consumers DESC LIMIT 10;
```

The size of the largest connected component is what `direction=both` actually
walks; the cheapest way to get it is to time the real call
(`get_lineage_for_dataset(ws, <top dataset above>)`) against a restored
snapshot, not against the live database. If the top in-degree is well below the
seed's, the 0.1x figure is an upper bound; if it is above, rerun the audit with
a matching hub before relying on it.

### `search_datasets`: watch; no action for the rollout

The full-text path normalises scores with `MAX(raw_score)` over every match
(`max_score` CTE), so it ranks every matching row in the readable workspaces
before taking the page. A term that occurs in every row costs 1.0 s at 40k rows.
An AND miss that falls back to OR runs both statements, at 10 ms and 1.46 s. Cost
grows linearly with matches, so about 7x headroom remains under the default. If
the catalogue grows another order of magnitude, cap the ranked set (rank the
top N by `ts_rank_cd`, then normalise within it) rather than raising the timeout.

### `list_tools`, `list_curated_tools`, `_blend_semantic`: ok, but the cost is the client decoding embeddings

With semantic search on, every tool row carries a 1,024-float jsonb embedding
(~10 kB). `list_tools` takes 4.3 ms on the server and 687 ms in the client:
transfer plus the jsonb codec's `json.loads` of 5,000 vectors (decoding alone
measured ~300 ms). These were measured with `SELECT *`, which pulled the
embedding into `list_tools`, `list_curated_tools`, `get_tool` and the curation
reads although none of them uses it. Not a timeout risk, but `fork#12`'s shared codec
made it event-loop time on a hot path, so `fork#12` now names the columns
(`_TOOL_COLUMNS`) and leaves `embedding` out. `_blend_semantic` does need the vectors. It stays
under 1 s at 5k tools, and moving scoring to the server (pgvector) is the remedy
if the catalogue grows. With semantic search off (the default), embeddings are
NULL and these costs disappear.

### Lock waits the measurements do not cover

The session and offload stores run `CREATE TABLE IF NOT EXISTS` and
`CREATE INDEX IF NOT EXISTS` at startup (`_ensure_schema`). The session store is
built in both the API (`api/main.py`) and the worker (`worker_main.py`); the
offload store only in the worker, so the `offloaded_payloads` risk is a worker
pod start, not an API one. A probe against
PostgreSQL 17 showed that `CREATE TABLE IF NOT EXISTS` on an existing table
returns immediately, but **`CREATE INDEX IF NOT EXISTS` on an existing index
still takes a SHARE lock**. It blocks behind any open write transaction on
`messages` (API and worker starts) or `offloaded_payloads` (worker starts), and
new writers queue behind it. With the 10 s default, a pod start would fail there
instead of hanging. `fork#21` removed this DDL: both stores now only check, at
startup, that their tables exist (`heartwood.db.assert_tables_exist`, a
`to_regclass` lookup that takes no lock), and dbmate owns the schema.

Two agent-context writes serialise on a transaction-scoped advisory lock:
`PostgresSkillStore.seed_builtins` (every API start, so concurrent replicas seed
one at a time) and `PostgresContextBlockStore._check_budget` (each context block
save). Each holder runs only a few PK statements on a small table before it
commits, so a waiter's 10 s budget is spent on lock time, not query time.

## Recommendations

### `#17` (entmoot): one pool per process, factory defaults, no overrides

- **Timeout:** keep the 10 s default. The slowest entmoot statement at 10x
  volume is 232 ms (`list_executions` at a deep `OFFSET`). No per-call override
  is needed. The worker and scheduler run the same store classes, so the verdict
  covers them too.
- **Scope:** three entrypoints each open their own pools today, and none opens
  all seven store pools. `fork#17` names only `api/main.py`; the worker and scheduler
  need the same one-pool-per-process change and the same factory timeouts, or
  they keep timeout-free pools:

  | Entrypoint | Pools today (`max_size`) | Total |
  |---|---|---|
  | `src/entmoot/fangorn/entmoot/api/main.py` | `PostgresAgentStore` 10, `PostgresSessionStore` 5, `PostgresScriptStore` 5, `PostgresAlertStore` 2, `PostgresLLMSettingsStore` 2, `PostgresModelCatalogStore` 2, `PostgresSkillStore` 0, `PostgresContextBlockStore` 0, `PostgresSystemPromptStore` 0, `PostgresToolSettingsStore` 0, `PostgresWorkspaceSkillStore` 0 | 26 |
  | `src/entmoot/fangorn/entmoot/worker_main.py` | `PostgresAgentStore` 10, `PostgresLLMSettingsStore` 2, `PostgresSessionStore` 5, `PostgresOffloadStorage` 2, `PostgresScriptStore` 5, `PostgresAlertStore` 2, `PostgresSkillStore` 0, `PostgresContextBlockStore` 0, `PostgresToolSettingsStore` 0, `PostgresWorkspaceSkillStore` 0 | 26 |
  | `src/entmoot/fangorn/entmoot/scheduler_main.py` | `PostgresScriptStore` 2 | 2 |

  The agent-context stores (skills, workspace skills, context blocks, base
  prompts) and the tool-settings store were added after the consolidation and never had a pool of their own, hence 0.
  The API has no offload pool; `PostgresOffloadStorage` exists only in the
  worker. Beyond `fork#17`'s five, the API also opens `PostgresLLMSettingsStore` and
  `PostgresModelCatalogStore` pools (`db_llm_settings_pool_size`,
  `db_model_catalog_pool_size`, both 2). The worker builds its agent and
  session stores with the constructor defaults (10 and 5), not
  `db_agent_pool_size` / `db_chat_pool_size`, and the scheduler hard-codes 2.
- **Sizing:** use `min_size=2` (the highest floor today, the agent store's) in
  the API and the worker. For `max_size`, `db_agent_pool_size` (10) is enough
  as far as statement duration goes: no entmoot statement holds a connection
  longer than a quarter second. The scheduler's single tick needs only its
  current 2. Pick the final values from replica counts per deployment (API,
  worker, scheduler) against RDS Proxy limits, not from this audit.
  `packages/infrastructure/helm/tests/test_postgres_pool_sizing.py` pins the
  per-store sizes and changes with the consolidation.
- **Startup DDL:** `_ensure_schema` in the session store (API and worker) and
  the offload store (worker only) could wait on a SHARE lock (see
  [Lock waits](#lock-waits-the-measurements-do-not-cover)). `fork#21` removed it.

### `#18` (xylem): one shared pool

**Decision (implemented in `fork#18`): one pool.** `XylemResources` builds a single
pool with `heartwood.db.build_pool(dsn, search_path="xylem", min_size=2,
max_size=postgres_pool_size, iam_auth, region, application_name="xylem")` and
injects it into `PostgresMetadataStore`, `PostgresServerRegistry` and
`PostgresLineageStore`; the stores no longer create or close a pool. No
per-call `timeout=` overrides were added. `GET /lineage/{dataset_id}` answers a
command or statement timeout with a 504 and a message (retry with a smaller
depth or one direction) rather than a 500, and refuses a traversal with a 503
once `XYLEM_LINEAGE_MAX_CONCURRENT_TRAVERSALS` are already running.

- **The audit gives no reason to keep two pools.** Both read
  `XYLEM_POSTGRES_POOL_SIZE` today, so there is no existing `max_size`
  difference to preserve. Neither needs a different `command_timeout`: every
  registry statement finishes under 0.7 s even with embeddings on, and registry
  traffic (refresh, curation, admin views) is infrequent. The only xylem query
  that exceeds 10 s is on the metadata side (lineage, which already shares the
  metadata pool), and its remedy is a rewrite, not a longer default. So: one
  pool from the factory, `min_size=2` (the registry's floor),
  `postgres_pool_size` as `max_size`, and the 10 s default.
- **Capacity is kept; isolation is replaced by a cap.** The two pools each had `max_size`
  `postgres_pool_size` (5), so a worker could hold 10 connections. One pool at
  5 would halve that, so the `XYLEM_POSTGRES_POOL_SIZE` default moves from 5
  to 10: the same per-worker ceiling as before, so the RDS Proxy / Aurora
  budget does not change. `test_postgres_pool_sizing.py` now models xylem as
  that one pool, and `TestPoolDefinitionsMatchCode` pins its default to
  `XylemConfig`. What is given up is the registry's isolation. The registry
  is on the hot path of every gateway tool call
  (`InvocationService` → `registry.get_server`), and it now competes with
  lineage traversals for the same connections. `get_lineage_for_dataset`
  holds one connection across four statements, each bounded by the 10 s
  `command_timeout`, so one request can hold a connection for up to about
  40 s, and `pool.acquire()` has no timeout. Ten concurrent slow lineage
  requests can therefore stall tool invocations until they time out, where
  before five could stall only metadata. This is accepted because before `fork#18`
  a lineage call had no timeout at all and could hold its connection for a
  minute or more; the 10 s bound makes the coupling finite, and the traversal
  rewrite removes the slow statements. The coupling is also capped rather
  than left to load: `PostgresLineageStore` lets at most
  `XYLEM_LINEAGE_MAX_CONCURRENT_TRAVERSALS` (default 2) traversals hold a
  connection at once per process, and a request that finds every slot taken
  for 2 s gets a 503 with `Retry-After`. Slow lineage can therefore hold at
  most two of the ten connections, and tool calls keep the other eight. Pool
  waits elsewhere still have no `acquire` timeout.
- **No per-call overrides.** In particular, do not give `get_lineage_for_dataset`
  a longer timeout. Track the rewrite as its own issue.
- **Depends on the lineage route's 503/504 handling (or the rewrite).** The
  1.1 s seen at 0.1x is synthetic topology, not today's data (see
  [The lineage shape is assumed](#the-lineage-shape-is-assumed-not-measured)),
  so it cannot show that the default is safe for the lineage panel today. `fork#18`
  may land before the rewrite only once a lineage `TimeoutError` reaches the
  client as a 503/504 with a message rather than a 500; ship that handling with
  `fork#18` or before it. Taking the dev counts above would show whether the panel's
  default request is at risk on day one.
- Optional cleanup that this audit found but that is not required for `fork#18`: cap
  the ranked set in `search_datasets` if the catalogue grows. (The other one,
  keeping `embedding` out of the tool reads, landed with `fork#12`.)

### `#19` (roots): adopt the factory as planned

Nothing is flagged. The slowest capabilities statement is `list_all` at 13 ms
for 500 capabilities, and the rest are unique-key operations. Use the 10 s
default and no overrides.

## Follow-ups that need an owner

No issue tracks these yet, and the agents that found them could not create one.
Each needs an issue before the epic closes, or it has no owner.

- **Lineage traversal rewrite** (from
  [`get_lineage_for_dataset`](#get_lineage_for_dataset-exceeds-rewrite-it-do-not-raise-its-timeout)).
  `fork#18` ships only guard rails (a timeout reaches the client as a 504, and a cap
  on concurrent traversals answers 503 beyond it). The lineage panel's default
  request
  (`direction=both`, `depth=10`) still fails at 10 s on a busy graph instead of
  answering.
- **Dataset retention**: the GC sweep is unchanged by this epic. Its scope —
  what counts as disposable, who sets the TTL, and whether expiry drops data
  or rows — is being redesigned separately (a global TTL set by a platform
  admin, expiring data while keeping the catalogue row and lineage).
