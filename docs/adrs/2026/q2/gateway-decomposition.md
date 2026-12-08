# Gateway decomposition — what the gateway owns and where it could move

> **Status:** Draft
> **Component:** Xylem / Platform
> **Last updated:** June 2026

## Why this document exists

`upstream!245` has landed: the monolithic `GatewayService` is decomposed into four focused
services in xylem (`ObjectCatalogueService`, `RegistryService`,
`DiscoveryService`, `InvocationService`), with unified `/api/v1/object` routes
and `allowed_server_ids` tool-group enforcement. That is the current baseline.
The gateway is no longer one undifferentiated thing — its responsibilities now
sit behind named, single-purpose service interfaces, all still co-located in the
platform.

The open question is what happens *next*, and we have in-flight drafts pulling in
two further directions — `upstream!281` and `upstream!296` (entmoot scopes discovery via SKILL.md and
moves some operations into in-process agent tools) and `upstream!247` (xylem absorbs
entmoot's API, entmoot becomes a headless worker, pointing toward a shared
executor fleet). These are not variations on one plan; they pull the gateway
toward different end states.

Underneath them is a recurring complaint from the team: the gateway is
"overhead that's hard to reason about" and "not how agents think in tool calls."
That complaint is real but **unmeasured**. Nobody has produced a trace, an eval
delta, or an error-rate number that isolates *what* is slow or confusing. This
ADR exists to (1) name precisely what the gateway does today, (2) lay the
candidate architectures side by side against a single rubric, (3) separate the
two agent-facing concerns the complaint conflates — tool **discovery** and tool
**invocation** — from the **invocation-topology** decision they get tangled with,
and (4) state what we must measure before we choose.

The case for co-location is made separately in
[agent-data-coupling](agent-data-coupling.md); this document scores that position
alongside the others rather than restating it.

## What the gateway actually does today

The complaint treats "the gateway" as one thing. It isn't. The gateway serves
two object classes across (at least) seven responsibilities:

