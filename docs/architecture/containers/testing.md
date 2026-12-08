# Testing Infrastructure

Test packages live in `packages/tests/`. They are separate from unit tests (which live beside their package: `src/<package>/tests/`, and `packages/roots/<domain>/tests/` for the Roots servers) because they test the platform as a deployed system.

Unit tests never need a database: they use fakes of the asyncpg pool/connection to pin the SQL text, bound parameters, transaction use and row mapping. Behaviour that is genuinely the database's — SQL semantics, constraints, ordering and ties, `ON CONFLICT` races, locking, collation, query plans, jsonb codec round trips through the real driver — is validated by the integration suite here, against a deployed cluster; where no integration test covers it yet, the unit test module's docstring names it as a known gap. The one exception is migration rewrite SQL, which keeps its own suite and `migrations:sql` CI job.

Six test suites, six different goals:

| Suite | Goal | Cluster needed |
|-------|------|----------------|
| [Integration](#integration-tests) | Verify the platform works correctly end-to-end | Yes |
| [Evaluation](#evaluation-framework) | Measure agent intelligence quality across models and modes | Depends on mode |
| [Load](#load-tests) | Validate performance, find bottlenecks, prevent regressions | Yes |
| Docs | Keep the documentation honest — links resolve, and prose matches code | No |
| Architecture | Enforce structural rules the language can't — one name per concept, no re-export shims | No |
| Migrations | Run a shipped migration's rewrite SQL against a real PostgreSQL | No (one service) |

```
packages/tests/
├── integration/           # Platform correctness
├── eval/                  # Agent quality
├── loadtest/              # Performance and capacity
├── docs/                  # Documentation accuracy (runs in CI as docs:accuracy)
├── architecture/          # Structural invariants (no aliased first-party imports)
└── migrations/            # Migration SQL against real PostgreSQL (CI: migrations:sql)
```

---

## Integration tests

**Goal**: Prove the deployed platform is functioning correctly — services communicate, data flows through, isolation holds.

Staged pipeline where each stage gates the next. If canary fails, nothing else runs.

```mermaid
flowchart LR
    Canary["Canary<br/><i>Are services alive?</i>"] -->|pass| Component["Component<br/><i>Does each service work?</i>"]
    Component -->|pass| Capability["Capability<br/><i>Do services work together?</i>"]

    style Canary fill:#BBF7D0,color:#000
    style Component fill:#BBF7D0,color:#000
    style Capability fill:#DDD6FE,color:#000
```

### Canary

**Goal**: Fast go/no-go — is the cluster healthy enough to test against?

- Services responding on health endpoints
- Auth working (token exchange succeeds)
- Basic connectivity between services
- Runs in seconds, not minutes

```bash
uv run pytest packages/tests/integration/canary/ -v
```

### Component

**Goal**: Each service works correctly in isolation — CRUD, queries, auth flows, tool invocation.

- Xylem: object catalogue CRUD, tool registration, query engine
- Entmoot: agent execution, session management, event streaming
- Warden: workspace lifecycle, grants, permission checks
- Roots: individual tool invocations return valid workspace objects

```bash
uv run pytest packages/tests/integration/components/ -v
```

### Capability

**Goal**: Cross-service contracts hold — data propagates, isolation is enforced, lineage tracks.

- Workspace isolation: tool calls in workspace A cannot see workspace B's data
- Data propagation: tool output registered in catalogue and queryable
- Agent execution: chat → tool call → result → response end-to-end
- Lineage: produced objects correctly reference their tool invocation

```bash
uv run pytest packages/tests/integration/capabilities/ -v -m "not nightly"
```

### Multi-step scenarios (evals, not a pipeline stage)

Complex, judged multi-step workflows are **not** an integration-pipeline stage —
a per-run pass/fail gate on a non-deterministic agent flow flakes. They live in
the eval harness (`packages/tests/eval/`), scored distributionally against a
baseline (the `golden` / `spatial_regression` datasets). The one deterministic
slice — that a multi-turn session routes tools and pairs their results — is a
capability test (`capabilities/agent/test_multiturn_session.py`).

See `packages/tests/eval/harness/README.md` for the eval harness.

### Markers

| Marker | Purpose | Use when |
|--------|---------|----------|
| `canary` | Fast health checks | Always — gates everything |
| `component` | Single-service tests | Verifying a specific service change |
| `capability` | Cross-service contracts | Verifying integration between services |
| `llm` | Requires Bedrock credentials | With no AWS creds use **both** `-m "not llm"` and `SKIP_LLM_TESTS=true`: four `llm` files ignore the env var, and one Bedrock test (`test_context_offload.py`) is `component`-marked so the marker misses it |
| `failure_mode` | Tests error handling paths | Verifying graceful degradation |
| `static` | Repo checks (helm template, CI wiring) — no cluster | Run by `unit-tests:integration-static` |
| `nightly` | Long-running soak (repeated capability calls on integ) | Run by the `CAPABILITY_SOAK=1` pipeline; excluded everywhere else with `not nightly` |

### Running

```bash
# Full staged pipeline
make integ

# By stage
uv run pytest packages/tests/integration/ -m canary
uv run pytest packages/tests/integration/ -m component
uv run pytest packages/tests/integration/ -m "capability and not nightly"

# Skip LLM tests (no AWS credentials)
SKIP_LLM_TESTS=true uv run pytest packages/tests/integration/ -m "not llm"
```

---

## Evaluation framework

**Goal**: Measure how *well* agents answer questions — not whether the platform functions, but whether the intelligence is good.

This is a quality metric, not a correctness check. A passing integration test means "the agent responded." An eval score means "the agent responded *well*."

### What it measures

| Dimension | Question |
|-----------|----------|
| **Completeness** | Did the agent address all parts of the objective? |
| **Correctness** | Are the facts, computations, and spatial references right? |
| **Efficiency** | Minimal tool calls? No redundant work or loops? |
| **Tool selection** | Did it pick the right tools for the job? |
| **Answer quality** | Clear, well-structured, actionable response? |

### How it works

```
YAML scenario → Invoke agent → Capture response + traces → LLM judge scores → Report
```

| Component | Role |
|-----------|------|
| **Datasets** | YAML scenario definitions — questions, expected capabilities, ground truth |
| **Runner** | Loads scenarios, invokes agents, collects responses |
| **Judges** | LLM-as-judge scoring across 5 dimensions (configurable) |
| **Baselines** | Previous run results for regression detection |
| **MLflow** | Experiment tracking for cross-PR and cross-model comparison |
| **OTEL traces** | Agent spans captured for debugging low-scoring scenarios |

### Invocation modes

| Mode | Flag | What it tests | Cluster needed |
|------|------|---------------|----------------|
| **Direct** | (default) | Agent logic + Bedrock quality (bypasses platform) | No |
| **Live** | `--live` | Full stack including tool routing and data persistence | Yes |

### Multi-model comparison

Run the same scenarios against multiple models to compare quality:

```bash
uv run python -m packages.tests.eval.harness run \
  --dataset benchmark --model sonnet-5.5 opus-4.5 --mode chat
```

### Running

```bash
# As k8s job (recommended — no credential expiry)
./packages/tests/eval/harness/job/run-eval.sh benchmark opus-4.5 chat

# Locally
uv run python -m packages.tests.eval.harness run \
  --dataset benchmark --model sonnet-5.5 --mode chat --live --judge llm --mlflow

# View results
uv run python -m packages.tests.eval.harness serve --port 8888
```

---

## Load tests

**Goal**: Validate the platform handles expected concurrency, find bottlenecks before users do, and detect performance regressions between releases.

Locust-based — define user behavior profiles, simulate concurrent load, measure latency distributions and error rates.

### Profiles

| Profile | What it stresses | Key metrics |
|---------|-----------------|-------------|
| **Full platform** | Chat submissions, tool calls, data queries — realistic user mix | p50/p95/p99 latency, throughput, error rate |
| **Auth service** | Token validation, session lifecycle, workspace resolution | authorization latency under load (Warden is on every request path via service middleware) |
| **Gateway overhead** | Envoy routing — isolated from backend processing | Routing latency delta vs. direct service access |
| **Scoped storage** | Reads spread across many workspaces with `storage.scopedCredentials` on | first-read vs. later-read latency, 503s, `AssumeRole` volume (CloudTrail) |

### Why four profiles

- **Full platform**: answers "can we handle N concurrent analysts?"
- **Auth service**: answers "does Warden become the bottleneck?" (it's on every request path)
- **Gateway overhead**: answers "how much latency does the gateway add?" (isolates infrastructure from application)
- **Scoped storage**: answers "how does the cost of per-workspace read credentials grow with workspaces, and does it stay inside STS limits?" (see [the load-test investigation](../../investigations/2026-11-11-scoped-storage-load-test.md))

### Running

```bash
# Full platform load
uv run locust -f packages/tests/loadtest/locustfile.py --host http://localhost:3000

# Auth-focused
uv run locust -f packages/tests/loadtest/warden_locustfile.py --host http://localhost:3000

# Gateway overhead measurement
uv run locust -f packages/tests/loadtest/gateway_overhead_locustfile.py --host http://localhost:3000

# Scoped storage across many workspaces (needs a deployment with the flag on)
LOADTEST_WORKSPACES=200 uv run locust -f packages/tests/loadtest/scoped_storage_locustfile.py --host http://localhost:3000
```

Locust UI at `http://localhost:8089` provides real-time charts during execution.
