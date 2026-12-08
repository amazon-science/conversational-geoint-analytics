# Scripts and alerts move to entmoot; roots-aspen is deleted

> **Status:** Shipped — except the phase-2 drop of `xylem.scripts` /
> `xylem.alerts`, which is deliberately a LATER deploy (see §5, story G)
> **Component:** Entmoot, Xylem, Roots, Warden, Heartwood, UI, Infrastructure
> **Author:** Platform Team
> **Created:** 2026-08-10
> **Supersedes (in part):** [aspen-plans-as-code](./aspen-plans-as-code.md) — the
> flat-script model is unchanged; only *where it lives* changes
> **Resolves:** `upstream#784` (throughput half), `upstream#776` (overlap guard), `upstream#777` (constant
> placement half) · **Follow-ups:** `upstream#784` (sandbox-worker fleet), `upstream#792`, `upstream#777`, `upstream#706`

## 1. What we are doing right now

A script row moves from `xylem.scripts` to `entmoot.scripts`, the monitors its
runs declare move from `xylem.alerts` to `entmoot.alerts`, and the `roots-aspen`
MCP server is **deleted** — its nine verbs become in-process handlers in the
service that now owns the state.

The flat-script model itself does not change, and neither does the SDK an author
writes: `scripts.write(...)`, `alerts.alarm(...)` and their siblings are
untouched, so **stored script bodies keep working verbatim** — script code names
SDK verbs, never tool names.

The tool names DO change: `roots-aspen_SaveScript` becomes
`entmoot-local_SaveScript`, and likewise for the other eight. Naming a verb after
a server that no longer exists is a trap for the next reader — it sends them
looking for a deployment that was deleted, and it made the trace span's
`mcp.server` disagree with the tool name for no reason. `entmoot-local` matches
the existing `<server-id>_<Tool>` convention (cf. `entmoot-internal_`), matches
the span, and is the honest answer to "where did this run?".

This was affordable only because the names are now declared **once**, in
`domain/local_tool_suites.py` (see §3), rather than in three hand-maintained
copies. The surfaces that carry them — the SDK modules, the invoker's deny-list,
the eval datasets' `expected_tools` — are updated in this change; a stale
`expected_tools` entry can never match and would quietly drag the eval score.

**Why now.** Three defects, all structural rather than incidental:

1. **A dependency-flow inversion.** roots-aspen called entmoot. Every
   roots→entmoot reference in the repo lived in that server, and the project's
   layering rule (roots and xylem must not invoke entmoot) was therefore stated
   but not true. `src/roots/AGENTS.md` even documented aspen as the sanctioned
   exception.
2. **Hops to reach local state.** A sandbox call to `scripts.write` travelled
   entmoot → xylem gateway → roots-aspen → xylem. `scripts.invoke` was worse: out
   to another service, which POSTed entmoot's *own* execution API and then polled
   it over HTTP — a round trip back to the worker that started it. The worker also
   paid a `GET /scripts/{id}` before **every** run, and stamped run telemetry over
   HTTP using a service token minted purely to authenticate back to xylem.
3. **A throughput ceiling that made fan-out impossible.**
   `ScriptExecutor` owned a `ThreadPoolExecutor(max_workers=1)`, so N concurrent
   script jobs ran strictly serially no matter how many slots the worker handed
   out. Under a scheduler fan-out the surplus aged in the queue until delivery
   retries began redelivering work that had never failed.

**How we are measuring it.**

| Signal | Measurement | Result |
|---|---|---|
| Layering holds | import-linter contracts, now including a NEW roots contract | roots→entmoot **0** (was 5 files); roots 2/2, entmoot 3/3, xylem 4/4 kept |
| Regression surface | Python unit suite + UI (jest + vitest) + helm + CDK | 7291 Python, 4337 UI app, 229 UI core, 185 helm, 212 CDK — green |
| Hops removed | Callers of `fetch_script` / `mark_script_run` / aspen tools | zero remaining; both client methods deleted |
| Behaviour under adversarial use | `scripts_adversarial` + `alerts_adversarial`, live cluster | **100% / 4.36** and **88% / 4.43** (clean workspace) — see §5 |
| Scheduled runs actually fire | `capabilities/aspen/` on a review env | **20/20** live, after the Pod Identity fix in §4 |

