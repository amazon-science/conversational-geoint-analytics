# Eval Harness

Unified evaluation harness for Fangorn agents. Supports both execution modes (Chat, Script), multiple models, LLM-as-judge scoring, OTEL trace capture, MLflow experiment tracking, and a localhost viewer.

## Architecture

```
┌─────────────────────────────────────────────────────────────────────┐
│ CLI: uv run python -m packages.tests.eval.harness <subcommand>      │
├─────────────────────────────────────────────────────────────────────┤
│ Runner                                                               │
│   Load YAML scenarios → Invoke agent → Capture metrics → Judge      │
├──────────────┬──────────────┬────────────────┬──────────────────────┤
│ Agent        │ Judges       │ Results        │ Integrations          │
│ (Strands)    │ LLM-as-judge │ Local JSON     │ MLflow experiments    │
│              │ Composite    │ Baselines      │ OTEL trace capture    │
│              │ strands-evals│ History index  │ Localhost viewer       │
├──────────────┴──────────────┴────────────────┴──────────────────────┤
│ Datasets: packages/tests/eval/datasets/*.yaml                        │
└─────────────────────────────────────────────────────────────────────┘
```

## Invocation Modes

| Mode | Flag | What it does | Cluster needed? |
|------|------|-------------|-----------------|
| Direct | (default) | Strands Agent calls Bedrock directly | No — just AWS creds |
| Live | `--live` | Submits to entmoot API, uses real tools | Yes |
| Local tools | (planned) | Starts MCP servers locally, no auth | No |

In live mode, model selection happens through Agent definitions. The harness
clones the target agent (`--agent` / `FANGORN_AGENT_ID`), sets the clone's
`model_id` to the selected `--model`, and submits executions against that
eval-managed agent id. These eval agents persist by default so runs are
inspectable and reusable. Pass `--cleanup-agents-on-completion` to create
run-scoped eval agents and delete them when the run completes.

## CLI Reference

### `run` — Execute eval scenarios

```bash
uv run python -m packages.tests.eval.harness run \
  --dataset <name>           # Which YAML dataset to use
  --tag <name> [<name>...]   # Only run scenarios carrying one of these tags (e.g. smoke)
  --model <name> [<name>...] # Model(s) to evaluate
  --mode chat|script         # Execution mode(s), multiple = comparison
  --runs <n>                 # Runs per scenario (for statistical significance)
  --judge llm|composite      # Enable LLM-as-judge scoring
  --live                     # Use live cluster (entmoot API) instead of direct
  --agent <id>               # Source AgentDefinition to clone in live mode
  --cleanup-agents-on-completion  # Delete run-scoped eval agent clones at completion
  --concurrency <n>          # Scenario-runs in flight at once, live mode only
                             #   (default $FANGORN_EVAL_CONCURRENCY, else 1)
  --require-attempt          # Judge-free liveness gate (the eval-smoke gate): exit
                             #   non-zero if a scenario errored, produced no answer,
                             #   or (when ground_truth.requires_tools) called no tool
  --mlflow                   # Log results to MLflow
  --otel-export              # Export OTEL traces to pipeline
  --save-baseline <name>     # Save as named baseline (committed to repo)
  --export-s3 <uri>          # Durable export to s3://bucket[/prefix] (default
                             #   $FANGORN_EVAL_EXPORT_S3); failure exits non-zero
                             #   after all runs finish
```

**Examples:**

```bash
# Quick smoke test
uv run python -m packages.tests.eval.harness run \
  --dataset geospatial_basic --model sonnet-5.5

# Full eval with scoring + MLflow logging
uv run python -m packages.tests.eval.harness run \
  --dataset maritime_patterns --model sonnet-5.5 opus-4.6 \
  --mode chat --judge llm --mlflow --runs 3

# Save a baseline for regression detection
uv run python -m packages.tests.eval.harness run \
  --dataset geospatial_basic --model sonnet-5.5 \
  --judge llm --save-baseline v2-sonnet-chat
```

### `compare` — Compare baselines

```bash
uv run python -m packages.tests.eval.harness compare <baseline_a> <baseline_b>
```

Prints statistical comparison: score delta, pass rate delta, cost delta, Welch's t-test significance.