| Responsibility | For **data** objects | For **tools** |
|---|---|---|
| **Discovery** | List/search workspace objects | Search the tool catalogue, present tool schemas to the model |
| **Invocation** | Read/query object data | Route a tool call to the right server, pass args, return result |
| **Registration** | Persist a new object + metadata | Register an MCP server + its tool definitions |
| **Lineage** | Record parent→child provenance edges | Attribute an output to the tool call that produced it |
| **Status** | Object lifecycle state machine (PENDING→COMPLETE→FAILED) | Server/tool health, availability |
| **Governance** | Workspace isolation, access grants, WorkspaceRef projection (strip `location`), audit | Tool-level access control, workspace-scoped tool visibility |
| **Introspection** | Schema, dimensions, row counts | Enumerate available tools/servers (workspace mount is introspectable post-split; the passthrough mount filters `ListTools` by workspace — the pre-split combined mount couldn't, with 19k+ tools) |

Every proposed change moves some subset of these cells to a different owner. The
disagreements are almost never about the whole grid — they're about *specific
cells*, and the conflict is obscured because we argue at the level of "the
gateway" instead of "who owns tool **invocation** vs who owns data
**registration**."

**The rubric this ADR uses:** score each candidate architecture by how it
handles each cell — who owns it, what guarantee it provides, and what new
failure mode (if any) it introduces.

## The candidate architectures

Each is described by *where each responsibility cell lives*, not by its file
count. The live decision is whether to stay at B (today) or move to C or D.
Option A — the pre-`upstream!245` monolith, where the gateway owned every cell in one
1633-line `GatewayService` with discovery and invocation sharing a single MCP
mount — is retained in the scoring matrix only as the "before" reference; it is
no longer on the table.

### B. Decomposed, co-located services — current baseline (`!245`, merged)

The gateway's responsibilities sit behind four named services
(`ObjectCatalogueService`, `RegistryService`, `DiscoveryService`,
`InvocationService`) with clean interfaces, all co-located in the platform.
Discovery enforces `allowed_server_ids` (tool-group boundaries); tool definitions
now carry `output_schema` for better selection accuracy. Entmoot still calls the
platform over HTTP per tool call.

- **Strength:** every governance-bearing cell is topologically enforced — if a
  call went through `InvocationService`, governance/lineage/registration happened
  by construction. The "multi-purpose gateway" confusion is resolved at the
  service-interface level. This is achieved with zero governance trade.
- **Weakness:** still a per-tool-call hop for invocation; the tool-discovery
  surface is not yet scoped down (the discovery improvement discussed under
  Concern 1 below); `GatewayService` remains as a deprecated facade pending
  cleanup.
- B is the reference point. C and D are evaluated by whether they improve on it
  on a measured axis relative to their respective costs.

### C. Skills + inline agent tools (`!281` / `!296`)

C scopes discovery via SKILL.md `allowed-tools` and moves *some* operations into
in-process `@tool` functions on the entmoot agent. Its scope has narrowed
materially since the MRs opened, so this scores the **current branch state**
(`feat/skills-migration` @ `84555198`), not the original proposal:

- **Data operations** (`ListWorkspaceDatasets`, `GetDatasetSchema`,
  `SearchDatasets`) still route through `IToolGateway.invoke_tool` —
  gateway-mediated, governance intact. The data-management SKILL.md's
  `allowed-tools` are gateway MCP tools, not inline writers.
- **Alerts and most plan ops** (`execute_plan`, `schedule_plan`, `delete_plan`)
  are thin `httpx` wrappers onto xylem `/api/v1/*` REST routes — gateway-mediated.
- The original raw-SQL access to xylem-owned tables (`datasources.py` reaching
  into `metadata_store._pool`) that the early review flagged is **gone** from the
  branch; remaining `asyncpg` use is entmoot's own agent/session stores, which is
  legitimately its domain.
- What remains genuinely inline-and-unmediated is narrow: `create_plan` builds a
  `PlanContent` in memory and never persists it (an open bug, per Steve's and
  code review — `execute_plan` can't find the plan), and entmoot's own
  internal tools (InvokeAgent / memory / status) dispatch via Valkey, which is
  entmoot's own state, not the data plane.

- **Strength:** SKILL.md scoping reduces the tool-discovery surface with no change
  to where invocation runs for the gateway-routed majority; the in-process path
  removes the hop where it is used.
- **Weakness:** where an op *is* inline (today: `create_plan`), governance shifts
  from *topologically enforced* to *conventionally enforced* — and the
  `create_plan` persistence bug is precisely what that shift permits (a write path
  that silently does nothing, caught by review rather than by structure). The risk
  is not "C bypasses everything" — the branch walked that back — but that the
  inline seam has no structural guarantee, so each future inline tool re-opens the
  "did it persist / did lineage fire?" question. The hook/lifecycle machinery to
  re-establish those guarantees in software is the cost this ADR flags as not yet
  examined.

### D. Shared worker fleet (extends `!247`)

The platform (xylem) is the coordinator and owns all *coordination* cells
(discovery, registration, lineage, status, governance, introspection). A
homogeneous, stateless worker fleet owns the **invocation** cell: it pulls
typed tool-call jobs off a stream, executes against the contract, and returns a
WorkspaceObject through the coordinator. Roots servers and entmoot workers
converge on the same primitive — a stateless executor that takes a typed job and
returns a governed result.

- **Strength:** invocation is jobifiable and elastically scalable; lineage is
  *observed* (the coordinator dispatched the job and received the result) rather
  than *declared*; governance stays topologically enforced because registration
  is how a job completes. Unifies the roots-vs-worker distinction.
- **Weakness:** the agent loop does not decompose into jobs at the same
  granularity as a tool call (a tool call is a pure function; an agent turn is
  stateful and holds context). Job-contract granularity is the open design
  problem: per-call jobs pay queue/serialization overhead; per-turn jobs push
  session state into the worker. This is the furthest-out option and the least
  specified.

## The two concerns the complaint conflates

With the options on the table, the developer complaint ("not how agents think")
decodes into two genuinely different problems that happen to both touch the
gateway — and that are routinely tangled with the topology choice between B, C,
and D.

### Concern 1 — discovery and dynamic toolset construction

How does an agent come to hold the *right* set of tools for the task? The failure
mode is the model picking the wrong tool, or being unable to find a relevant one,
because the surface is too wide (97 tools), poorly described, or structured as a
meta-tool indirection (`discover_tools → invoke`) that doesn't match how the model
reasons.

Keep two things distinct here. The **discovery/introspection cells** in the grid
above are the gateway's raw tool *inventory* — the searchable catalogue of what
exists. How that inventory is owned and exposed is topology-dependent (it moves
between B/C/D, and the matrix scores it per option). The **toolset-construction
layer** is what sits *on top* of that inventory: how a curated subset reaches any
single model call. That layer is where Concern 1 is actually solved, and it is
topology-independent — it can ride on B, C, or D unchanged.

This is a **context-engineering problem** — deciding what any single model call
gets to see — and it is addressable without moving the execution boundary. Two
forms of the same technique:

- **Scope within one agent.** Curate the tool/instruction subset a single model
  call sees. "Skills" (a SKILL.md file + an `allowed-tools` allowlist) is the
  Anthropic-branded instance of this; the underlying move — inject a curated
  instruction + tool subset into the prompt — is generic and portable to any
  model. No extra agent loop.
- **Partition across agents.** Give each subagent a domain-scoped context and
  expose it to a router as a single tool (the "agents-as-tools" / SME-subagent
  pattern). The router holds few tools; each subagent's context is its domain.
  True context isolation, at the cost of an extra model loop per delegation.

Both are substitutable answers to Concern 1, and both are orthogonal to the
invocation-topology question — either can sit on top of B, C, or D. They are not
mutually exclusive (a partitioned subagent can also scope its own tools). The
relevant trade is scope-within (cheaper, no extra loop, but one model still sees
the whole scoped set) vs partition-across (stronger isolation, but a 2-hop
router→subagent→tool call that is wasteful for trivial asks). Which wins on
tool-selection accuracy vs latency is a measurable question, not an assumed one.

A design-time lean: prefer the partition-across pattern as the primary
abstraction where we can, because it is one we fully own — any framework or
self-rolled loop expresses "a sub-agent exposed as a tool," whereas architecting
around "skills" as a first-class noun couples our design to a vendor construct
that Anthropic defines and evolves. The mechanism (markdown + an allowlist) is
portable; building the discovery *layer* around someone else's product
abstraction is the lock-in to avoid, given we intend to stay agnostic across
Anthropic and self-hosted models.

### Concern 2 — tool invocation

Once the model has chosen a tool and arguments, how faithfully does the call
execute and return? The failure mode is wrong arguments, misinterpreted results,
or a hallucinated result shape — driven by contract *fidelity* (schema quality,
typed errors, sample-row grounding). This is a property of the tool contract, and
(as the note below spells out) it is separate from *where* the call executes.

### Why the distinction is load-bearing

**Both concerns carry compounding error in an LLM loop, and we measure neither.**
A discovery error early in a plan propagates: the wrong tool produces a wrong
intermediate, which the agent reasons over, which corrupts every subsequent step.
An invocation error (bad args, misread result) compounds the same way. These are
different error sources with different fixes, and conflating them means a change
that helps one can regress the other invisibly.

A note on what to keep separate. Concern 2 as defined here is invocation
*fidelity* — a contract-quality property (schema, typed errors, sample-row
grounding) that is independent of where the call executes. It is distinct from the
**invocation-topology decision** — *where the invocation cell lives* — which is the
B-vs-C-vs-D axis this document scores. A change can improve fidelity, relocate
topology, or scope discovery; these are three different levers.

`upstream!281` / `upstream!296` pull two of those levers at once: they scope the tool surface
(Concern 1) *and* relocate the invocation cell into the agent (the topology axis)
in the same change set. A latency improvement is plausibly dominated by the
Concern-1 scoping (smaller prompt → less context → faster Bedrock turn), while the
topology change is not separately attributed. Until the two effects are separated
in a trace, "the gateway adds overhead" remains an unverified attribution.

## Prior art: the governance database is a recurring, irreducible coordination point

This is not a new problem. The data ecosystem has spent twenty years discovering,
re-discovering, and re-litigating exactly the question in front of us: should the
authority over *what objects exist, what produced them, and who may touch them*
be centralized in a coordinator, or distributed to the engines that write the
data? The pattern of those attempts is consistent enough to be treated as prior
art rather than analogy.

| Era | Distributed attempt | What broke | Re-centralized as |
|---|---|---|---|
| Hadoop | Each job tracked its own outputs on HDFS | No engine could trust another's outputs; no shared schema or location authority | **Hive Metastore** — one catalogue of tables, schemas, locations |
| Multi-engine (Spark/Presto/Flink) | Engines read/wrote the metastore directly, each with its own view | Concurrent writes, no ACID, schema drift between engines | **Iceberg / Delta** — table formats with a commit protocol |
| Iceberg v1 | Metadata pushed back to the edge (manifest files in S3) | Concurrency, access control, and cross-engine discovery had no arbiter | **Iceberg REST Catalog** (Nessie, Polaris, Unity) — a coordination service, right back where it started |

The throughline: every time the industry pushed object/governance authority out
to the writers, the needs of consistency, access control, and cross-consumer
discovery forced a coordination point back into existence. Iceberg is the
sharpest case — it explicitly tried to make metadata a property of the data layer
(manifests in object storage, no server), and the REST Catalog re-emerged anyway
because multiple writers sharing storage cannot stay consistent without an arbiter
that owns the commit.

(For the complementary question — *when* a centralized catalogue should itself be
split into a separate service as it scales — see the historical arc in
[agent-data-coupling](agent-data-coupling.md), Part 6. That doc argues the *when*;
this section argues the *whether*.)

### The core principle this implies for the gateway

The gateway is Fangorn's instance of that coordination point. Its load-bearing
property is not the network hop or the REST surface — it is that it is **the
single writer to the governance database, and the single authority that projects
governed objects (WorkspaceRefs) back to consumers.** Lineage, workspace
isolation, status transitions, and `location` redaction are consistent precisely
because one component owns the commit.

The principle, stated plainly:

> **Authority over the object graph and its governance is an irreducible
> coordination point. It can be relocated, decomposed, or scaled — but it cannot
> be distributed to the writers without re-introducing the consistency problems
> every prior ecosystem re-centralized to solve.**

This is the lens that distinguishes the candidate architectures. B and D keep a
single coordinator owning the governance commit (decomposed in B, dispatch-based
in D) — consistent with the historical pattern. C, *to the extent it moves write
authority into the agent process*, re-establishes consistency by convention
(hooks) rather than by a commit-owning coordinator — the move prior ecosystems
tried and walked back. On the current branch C does this only on a narrow inline
seam (most ops still route through the gateway), so the concern is bounded — but
the seam has no structural floor, so every future inline writer re-opens it. That
does not make C wrong; agents are not Spark executors, and the analogy has limits
(noted in [agent-data-coupling](agent-data-coupling.md)). But it does mean each
inline write is taking on a problem the rest of the industry found expensive, and
the burden of showing it is contained belongs with that option.

## Reference implementation: the lite prototype (experiments/lite)

A clean-room rebuild of the platform exists at
`fangorn/experiments/lite` (the lite prototype). It is not one of the candidate
architectures — it is a working artifact that takes option C to its conclusion in
a greenfield codebase, and it is worth examining dispassionately because it makes
several of the abstract trade-offs above concrete and falsifiable. It is well
constructed (strict DDD, ports-and-adapters, DTOs at boundaries, Pydantic
throughout); the observations below are about *architecture*, not quality.

**What it does.** Collapses the whole platform into one FastAPI process + a
worker (`docker compose up`, no k8s). The gateway is removed outright — its
CLAUDE.md ranks the gateway as Fangorn's top pain point and states it is "dropped entirely."
Workspaces are a label on reads/writes, explicitly *not* a tool-auth boundary.
Tools are global and invoked in-process. This is the purest statement of C.

**Where it lands on the two concerns:**

- *Concern 1 (discovery).* The lite prototype's answer is the **SME-subagent** form of
  context partitioning, not scope-within. There is no runtime discovery tool by
  design ("the subagent IS the discovery mechanism BECAUSE it's a Subject Matter
  Expert"); each specialist's prompt is enriched at build time with its
  connector's knowledge, and the orchestrator routes among ~6 specialists. This
  is a useful existence proof that the partition-across pattern (a) works and (b)
  is independent of the gateway question — it would sit equally well on B. The lite prototype
  also ships a `tool_mode = subagents | direct` factory *specifically to A/B the
  subagent thesis* — i.e. it has already built part of the measurement seam this
  ADR calls for.

- *Concern 2 (governance under in-process invocation).* The lite prototype is a faithful
  instance of C's governance model, and its code is the clearest available
  evidence for this ADR's central concern — precisely *because* it is disciplined.
  Auth is a Strands `BeforeToolCallEvent` hook calling a pass-through `authorize()`
  seam; the lineage hook does no I/O (it builds an in-memory trail and logs), and
  the persisted record is `Dataset.lineage` — an *optional* argument to the
  materializer that defaults to `None`. In practice every internal and connector
  tool *does* thread `lineage=Lineage(...)` through its `materialize()` call, by
  convention, and consistently. That is the point: the guarantee lives in author
  discipline, not in structure. Nothing fails if a future tool omits it — it
  produces a dataset with `lineage=None` and the system is none the wiser. A clean,
  well-run codebase keeps the convention; the gap is that it *is* a convention, so
  the "did lineage fire?" question is answerable only by inspection, never by
  construction. That is the same shift C makes on its inline seam.

**Two claims it bundles that are worth separating.** The lite prototype's framing treats
"delete the gateway" and "delete the k8s/Flink/Spark/MLflow operational stack" as
one decision ("largely BLOAT"). They are independent. The operational-stack
critique may well be right on its own merits, but it is a different ADR; conflating
it with the invocation-topology question lets a strong operational argument carry a
contested governance argument along with it. Its own CLAUDE.md also notes the lite prototype
has not built the model-lifecycle/AutoML capability some of that infrastructure is
load-bearing for — so "less infrastructure" is partly "less capability built yet,"
not purely "less waste."

**What to take from it.** The SME-subagent discovery pattern is the genuinely good
idea and is adoptable on B today; capture it regardless of the topology outcome.
The lineage-hook gap is the thing to resolve before C is viable, and the lite prototype
demonstrates the gap rather than refuting it. And it gives us a second venue —
alongside mainline's eval harness — in which to run the Concern-1 measurement
(subagents vs direct) the recommendation depends on.

## Scoring matrix

How each variation handles each responsibility. ✓ = topologically enforced /
owned by a single clear authority; ◐ = works but with a caveat or added surface;
✗ = weakened, bypassed, or unspecified.

C is scored at the current branch state (`feat/skills-migration` @ `84555198`),
where most data/alert/plan ops route through the gateway and only a narrow inline
seam remains — not the original wholesale-bypass proposal.

| Responsibility | A. Monolith *(superseded)* | B. Decomposed *(today)* | C. Skills + inline (`upstream!281`/!296) | D. Worker fleet (`upstream!247`) |
|---|:---:|:---:|:---:|:---:|
| Discovery (tools) | ◐ coupled mount | ✓ clean split | ✓ clean split | ✓ coordinator-owned |
| Introspection | ✗ disabled (19k) | ✓ fixed | ◐ agent-local | ✓ coordinator-owned |
| Invocation (tools) | ◐ per-call hop | ◐ per-call hop | ◐ mostly gateway-routed; narrow inline seam | ✓ jobified, scalable |
| Registration (data) | ✓ | ✓ | ✓ data ops gateway-routed | ✓ via job completion |
| Lineage | ✓ side effect | ✓ side effect | ◐ intact for gateway path; unguaranteed on inline seam | ✓ observed by coordinator |
| Status | ✓ | ✓ | ◐ `create_plan` persist bug on inline path | ✓ |
| Governance (isolation/WorkspaceRef/audit) | ✓ enforced | ✓ enforced | ◐ enforced on gateway path; convention-only on inline seam | ✓ enforced |
| **Net new failure mode** | — | added internal surface | unstructured inline seam (e.g. `create_plan` no-op write) | job-granularity unsolved |

The pattern: B (today) keeps every governance-bearing cell topologically
enforced and has already resolved the introspection/multi-purpose pain at the
service-interface level. C, as it stands on the branch, is closer to B than its
framing suggests — discovery is scoped (the Concern-1 win) and most data/alert/
plan ops still route through the gateway, so governance holds for them. C's cost
is concentrated in the *inline seam*: where an op is in-process and unmediated, the
structural guarantee is gone, and the `create_plan` no-op-write bug is the
concrete demonstration. The trade is not wholesale; it is "each inline tool is a
governance promise made by convention rather than structure." D matches B on
governance while also winning invocation, at the cost of an unsolved
job-granularity problem and the most implementation risk.

Read across the discovery row: the Concern-1 improvement (context partitioning —
scope-within or SME-subagents) is available to B, C, and D alike. It is a
context-engineering change that does not require relocating the invocation cell,
so it does not depend on option C's governance trade; it can be done on top of
today's baseline.

## The measurement gap

Every argument above is currently first-principles. The discussion keeps
reopening because there is no number, and the prerequisite for closing it is not
a single experiment — it is **measurement-system maturity**. A change that
relocates the invocation and governance cells (C, and eventually D) is an
internal transformation invisible to clients: same external API, same outputs,
different topology. The only way to know whether such a change is neutral,
positive, or a regression is for three independent measurement systems to be
mature enough to detect a difference at that layer.

### Prerequisite: three measurement systems, matured together

| System | Must be able to | Today | Gap to close |
|---|---|---|---|
| **Eval harness** | Establish agent-quality KPIs (tool-selection accuracy, invocation fidelity, turns-to-goal) and run them with tools, per-model, per-mode | Runs scenarios; not yet wired to execute with the tool surface | Run with tools; define and baseline the KPIs below |
| **Load tests** | Exercise invocation under concurrency and measure latency *attribution* — separate prompt/context cost from transport cost | Not established for the tool-invocation path | Build a load profile for tool dispatch; capture per-hop latency |
| **Integration tests** | Assert the governance invariants structurally (every output registered, lineage present, WorkspaceRef strips `location`, workspace isolation holds) regardless of where invocation executes | Cover end-to-end discovery/invocation paths | Add invariant assertions that fail if lineage/isolation regress under a new topology |

These have to mature *before* the transformation, not alongside it. If the eval
isn't establishing KPIs, there's no quality baseline to compare against. If load
tests can't attribute latency, the central claim ("the gateway adds overhead")
stays unverifiable. If integration tests don't assert the governance invariants
structurally, an inline write path that silently skips lineage (the failure mode
C's seam permits — see `create_plan`) passes CI green.

### The KPIs the eval must establish

1. **Latency attribution.** Separate (a) prompt/context-size effect from (b) the
   gateway hop. Hypothesis to falsify: a latency win in `upstream!281`/!296 is ~entirely
   (a), and (b) is sub-millisecond in-cluster. If true, the topology change buys
   little and costs governance. *(Owner: load tests + OTEL traces.)*
2. **Tool-selection accuracy (Concern 1 compounding error).** Did the agent pick
   the right tool, with the right args, given the scoped vs full surface? *(Owner:
   eval harness, run with tools.)*
3. **Invocation fidelity (Concern 2 compounding error).** Argument-validity rate
   and result-interpretation accuracy, independent of which process executes the
   call. *(Owner: eval harness.)*
4. **Turns-to-goal** across candidate surfaces (current gateway vs a flat ~10-verb
   surface — `retrieve_data`, `transform_data`, `access_data`,
   `search_transformation`, `search_connections`, `search_datasets`). *(Owner:
   eval harness.)*
5. **Governance invariants hold under load.** Every output registered, lineage
   complete, `location` never projected to the model, isolation preserved — as
   pass/fail assertions, not manual review. *(Owner: integration tests.)*

Until these systems can produce and defend (1)–(5), "the gateway is overhead" is
an attribution that cannot be verified. Because B has already addressed the
structural coupling the complaint originally pointed at, the open question for C
and D is specifically whether they show a *measured* improvement over today's
baseline. A change set that replaces the baseline wholesale removes the ability
to make that comparison, so the baseline should be preserved until the
measurement systems are mature enough to make it.

## Recommendation

1. **Mature the three measurement systems first — this is the gating
   prerequisite.** Expand the eval harness to run with tools and establish the
   KPIs (tool-selection accuracy, invocation fidelity, turns-to-goal); build a
   load profile that attributes latency between prompt-size and transport; add
   integration assertions for the governance invariants. None of the topology
   options can be evaluated until these can detect a regression at the invocation
   layer.
2. **Hold at B; apply the cheap Concern-1 win on top of it.** Partition context
   (scope-within tool subsets and/or SME-subagent delegation, plus
   cleaner/truncated tool descriptions) directly on the current decomposed
   baseline. This captures the dominant latency lever without relocating any
   governance cell, and it is independently measurable once (1) lands. Lean
   toward the SME-subagent pattern as the primary abstraction over vendor "skill"
   constructs, for model-agnostic reasons (above).
3. **Treat the invocation-topology question (B vs C vs D) as ADR-gated.** Defer
   merging a change that relocates the invocation/governance cells out of the
   platform until the measurement systems in (1) are mature. The data did not
   exist when `upstream!281`/!296 were opened, and B has changed the baseline they are
   compared against.
4. **Decouple lineage from transport regardless of option** (the registrar idea
   from the `upstream!296` thread): whatever owns invocation, lineage must be a structural
   consequence of execution, not a decorator a tool author can forget. Native
   Strands hooks over `@tool_with_lineage` decorators if we stay in-process; job
   completion if we go to the fleet.
5. **Specify D before adopting it.** The shared-worker-fleet end state has
   appealing properties but an unsolved job-granularity problem (tool-call vs
   agent-turn). It is a direction to design toward, not a change to merge in its
   current form.

## Related documentation

- [Agent-data coupling](agent-data-coupling.md) — the co-location rationale (scored here as B/D)
- [Xylem gateway refactor](../q1/xylem-gateway-refactor.md) — the MCP mount split that fed option B
- Distributed compute model
- API protocol strategy
- MRs: `upstream!245` (B — **merged**, current baseline), `upstream!247` (D foundation), `upstream!281` / `upstream!296` (C)
- `fangorn/experiments/lite` (the lite prototype) — clean-room reference implementation of C; `tool_mode` A/B seam for the Concern-1 measurement