## 2. What we plan to do next, and how we will measure it

| # | Item | Measurement of done |
|---|---|---|
| 1 | **Drop the xylem tables** (a later deploy, deliberately not this MR) | `xylem.scripts` / `xylem.alerts` gone after the copy is verified in place |
| 2 | **`upstream#784`** — dedicated sandbox-worker fleet | Sandbox capacity scales independently of agent-orchestration capacity; the executor no longer creates a sandbox in-process |
| 3 | **`upstream#792`** — process isolation once, for both paths | Hard kill, rlimits, and credential wipe apply to chat AND scripts |
| 4 | **`upstream#776` remainder** — minimum interval + volume cap | A workspace cannot exceed its scheduled-script cap (the overlap guard half ships here) |
| 5 | **`upstream#777` remainder** — consume the SDK version stamp | An incompatible script is quarantined before it fires, not discovered at 3am |
| 6 | **`upstream#706`** — validate without executing | A malformed script is rejected with an actionable message and leaves no artifact |

## 3. End-state design

**One owner per concern.** Xylem owns data — the catalogue, datasets, lineage, the
tool gateway. Entmoot owns execution — agents, runs, and now the durable
user-authored code those runs execute plus the state they declare. The test that
settles which side a table belongs on is *who reads it*: every reader of a script
row is an execution component, and its run history was already here
(`execution_records.script_id`).

**The relationship becomes enforceable.** `alerts.script_id` was an unenforced
string pointing at another service's table, so deleting a script left monitors
behind as permanently-stale cards nothing would ever update again. Co-located, it
is a foreign key with `ON DELETE CASCADE` — cleanup by construction rather than by
a reaper.

**One submission path.** A run is a `script_id` on the Valkey stream, claimed by a
worker, whether it came from the scheduler or from `scripts.invoke`. That is the
shape `upstream#784` wants; what remains is moving the sandbox itself out of the executor
process.

**Local tools are a transport, not a bypass.** The in-process handlers dispatch
inside `SDKToolInvoker`'s existing bridge — the one point every sandbox call
already funnels through — so the deny-list, the `upstream#611` thrash guards, the call log
the SEADS extractor drains, and the ToolCall/ToolReturn stream events all still
apply. A local tool is indistinguishable from a remote one to everything except
the network.

## 4. Most seriously impacted parts of the codebase

| Area | Impact |
|---|---|
| `entmoot.scripts` / `entmoot.alerts` + their stores | New system of record. The copy preserves script ids because a delegation grant is bound to `resource_id` = the script id — re-keying would orphan every grant and silently stop every schedule |
| `roots-aspen` | **Deleted**: server, 9 tools, tests, Helm deployment, gateway route, registration, entry point |
| `application/local_tools/` | The 9 verbs as composable suites over one verb table in `domain/local_tool_suites.py`, which is also what the SDK modules and the invoker's deny-list derive from. `ExecuteScript` enqueues onto Valkey so the fleet runs it, but the CALL blocks for a terminal status — that is the contract `scripts.invoke` advertises, and returning early cost the agent its turn |
| `application/script_scheduling.py` | Grant rotation moves server-side. The xylem endpoint took `schedule_context` + `expected_grant_id` from the caller, so the delegation lifecycle was driven from outside the service owning the row |
| `entmoot` scheduler | Discovery is paged indexed reads over the local store, no HTTP. Adds the `upstream#776` overlap guard. **No fallback**: a missing DSN raises rather than silently returning an empty due-list |
| `ScriptExecutor` | Pool sized to `worker_concurrency` (was 1) |
| Warden client | Gains typed `create_delegation_grant` / `revoke_delegation_grant`; aspen used raw httpx |
| UI client | Script + alert methods move to `EntmootClient`; the four write verbs become REST instead of `gateway.invokeTool`, deleting a JSON-scraper over tool-result text |
| xylem | Stops serving `/scripts` and `/alerts` entirely |