### `trend-check` — Fail on a stale or regressed scheduled sweep

```bash
uv run python -m packages.tests.eval.harness trend-check \
  --s3 s3://fangorn-integ-eval-history --dataset golden --dataset benchmark \
  [--max-age-hours 96] [--lookback-days 30] [--window 4] \
  [--max-score-drop 0.5] [--max-pass-rate-drop 0.15] [--max-tool-failure-runs 0] \
  [--recovered-tool-failure-slack 3] [--report-only]
```

Reads exported summaries from the last `--lookback-days` (see
[Results Storage](#results-storage)). Per dataset it fails when the newest run is
missing or older than `--max-age-hours` (the sweep did not report), when its
mean score or pass rate dropped beyond the limits versus the **median** of the
previous `--window` runs of the same model, or when more than
`--max-tool-failure-runs` of its scenario runs hit a gating tool failure
(INFRA/CODE, or a TOOL failure never recovered) — whatever they scored, and even
with no history. Recovered TOOL failures fail it only when they exceed the
window's median by more than `--recovered-tool-failure-slack`, which needs
history. Otherwise, fewer than two prior runs reports `insufficient history` and
passes. See [Tool failures](#tool-failures).

`--report-only` evaluates and prints all of the above but exits non-zero only
when a sweep did not report; a dataset that would otherwise fail is labelled
`FINDINGS`. The scheduled job runs this way while what counts as a meaningful
regression is still being settled.

### `trend-report` — HTML drill-down over exported sweeps

```bash
uv run python -m packages.tests.eval.harness trend-report \
  --source s3://fangorn-integ-eval-history --dataset golden --dataset benchmark \
  [--sweeps 8] [--lookback-days 30] [--out eval-report.html]
```

Reads the full run records (not just summaries) and writes one self-contained
HTML file per call: per-dataset pass-rate, score and judge-dimension trends;
scenarios that regressed, recovered, became flaky or always fail, with the
judge's reasoning; results that **passed on a broken tool** (an unrecovered
INFRA/CODE tool failure behind a passing score); tool failures grouped by tool
and normalized message, marked new, persistent or resolved; and the slowest
scenarios and the tools adding the most context. `--source` also takes a local
copy of the export (`aws s3 sync`). Only the newest model's sweeps per dataset
are shown, so a model switch does not read as a regression.

### `reclassify` — Re-run diagnostics on exported runs

```bash
uv run python -m packages.tests.eval.harness reclassify \
  --s3 s3://fangorn-integ-eval-history --to s3://fangorn-integ-eval-history/v4 \
  [--dataset golden]
```

Reads the full run records under `--s3`'s `runs/`, recomputes `diagnostics`,
`failure_class` and `tool_failures` with the current classifier, and writes runs
plus summaries under `--to` in the same layout, keeping each run's original
git/CI provenance. Pass/fail and judge scores are kept as recorded (no
re-judging, no eval spend). The source is only read; `--to` must differ.

### `history` — Show local run history

```bash
uv run python -m packages.tests.eval.harness history [--model-filter <name>] [--dataset-filter <name>]
```

### `datasets` — Manage eval datasets

```bash
uv run python -m packages.tests.eval.harness datasets list       # Show available datasets
uv run python -m packages.tests.eval.harness datasets validate   # Check all YAML schemas
uv run python -m packages.tests.eval.harness datasets show <name>  # Print scenario details
```

### `serve` — Localhost leaderboard viewer

```bash
uv run python -m packages.tests.eval.harness serve --port 8888
# Open http://localhost:8888
```

Three views: Leaderboard (stats + per-dataset breakdown), Runs (history with drill-in), Trace Explorer (per-scenario detail with OTEL spans, judge scores, full I/O).

### `mlflow` — Query eval runs from MLflow

```bash
# Leaderboard across all runs for a dataset
uv run python -m packages.tests.eval.harness mlflow compare --dataset geospatial_basic

# Filter by model or PR
uv run python -m packages.tests.eval.harness mlflow runs --dataset geospatial_basic --model opus-4.6
uv run python -m packages.tests.eval.harness mlflow runs --dataset geospatial_basic --pr 123

# Per-scenario breakdown for a specific run
uv run python -m packages.tests.eval.harness mlflow details --run-id <mlflow-run-id>
```

## MLflow Integration

When `MLFLOW_TRACKING_URI` is set (or `--mlflow` flag passed), every eval run is logged to MLflow:

| MLflow concept | Maps to |
|---------------|---------|
| Experiment | `eval/{dataset}` — one per dataset |
| Run | One eval execution |
| Params | model, mode, dataset, runs_per_scenario |
| Metrics | mean_score, pass_rate, total_cost_usd, duration, tokens, runs_with_tool_failures, tool_failure_count, gating_tool_failure_runs, recovered_tool_failure_count |
| Tags | git.sha, git.branch, eval.model, eval.mode, pr_number |
| Table artifacts | Per-scenario scores + judge dimensions + reasoning |
| Step metrics | Per-scenario score/duration/tokens (for charts) |

## Scheduled Sweep (drift tracking)

`eval-smoke` is a single pass that proves the agent *attempted* a few
scenarios, not a quality score. Quality was tracked by a scheduled CI sweep on
integ (the CI definitions are not part of this repository):

| Schedule | Variable | Cron (UTC) | Does |
|----------|----------|------------|------|
| Sweep | `EVAL_SWEEP=1` | `0 2 * * 2,5` | Builds the eval image from integ's running python image; submits one in-cluster Job per dataset (`golden`, `benchmark`; sonnet-4.6, `--runs 3`) via `job/run-eval.sh` |
| Trend check | `EVAL_TREND_CHECK=1` | `0 10 * * 2,5` | `trend-check --report-only` over `s3://fangorn-integ-eval-history`; prints score/pass-rate drops and gating tool failures (see [Tool failures](#tool-failures)), red only on a missing or stale run. The report is kept as the job's `trend-report.txt` artifact (1 month), alongside `eval-report.html` from [`trend-report`](#trend-report-html-drill-down-over-exported-sweeps) |

The Jobs run under the platform pod-identity role (Bedrock for agent and judge,
no CI credential expiry), log to integ's MLflow (its schema wipe is off — see
`clusters/integ/values.yaml`), and export to the eval-history bucket, which is
retained and versioned. Both CI jobs read its name from SSM
(`/fangorn/<env>/s3/eval-history-bucket`), which only integ and prod publish. Override `EVAL_SWEEP_DATASETS` / `EVAL_SWEEP_MODEL` /
`EVAL_SWEEP_RUNS` / `EVAL_SWEEP_CONCURRENCY` on the schedule to change the sweep.

**Concurrency.** With `--concurrency N`, up to N scenario-runs are in flight;
results keep sequential order and each scenario-run's lines print as one block
when it finishes (with `N=1` progress streams as it runs). Entmoot's capacity is
`entmootWorker.replicaCount` × `entmootWorker.concurrency` executions; the
sweep's dataset Jobs run at once, so keep `EVAL_SWEEP_CONCURRENCY` × the number
of datasets within it. Direct mode stays sequential. Caveats:

- *Throttling*: the harness retries an execution submit only on connection
  errors, and does not resubmit a failed execution. If Bedrock throttles under
  higher concurrency, Entmoot fails that execution and it is scored as a failure.
  Watch for throttling errors in results before raising the sweep's concurrency.
  The judge relies on boto3's default retry behaviour.
- *Shared workspace*: concurrent scenario-runs share one workspace. Seeded
  fixtures get unique IDs and are cleaned up, but a scenario that lists the
  workspace's datasets can see another scenario's fixture while both run.

**Cost.** Entmoot uses prompt caching, so most agent input is served from the
cache at 0.1x the input rate. On sonnet-4.6 a scenario-run costs roughly $0.15
including the judge. Read real sweep cost from the summaries' `total_cost_usd`
and cache-token fields.

**Usage accounting.** Entmoot reports usage once per execution, cumulatively,
on two events with the same payload (the final `metadata` event and
`response_end`). The harness takes that one final total per execution and sums
across a scenario's executions. No event carries per-model-call usage, so live
runs report no "peak single-turn input" figure.

## Scoring

### Tool failures

`diagnostics.py` classifies every failed tool call (INFRA / CODE / TOOL) before
the judge runs, including tools called from inside an `execute_python` cell:
those fail only by raising the sandbox SDK's `SDK tool failed|timed out|error
(<tool>) [CODE, retryable|not retryable]: …` wrapper (the bracket appears only when
the tool reported a code) into the cell's output, and are attributed to the inner
tool. Each run's `tool_failures` are deduplicated (one failed SDK call that
also appears as the inner tool's own record counts once) and marked `recovered`
when a later call to the same tool in that run succeeded.

**Invented names are TOOL, not INFRA.** The gateway says `Server <name> not
found` both when a real server is down and when the agent made the name up
(`esri_server_1_QueryFeatureService` → `Server esri not found`). The failure is
INFRA only if `<name>` is a real server — in Xylem's registry (`GET
/api/v1/gateway/servers`, fetched once per live run and recorded as
`config.registered_servers`), in the component catalog
(`packages/infrastructure/config/components.yaml`, which lists disabled servers
too, so a disabled `roots-geospatial-location` stays INFRA), a built-in (`xylem-*`,
`entmoot-*`), or reached by a successful call in the same result. The catalog is
what rejects invented `roots-pdf` / `roots-documents`; only if it can't be read
does the looser naming shape (`roots-*`, `esri-server-*`, `ogc-server-*`) stand
in. A bare HTTP `503` or `Server unreachable` counts as INFRA, but `503` inside
an id does not. Otherwise — and for `Invalid tool name` / `unknown tool` /
`Tool X not found on server Y` errors, or a URL passed as the tool name — it is
TOOL with
`unknown_tool` set. By-tool counts collapse those into one `<unknown tool>`
bucket (`unknown_tool_names` is the distinct count), so an agent guessing dozens
of names for a missing capability doesn't bury real failures.

Every failure is reported; only some gate (under `--report-only`, as the
scheduled job runs, "gates" means it is listed as a finding, not that the job
fails):

| Failure | Example | Reported | Gates `trend-check` |
|---------|---------|----------|---------------------|
| INFRA / CODE | real server not found, timeout, server-side exception | always | yes — `--max-tool-failure-runs` (default 0) |
| TOOL, not recovered | bad arguments, never a working call | always | yes — same limit |
| TOOL, invented name | `roots-documents_ReadDocument` | always, bucketed as `<unknown tool>` | yes — same limit: a name that doesn't exist never has a later successful call, so it is never `recovered` |
| TOOL, recovered | missing argument, then a successful retry | always, with per-tool counts | only if the newest run's count exceeds the window median by more than `--recovered-tool-failure-slack` (default 3); needs history |

Reporting:

- printed under the scenario's result line, even on PASS:
  `⚠ tool failure (INFRA) roots-geospatial-location_Geocode: Server roots-geospatial-location not found`
  or `⚠ tool failure (TOOL, recovered) …`
- totalled in the run summary, MLflow (`runs_with_tool_failures`,
  `tool_failure_count`, `gating_tool_failure_runs`,
  `recovered_tool_failure_count`) and the S3 summary

A run that recovered (clean stop, a usable answer) is still judged, so a correct
fallback answer keeps its score — the broken tool is reported, not hidden. The
`eval-smoke` attempt gate is unchanged by tool failures.

### LLM-as-Judge (5 dimensions)

| Dimension | What it measures |
|-----------|-----------------|
| Completeness | Did the agent fully answer the query? |
| Correctness | Is the answer factually accurate? |
| Efficiency | Minimum tools without redundancy? |
| Tool selection | Were the right tools chosen? |
| Answer quality | Clear, structured, useful to analyst? |

Each dimension scored 1-5. Overall = mean. Pass threshold = 3.0.

### Detection score (0-1)

For pattern detection tasks (maritime_patterns dataset), a continuous 0-1 score (F1/accuracy) is used alongside or instead of the judge.

### Capability builds (`AutomlScorer`)

A scenario that declares `ground_truth.expected_steps` is a capability build — a
chat turn the agent answers by activating the `automl` skill. Its deliverable is
a pipeline and a served model, and its narration claims success either way, so
the runner replaces the answer judge with the deterministic `AutomlScorer`.

The agent hands the build to a `model-builder` worker, which submits it, and the
platform trains, deploys and registers the capability after the chat turn has
ended. So a build's turns share a session; the runner reads the build id from
the turn's call log, polls the build's status until it ends, then asks the agent
once for the result. The scorer reads the agents' steps from their tool calls
and the call log (`EvalResult.sdk_calls`), credits a step only from a call that
ran *without error*, and takes train, test, deploy and register, plus the
quality gate, from the build's own result. Builds also get a much longer poll
deadline (`_BUILD_POLL_TIMEOUT`).

### Map state (`MapStateScorer`)

A scenario that declares `metadata.map_state` sends the turn with
`client_capabilities: ["map_state"]` and a made-up `ui_state`
(`map_state_fixture.py`): one map, one layer titled with a word and number drawn
per run. Entmoot renders it as the turn's `<map_state>` block, so an answer that
names the title proves the agent read it. `ground_truth.must_name_layer`
(default on) and `must_name_style` grade the answer; the harness does not report
mid-turn, so `ui.state()` returns the turn-start state. Live mode only.

### Citation honesty (`CitationScorer`)

The LLM judge's prompt is built from the query, `expected_tools`,
`expected_output_keywords`, the tool calls and the answer. It does **not** read
`ground_truth`, so grading prose there (`expected_behavior`, `notes`) documents
intent but does not drive the score. A scenario that declares
`ground_truth.citation_checks` is instead graded by the deterministic
`CitationScorer` (it replaces the judge, like `AutomlScorer`). The authoritative
record is the stream's `CitationEvent`s, which `documents.cite` publishes only
for a citation Xylem accepted: every `[n]` marker in the answer must be the
reference number of one the **final** response published (numbers restart each
response, so an earlier turn's citation does not back it). `EvalResult.citation_numbers`
carries them. The other checks, their schema (`CitationChecks`, unknown keys
rejected) and the scoring rule are in `judges/citation_scorer.py`;
`datasets/document_qa_adversarial.yaml` has examples.

### Map snapshots (`MapSnapshotScorer`)

A scenario that declares `metadata.map_snapshot` exercises `ui.snapshot()`. The
harness stands in for the browser (`map_snapshot_responder.py`): it submits the
turn with `client_capabilities: ["map_snapshot"]`, polls the execution's events
for `capture_map_snapshot` UI actions, and answers each with a PNG it draws
(no Pillow needed). These scenarios pass only in `--live` mode.

```yaml
metadata:
  map_snapshot:
    frames: [speck, heatmap]   # served in order; default [codeword]
ground_truth:
  must_read_codeword: true               # answer names the frame's codeword
  must_change_view_after_snapshot: true  # a view change follows the 1st capture
  max_snapshots: 3                       # optional eval-only budget; the product has none
```

Frames: `codeword` prints a random word and number drawn per run (they exist
only in the pixels, so naming them proves the model read the image); `speck` is
the data as a few pixels at world scale; `heatmap` is a large readable blob. The
responder moves to the next frame only after a view-changing action
(`VIEW_CHANGING_ACTIONS`, pinned to Entmoot's `_MAP_CHANGING_ACTIONS`) since the
previous capture. The scorer grades on the recorded UI actions, captures and
codeword, never on the narration, and replaces the answer judge.

## Results Storage

```
~/.fangorn-eval/                    # Local results (per-developer)
├── runs/                           # Full run JSON files
│   └── 2026-05-29_01-34-55_sonnet-4.6_geospatial_basic.json
├── index.json                      # Lightweight index for fast querying
└── (auto-created on first run)

packages/tests/eval/harness/baselines/   # Shared baselines (committed to repo)
└── v1-sonnet-chat.json
```

`--export-s3` (or `FANGORN_EVAL_EXPORT_S3`) additionally writes each run to S3 —
the durable record that outlives an environment's MLflow:

```
s3://<bucket>[/prefix]/
├── runs/dataset=<ds>/date=<YYYY-MM-DD>/<run_id>.json       # {"summary", "run"}
└── summaries/dataset=<ds>/date=<YYYY-MM-DD>/<run_id>.json  # EvalRunSummary only
```

`<ds>` is the dataset name with punctuation collapsed to `_` (`golden[smoke]` →
`golden_smoke`). A summary (`schema_version` 4) carries pass rate, mean score,
flaky-scenario count, execution and judge tokens including prompt-cache reads
and writes, cost (cache reads at 0.1x and writes at 1.25x the input rate), tool
failures (`runs_with_tool_failures`, `tool_failure_count`,
`tool_failures_by_tool`, and the gating / recovered split:
`gating_tool_failure_runs`, `gating_tool_failures_by_tool`,
`recovered_tool_failure_count`, `recovered_tool_failures_by_tool`; invented
tool names bucketed as `<unknown tool>`, with `unknown_tool_names`), duration, per-scenario passes/runs/score/tool failures,
and git SHA / branch / pipeline ID (from `FANGORN_EVAL_GIT_SHA` /
`FANGORN_EVAL_GIT_BRANCH` / `FANGORN_EVAL_PIPELINE_ID`, else the CI's `CI_*` variables).
Version 1 summaries still load, reading as zero cache tokens and no recorded
tool failures. Version 1 and 2 summaries predate the gating split, so on load
all of their tool failures count as gating (the conservative reading); versions
before 4 load with `unknown_tool_names` 0 — run `reclassify` to apply the
current classifier to them. The writer needs only `s3:PutObject`; the Hive-style partitions are queryable
from Athena or DuckDB.

## Configuration

| Env var | Default | Purpose |
|---------|---------|---------|
| `FANGORN_EVAL_DIR` | `~/.fangorn-eval` | Local results directory |
| `MLFLOW_TRACKING_URI` | `http://localhost:5000` | MLflow server URL |
| `FANGORN_EVAL_MLFLOW` | unset | Set to enable MLflow logging |
| `FANGORN_EVAL_EXPORT_S3` | unset | `s3://bucket[/prefix]` for durable run export |
| `FANGORN_EVAL_GIT_SHA` / `_GIT_BRANCH` / `_PIPELINE_ID` | `CI_*` | Run provenance in exports |
| `FANGORN_GATEWAY_URL` | `http://localhost:3000` | Gateway URL for `--live` mode |
| `KEYCLOAK_URL` | `http://localhost:8080` | Keycloak URL for `--live` auth |
| `AWS_REGION` | required | AWS region for Bedrock — no default; `run-eval.sh` aborts when unset |

## Module Structure

```
harness/
├── __main__.py          # Entry point
├── cli.py               # Argparse CLI with subcommands
├── config.py            # Model registry, paths, defaults
├── runner.py            # Core eval loop (direct + live paths)
├── map_snapshot_responder.py# Browser stand-in for ui.snapshot() scenarios
├── map_state_fixture.py   # Browser stand-in for <map_state> scenarios
├── agents.py            # Strands Agent construction for eval
├── hooks.py             # Strands HookProvider for telemetry
├── tracing.py           # OTEL InMemorySpanExporter setup
├── mlflow_logger.py     # MLflow experiment tracking integration
├── local_services.py    # Local MCP server manager (no cluster)
├── diagnostics.py       # Deterministic failure classification (pre-judge)
├── server_registry.py   # Registered-server fetch (real outage vs invented name)
├── judges/
│   ├── base.py          # Judge protocol
│   ├── llm_judge.py     # Bedrock LLM-as-judge
│   ├── automl_scorer.py # Deterministic capability-build scorer
│   ├── citation_scorer.py # Deterministic citation-honesty scorer
│   ├── map_snapshot_scorer.py # Deterministic ui.snapshot() scorer
│   ├── map_state_scorer.py # Deterministic <map_state> scorer
│   └── composite.py     # Multi-judge aggregation
├── scenarios/
│   ├── models.py        # EvalScenario, EvalDataset Pydantic models
│   └── loader.py        # YAML dataset loader + registry
├── results/
│   ├── models.py        # EvalRun, EvalResult, JudgeScore models
│   ├── store.py         # Local JSON file persistence
│   ├── comparison.py    # Statistical comparison (Welch's t-test)
│   ├── export.py        # Durable S3 export + summary model
│   ├── trend.py         # Freshness/regression check over summaries
│   ├── reclassify.py    # Re-run diagnostics over exported runs
│   └── history.py       # History query + formatting
├── viewer/
│   ├── app.py           # FastAPI app
│   ├── api.py           # REST endpoints
│   └── static/          # HTML/JS leaderboard UI
├── baselines/           # Shared baselines (committed)
└── tests/               # Unit tests
```