**Review outcomes, recorded rather than lost.**

1. *Layering* (resolved for entmoot, and now ENFORCED). roots→entmoot is zero,
   and `src/roots` gained its first import-linter contracts — the absence of any
   was why a roots server holding a live entmoot client had only prose against it.
   roots→xylem over HTTP remains, in two shapes no import contract can see:
   roots-artifacts doing catalogue CRUD against `/api/v1/datasets`, and
   roots-capabilities posting one refresh callback to the gateway. Pre-existing and
   out of scope here; tracked as `upstream#829`.
2. *Version constant placement* (**`upstream#777`**, placement half resolved).
   `SANDBOX_SDK_VERSION` sat in heartwood only because roots stamped it while
   entmoot owned the SDK namespaces and neither could import the other. Both sides
   are now one package, so it lives in
   `entmoot/infrastructure/sandbox/sdk_version.py`, beside the registry whose
   surface it versions, and the shared foundation no longer carries another
   service's contract version. Consuming the stamp is still `upstream#777`.
3. *Duplicate poll* (resolved by omission). Aspen's `GetExecutionStatus` was not
   reproduced: `entmoot-internal_GetExecutionStatus` already reads the same Valkey
   hash. The duplication was invisible only while the two lived in different
   services.

## 5. Build plan and functionality per story

| Story | Ships | Functionality gained |
|---|---|---|
| **A — domain + stores + migrations** (this MR) | `entmoot.scripts`, `entmoot.alerts`, both stores, the FK, the id-preserving copy | Scripts and monitors live where they are executed; a monitor cannot outlive its script |
| **B — REST surface** (this MR) | `/scripts`, `/alerts` on entmoot; server-side grant rotation | The viewport and the agent reach one owner; callers stop constructing delegation contexts |
| **C — in-process verbs** (this MR) | `LocalToolHandler` + `ILocalToolHandler` port | The four-hop round trip is gone; guards still apply |
| **D — hot path + safety** (this MR) | Local reads in worker/scheduler, pool sizing, overlap guard | Fan-out is something the fleet burns off, not a self-DDOS |
| **E — delete roots-aspen** (this MR) | Server, tools, Helm, route, entry point | The layering rule is true, not aspirational |
| **F — UI + xylem teardown** (this MR) | Client cutover; xylem's script/alert code removed | One owner, no dual-read |
| **G — drop the old tables** (later deploy) | `DROP TABLE xylem.scripts` / `xylem.alerts` | The migration completes; rollback window closes |
| **H — sandbox-worker fleet** (`upstream#784`) | Sandboxes out of the executor process | Sandbox capacity decouples from orchestration capacity |

A–F are this MR and are mutually dependent: the stores without the REST surface
are inert, the REST surface without the UI cutover breaks the viewport, and
deleting roots-aspen without the in-process verbs breaks the agent. **G is
deliberately a separate deploy** — `dbmate up` applies every pending migration in
one job, so shipping the drop here would delete the source rows in the same deploy
that created the copy, destroying the rollback path.

**Verified on a live cluster.** The behavioural gates ran against a review
environment with a real LLM, not just in unit tests:

* `scripts_adversarial` **100% / 4.36** (baseline 100% / 4.45) and
  `alerts_adversarial` **88% / 4.43** on a clean workspace (baseline 100% / 4.50,
  itself flaky on esri credentials). Match the baseline's fixture before reading a
  delta — on a workspace holding 56 scripts and 20 monitors the same code scored
  62%.
* `capabilities/aspen/` **46 tests** converted to the new REST surface with every
  assertion preserved, and the scheduler suite **20/20** including
  `test_scheduled_script_auto_executes`, the one that fails when the CronJob cannot
  produce a run.

Getting the scheduler suite green found the defect this move introduced: the
scheduler now reads Postgres, and under IAM database auth its pod must mint an RDS
token — but its dedicated service account had no Pod Identity association, so every
tick died on `NoCredentialsError` while schedule creation, grant rotation, and
manual execution all kept passing. Fixed with an association per dedicated account,
confirmed by the pods going `Error` → `Completed` and the tick log showing the token
being minted.
