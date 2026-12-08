# Autonomous platform evolution

Design document for Fangorn's self-improving architecture — a system that continuously expands the platform's integration surface (horizontal), analytical capabilities (vertical), and deployed model inventory (SEADs) through two complementary mechanisms: a GitLab bot that evolves the codebase, and SEADs topologies that continuously build and refine deployed models at runtime.

**Status:** Draft — runtime half superseded

> **Partly superseded by [AutoML as a chat skill](../q3/automl-skill.md).** The
> GitLab-bot half stands. The runtime half below is predicated on SEADS
> topologies, an execution mode and a topology abstraction that no longer exist —
> a capability build is now an ordinary chat turn that activates the `automl`
> skill. Read every "topology", "reflection-ml", "iterative-ml", and
> "retrain-on-drift" reference as historical; the surviving shape for continuous
> model maintenance is a scheduled script, not a topology.

**Builds on:**

- Compounding platform — extension surfaces, authorization boundary, compounding loops

**Inspired by:**

- [OpenClaw](https://github.com/openclaw/openclaw) — self-hosted gateway that propagates across communication channels
- [AutoResearch](https://github.com/karpathy/autoresearch) — autonomous experiment loop: mutate, train, evaluate, keep/discard

---

## The idea

Fangorn today is a static platform — humans add integrations, humans write analytics, humans tune agent behavior. The infrastructure for dynamic growth already exists (runtime MCP server registration, request-time tool discovery, programmatic eval framework, ML training pipelines), but nothing drives the loop autonomously.

The compounding platform thesis frames Fangorn's growth along three orthogonal extension surfaces: **connectors** (data reach), **viewports** (presentation), and **dimensions** (correlation capability). The authorization boundary is clear: humans design types, agents instantiate them. This design provides the execution mechanisms that make that instantiation continuous and autonomous.

Two complementary systems drive the evolution:

1. **A GitLab bot** that operates as a contributor to the codebase — discovering gaps, generating Roots connectors, refining prompts and eval scenarios, and opening merge requests for review. This is the mechanism for changes that require code: new server packages, new training templates, new topologies.

2. **Continuous SEADs model refinement** — SEADs topologies that don't just build a model once and stop, but iteratively experiment, retrain on fresh data, and keep deployed models current. SEADs models are to the analytical surface what Roots connectors are to the data surface: instances of an existing contract that compound the platform's capability without code changes.

Both mechanisms respect the authorization boundary. The bot proposes code changes through MRs — humans merge. SEADs builds deploy models through the existing Argo + MLflow + KServe pipeline — within workspace budgets and type contracts that humans defined.

```mermaid
graph LR
    subgraph loop ["Autonomous evolution loop"]
        discover["🔍 Discover gaps<br/><i>Eval regressions, missing tools,<br/>new data sources</i>"]
        generate["✏️ Generate code<br/><i>New Roots server, analytics<br/>template, prompt refinement</i>"]
        validate["✅ Validate<br/><i>CI pipeline, eval suite,<br/>baseline comparison</i>"]
        propose["📋 Open MR<br/><i>Eval diff, quality scores,<br/>human review</i>"]
    end

    propose -->|"Merge"| discover
    discover --> generate
    generate --> validate
    validate -->|"Pass"| propose
    validate -->|"Fail"| generate

    style discover fill:#BBF7D0,color:#000
    style generate fill:#DDD6FE,color:#000
    style validate fill:#FED7AA,color:#000
    style propose fill:#BFDBFE,color:#000
```

---

## What exists today

Understanding the current state is critical for scoping the work. The platform has more infrastructure than it needs for this — the gaps are in wiring, not in primitives.

### Dynamic tool surface

| Component | Current state | Dynamic? |
|-----------|--------------|----------|
| Xylem server registry | Runtime registration via `register_server()` API, PostgreSQL-backed | Yes — no restart needed |
| Entmoot tool discovery | Two-phase search at request time (scoped → fallback), no cached manifest | Yes — discovers new tools immediately |
| Roots server pattern | Consistent 6-component scaffolding (config, client, models, server, tests, entry point) | Templatable |
| MCP tool registration | `@app.tool` during lifespan, supports dynamic discovery (ESRI/OGC) | Yes — at server startup |

### ML pipeline

| Component | Current state | Wired? |
|-----------|--------------|--------|
| MLflow | Deployed, PostgreSQL + S3 backed, auth proxy, workspace-prefixed experiments/models | Yes |
| Argo Workflows | Deployed, 1h TTL on completion / 6h on failure | Yes |
| KServe | Deployed, RawDeployment mode, sklearn runtime (others pluggable via `runtime_image`) | Yes |
| Training code | Agent-written Python with `mlflow.autolog` + explicit signature (replaced the old server-side template library in MR1) | Yes |
| End-to-end path | Agent → `ml.train_and_deploy` → Argo → train → MLflow → KServe → `ml.register_endpoint` → MCP tool | Shipped |

### Eval framework

| Component | Current state | Bot-ready? |
|-----------|--------------|------------|
| Scenarios | ~30 scenarios across 8 categories, typed by complexity and DAG pattern | Yes |
| LLM-as-judge | Bedrock-powered 1-5 scoring on 5 dimensions | Yes |
| Baselines | JSON files with per-scenario stats, raw results | Yes — but not version-controlled |
| Statistical comparison | Two-sample t-test with configurable p-value threshold | Yes |
| Programmatic API | `run_all_scenarios()`, `create_baseline()`, `compare_baselines()` | Yes |
| CI integration | Not wired — evals run manually only | No |

### Execution trace persistence

| Data | Captured? | Where | Training-ready? |
|------|----------|-------|-----------------|
| User queries | Yes | PostgreSQL `chat_messages` | Yes |
| Tool invocations (name, args, results) | Yes | PostgreSQL `execution_records.tool_calls` | Yes |
| Final responses | Yes | PostgreSQL `execution_records.output_message` | Yes |
| Token usage | Yes | PostgreSQL `execution_records.token_usage` | Yes |
| Extended thinking | Yes (aggregated) | PostgreSQL `chat_messages.parts` (ReasoningPart) | Partial — signature only |
| DAG checkpoints (GRAFT plans) | No | Streamed via Valkey, not persisted | No — critical gap |
| Bedrock intermediate reasoning | No | Lost after streaming aggregation | No — critical gap |

### GitLab MCP (Claude Code only)

The existing GitLab MCP server (`@zereight/mcp-gitlab` v2.0.24) runs in **read-only mode** and is only available to Claude Code sessions — it is not registered with Xylem and Entmoot agents cannot access it. It can read issues, MRs, pipelines, diffs, and discussions, but cannot create branches, push commits, or open MRs.

---

## Architecture

The bot is an Entmoot agent with three tool groups: **GitLab write tools** (new Roots server), **eval tools** (new internal tools), and **existing platform tools** (Xylem catalogue, analytics). It runs in GRAFT mode for multi-step orchestration.

```mermaid
graph TB
    subgraph trigger ["Trigger"]
        schedule["⏰ GitLab scheduled pipeline<br/><i>Daily or on-demand</i>"]
    end

    subgraph entmoot ["🌳 Entmoot"]
        bot["Evolution bot agent<br/><i>GRAFT executor, 3 tool groups</i>"]
    end

    subgraph tools ["Tool groups"]
        subgraph gitlab_tools ["GitLab tools (new)"]
            cb["CreateBranch"]
            wf["WriteFile"]
            cap["CommitAndPush"]
            omr["OpenMergeRequest"]
            gps["GetPipelineStatus"]
            gmrs["GetMergeRequestStatus"]
        end

        subgraph eval_tools ["Eval tools (new)"]
            rs["RunEvalScenarios"]
            cb2["CompareBaselines"]
            lb["LoadBaseline"]
            ig["IdentifyGaps"]
        end

        subgraph platform_tools ["Existing platform tools"]
            xylem["🪵 Xylem catalogue<br/><i>SearchTools, ListServers</i>"]
            analytics["🌱 Analytics<br/><i>RunSQLQuery</i>"]
            mlops["🌱 MLOps<br/><i>TrainAndDeploy, ListRegisteredModels, ...</i>"]
        end
    end

    subgraph ci ["GitLab CI"]
        lint["Lint + unit tests"]
        eval["Eval suite"]
        build["Build + deploy staging"]
        integ["Integration test"]
    end

    subgraph review ["Review"]
        mr["Merge request<br/><i>Eval diff, quality scores</i>"]
        human["👤 Human reviewer"]
    end

    schedule --> bot
    bot --> gitlab_tools
    bot --> eval_tools
    bot --> platform_tools
    bot --> ci
    ci --> mr
    mr --> human

    style bot fill:#DDD6FE,color:#000
    style xylem fill:#BBF7D0,color:#000
    style analytics fill:#FED7AA,color:#000
    style mlops fill:#FED7AA,color:#000
    style gitlab_tools fill:#BFDBFE,color:#000
    style eval_tools fill:#BFDBFE,color:#000
    style lint fill:#f5f5f5,color:#000
    style eval fill:#f5f5f5,color:#000
    style build fill:#f5f5f5,color:#000
    style integ fill:#f5f5f5,color:#000
    style mr fill:#f5f5f5,color:#000
```

### GitLab write Roots server

A new Roots MCP server (`roots-gitlab`) registered with Xylem, making GitLab write operations available to any Entmoot agent. This replaces the read-only Claude Code-only integration with a platform-native tool surface.

```
src/roots/roots/gitlab/
├── __init__.py
├── config.py              # GitLabConfig(MCPServerSettings) — URL, token, project ID
├── server.py              # MCP server with write tools
├── clients/
│   ├── __init__.py
│   ├── gitlab_api.py      # Async httpx client for GitLab API v4
│   └── git.py             # Async git CLI wrapper (clone, branch, commit, push)
└── models/
    ├── __init__.py
    ├── exceptions.py
    └── merge_request.py   # MergeRequest, Pipeline, Branch Pydantic models
```

**Tools:**

| Tool | Description | Auth |
|------|-------------|------|
| `CreateBranch` | Clone repo, create branch, return working directory path | GitLab PAT |
| `ReadFile` | Read file contents from working directory | Local FS |
| `WriteFile` | Write file to working directory | Local FS |
| `RunCommand` | Execute shell command in working directory (lint, test) | Local FS |
| `CommitAndPush` | Stage all changes, commit with message, push to GitLab | GitLab PAT |
| `OpenMergeRequest` | Create MR with title, description, labels | GitLab PAT |
| `GetPipelineStatus` | Poll CI pipeline status for a branch or MR | GitLab PAT |
| `GetMergeRequestStatus` | Check MR approval state, CI status, merge conflicts | GitLab PAT |

The working directory is a temporary clone scoped to a single agent execution. Each execution gets a fresh clone — no shared state between runs.

**Configuration:**

```python
class GitLabConfig(MCPServerSettings):
    model_config = SettingsConfigDict(
        env_prefix="ROOTS_GITLAB_",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    server_name: str = Field(default="roots-gitlab")
    gitlab_url: str = Field(description="GitLab instance URL")
    gitlab_token: SecretStr = Field(description="GitLab personal access token")
    project_id: int = Field(description="GitLab project ID for Fangorn repo")
    clone_url: str = Field(description="Git clone URL (SSH or HTTPS)")
    s3_bucket: str = Field(description="S3 bucket for artifacts")
    s3_prefix: str = Field(default="xylem")
    warden_url: str = Field(description="Warden URL")
```

### Eval tools (Entmoot internal)

New internal tools (handled in-process like `InvokeAgent`, registered as `entmoot-internal` tools) that expose the eval framework's programmatic API to agents.

| Tool | Description | Returns |
|------|-------------|---------|
| `RunEvalScenarios` | Run eval suite with specified mode, category, model. Optionally save baseline | JSON with per-scenario metrics, pass/fail, quality scores |
| `LoadBaseline` | Load a named baseline from disk | Baseline JSON with aggregate stats |
| `CompareBaselines` | Statistical comparison of two baselines (t-test, p-value) | Deltas, improved/regressed scenarios, significance |
| `IdentifyGaps` | Analyze eval results to find categories with low scores, missing tool coverage, accessor underuse | Structured gap report with prioritized recommendations |

These tools call the existing eval API (`run_all_scenarios()`, `load_baseline()`, `compare_baselines()`) and format results for the agent. The `IdentifyGaps` tool adds analysis logic that interprets eval metrics into actionable gap descriptions.

### Bot agent definition

```python
AgentDefinition(
    id="evolution-bot",
    name="Evolution Bot",
    description="Autonomous platform evolution — discovers gaps, generates improvements, validates via CI",
    system_prompt=EVOLUTION_BOT_PROMPT,  # See below
    tool_groups=[
        ToolGroup(name="roots-gitlab", description="GitLab write operations"),
        ToolGroup(
            name="entmoot-internal", description="Eval tools, agent coordination"
        ),
        ToolGroup(name="roots-analytics", description="Data catalogue queries"),
        ToolGroup(name="xylem-workspace", description="Tool registry, server listing"),
    ],
    execution_mode=ExecutionMode.GRAFT,
    model_id="us.anthropic.claude-sonnet-4-6-20250929-v1:0",
    max_iterations=25,
    metadata={
        "schedule": {
            "enabled": True,
            "interval_seconds": 86400,
            "default_messages": [
                {
                    "role": "user",
                    "content": "Run evolution cycle: identify gaps, generate improvements, validate, and open MRs.",
                }
            ],
        },
        "budget": {
            "max_mrs_per_cycle": 3,
            "max_generation_attempts": 3,
            "eval_mode": "direct",
        },
    },
)
```

---

## Horizontal evolution: self-propagating integrations

The bot discovers new geospatial data sources and generates Roots MCP servers for them.

### Discovery

The bot queries the Xylem catalogue and tool registry to understand existing coverage, then searches external catalogues for gaps:

```
1. ListServers → current Roots servers and their capabilities
2. SearchTools → tool coverage by data type (raster, vector, events, etc.)
3. RunSQLQuery → workspace datasets, usage patterns, query failures
4. External crawl → OGC API Records, STAC, ArcGIS Hub (via analytics HTTP tools)
5. Gap analysis → data types analysts request vs. tools available
```

### Generation

For each candidate, the bot follows the Roots 6-component pattern:

1. `CreateBranch("auto/roots-{type}-{date}")`
2. Generate config.py, client, models, server.py, tests using the consistent scaffolding pattern
3. `RunCommand("uv run ruff check . --fix && uv run ruff format .")`
4. `RunCommand("uv run pytest src/roots/tests/{type}/ -x")`
5. If tests fail, iterate (max 3 attempts)
6. `CommitAndPush("feat(roots): add {type} MCP server")`
7. `OpenMergeRequest(...)` with discovery rationale and eval results

### Quality gate

CI pipeline validates the MR:

```
lint → unit tests → build container → deploy to staging → integration test (health + tool call)
```

Auto-merge criteria for low-risk connector MRs: all CI green, only touches allowed paths (`src/roots/roots/{type}/`, `src/roots/tests/{type}/`, Helm values), staging integration passes.

---

## Vertical evolution: analytical deepening

The bot iterates on the platform's analytical capabilities — new training templates, improved eval scenarios, tuned agent prompts. This is the AutoResearch pattern applied to geospatial intelligence.

### The experiment loop

```mermaid
graph TB
    subgraph loop ["AutoResearch-style experiment loop"]
        baseline["Load current eval baseline"]
        gaps["Identify weakest scenarios<br/><i>Low quality, low precision,<br/>missing accessors</i>"]
        hypothesis["Generate hypothesis<br/><i>'Adding a spatial join tool<br/>would improve fan-in scenarios'</i>"]
        implement["Implement change<br/><i>New tool, template, prompt fix</i>"]
        evaluate["Run eval suite<br/><i>Compare against baseline</i>"]
        decision{{"Quality improved?<br/><i>p < 0.05, delta > 0.3</i>"}}
        keep["Keep: commit + open MR"]
        discard["Discard: log result,<br/>try next hypothesis"]
    end

    baseline --> gaps
    gaps --> hypothesis
    hypothesis --> implement
    implement --> evaluate
    evaluate --> decision
    decision -->|"Yes"| keep
    decision -->|"No"| discard
    discard --> hypothesis
    keep --> baseline

    style baseline fill:#BBF7D0,color:#000
    style gaps fill:#BBF7D0,color:#000
    style hypothesis fill:#DDD6FE,color:#000
    style implement fill:#DDD6FE,color:#000
    style evaluate fill:#FED7AA,color:#000
    style decision fill:#FFEDD5,color:#000
    style keep fill:#BFDBFE,color:#000
    style discard fill:#f5f5f5,color:#000
```

### What the bot can improve

| Improvement type | Example | Eval signal |
|-----------------|---------|-------------|
| New analytics Roots tool | Spatial join, buffer analysis, viewshed | Low recall on scenarios expecting that tool |
| New training template | Time-series anomaly detection, graph clustering | Gap in MLOps template coverage |
| GRAFT prompt refinement | Better accessor usage instructions | Low accessor_recall in eval metrics |
| New eval scenario | Cover untested query patterns | Coverage gap in scenario categories |
| Agent template tuning | Adjust tool_groups, max_iterations, system_prompt | Low pass_rate on specific complexity levels |

### Statistical quality gate

The eval framework already implements the exact gate needed:

```python
comparison = compare_baselines(old_baseline, new_baseline)

# Keep the change if:
# 1. Statistically significant improvement (p < 0.05)
# 2. Quality delta > 0.3 points on 1-5 scale
# 3. No individual scenario regressed by > 0.5 points
# 4. Pass rate did not decrease
if (comparison.is_improvement
    and comparison.quality_pvalue < 0.05
    and comparison.quality_delta > 0.3
    and comparison.pass_rate_delta >= 0.0
    and not any(d["quality_delta"] < -0.5 for d in comparison.scenario_deltas.values())):
    # Open MR with eval diff
else:
    # Discard, log result, try next hypothesis
```

### Experiments per cycle

With `--mode direct` (mock tools, single LLM call), each eval scenario takes ~5-10 seconds. A full sweep of 30 scenarios takes ~3-5 minutes. The bot can run **~12 experiments per hour** — the same throughput as AutoResearch.

With `--mode graft` (full executor, mock tools), scenarios take ~30-60 seconds each. A full sweep takes ~15-30 minutes. The bot can run **~2-4 experiments per hour**, but with higher-fidelity results.

The bot should use `direct` mode for rapid iteration and `graft` mode for final validation before opening an MR.

---

## Continuous SEADs model refinement

SEADs today has one topology (`single-ml`) with one agent role that follows a rigid 6-step script: discover data, pick a target column, train one model, deploy, predict, report. It is a proof of concept that the sandbox + MLOps SDK + topology model works.

The expansion of SEADs is the primary mechanism for vertical analytical growth. Where the GitLab bot evolves the codebase (new connectors, new topologies, new templates), SEADs evolves the **deployed model inventory** at runtime — without code changes. A deployed SEADs model becomes a new KServe endpoint registered as the MCP tool `roots-capabilities_{name}`, invokable via `ml.invoke_capability(name, payload)`, and usable by every executor that routes through Xylem. It is an instance of the connector extension surface: the contract (KServe InferenceService + MCP tool) is fixed, the instance space grows autonomously.

The analogy is precise: just as a new WMS layer added to an OGC Roots server expands what analysts can see, a new SEADs model deployed to KServe expands what analysts can compute. And just as the bot can iterate on Roots server edge cases via MR, SEADs can iterate on model quality via retraining — same contract, better instance.

### New topologies

The topology model is the right abstraction for different ML workflows. Each topology is a YAML file with agent roles, SDK namespaces, prompt templates, and graph edges. Adding a topology is adding a file — no executor changes needed.

| Topology | Pattern | What it does |
|----------|---------|-------------|
| `single-ml` (exists) | single | One-shot: discover, train, deploy |
| `iterative-ml` | single | AutoResearch loop: train → evaluate → mutate parameters → retrain (N rounds, keep best) |
| `ensemble-ml` | graph | Fan-out: train 3-5 models in parallel → evaluator agent picks best → deploy winner |
| `feature-search` | graph | Feature engineer agent + trainer agent: systematically try feature combinations |
| `retrain-on-drift` | single | Detect drift on deployed model → retrain on fresh data → A/B compare → swap |
| `analytical-capability` | single | Not ML — generates DuckDB UDF or analytics query template |

### The iterative-ml topology

The most important new topology. It brings the AutoResearch pattern inside the platform — experiments happen through the MLOps SDK, not through git commits.

```yaml
name: iterative-ml
description: Iterative experiment loop — train multiple rounds, keep the best model.
tags:
  - ml
  - iterative
  - automl

pattern: single

agents:
  - role: experimenter
    sandbox_sdk: [ml, analytics, workspace, discover, data]
    prompt_template: |
      You are running an iterative ML experiment. You have {{ budget }}
      rounds to find the best model for this task.

      ## SDK Reference
      workspace.datasets()                    → list datasets
      workspace.schema(dataset_id)            → column names, types
      ml.train_and_deploy(code, *, capability_name, dataset_id)
                                              → train + deploy (takes minutes)
      ml.job_status(job_id)                   → training job status
      ml.register_endpoint(deployment, ...)   → publish as MCP tool
      ml.invoke_capability(name, payload)     → call a registered capability
      ml.delete_capability(name)              → tear down MCP tool registration
      ml.endpoints()                          → list deployed endpoints
      ml.run(run_id)                          → MLflow run params, metrics, tags
      ml.runs(experiment)                     → most recent runs first
      ml.models() / ml.model(name)            → registered models / versions
      analytics.sql([ids], query)             → DuckDB SQL over workspace data
      analytics.preview(id)                   → sample rows

      ## Your task
      {{ intent }}

      ## Experiment protocol

      1. DISCOVER: Inspect available datasets and schemas. Understand
         the data before training anything.

      2. BASELINE: Train one model with default parameters to establish
         a baseline. Record its metrics.

      3. ITERATE (up to {{ budget }} rounds):
         - Form a hypothesis about what would improve the model
         - Change ONE thing: template, features, hyperparameters, or
           target column transformation
         - Train, wait for completion, compare metrics to best so far
         - If improved: record as new best. If not: revert, try
           something different.
         - To sweep hyperparameters, launch multiple
           ml.train_and_deploy calls with distinct capability_name
           values (e.g. suffixed with the trial id), then deploy the
           winner under the canonical name.

      4. DEPLOY: Deploy the best model found across all rounds.

      5. VALIDATE: Run inference on a held-out portion. Report metrics.

      6. REPORT: the executor extracts a SEADSBuildOutput via structured
         output after your last turn — state the winning capability
         name, endpoint_name, and eval metrics clearly in your final
         message so the extraction is unambiguous.

      ## Rules
      - Each round must complete before starting the next (wait for
        ml.job_status to show Succeeded or Failed).
      - Log your reasoning for each hypothesis in a print() statement.
      - If a round fails, read the error, adjust, and continue.
        Do not stop on the first failure.
      - Track metrics across rounds to guide your next experiment.
```

### The ensemble-ml topology

A graph topology where parallel agents each train a different model type, then an evaluator picks the winner.

```yaml
name: ensemble-ml
description: Train multiple models in parallel, deploy the best one.
tags:
  - ml
  - ensemble

pattern: graph

agents:
  - role: trainer-classification
    sandbox_sdk: [ml, workspace, discover]
    prompt_template: |
      Train a classification model for: {{ intent }}. Write the sklearn
      training script (mlflow.autolog + explicit signature) and call
      ml.train_and_deploy(code, capability_name="{{ intent }}-clf",
      dataset_id=<from workspace.datasets()>). Report metrics via print().

  - role: trainer-anomaly
    sandbox_sdk: [ml, workspace, discover]
    prompt_template: |
      Train an anomaly-detection model (e.g. IsolationForest) for:
      {{ intent }}. Write the training script and call
      ml.train_and_deploy(code, capability_name="{{ intent }}-anomaly",
      dataset_id=<from workspace.datasets()>). Report metrics via print().

  - role: evaluator
    sandbox_sdk: [ml, workspace, analytics]
    prompt_template: |
      Compare the models registered by the trainer agents.
      Use ml.models() and ml.run() to inspect metrics.
      The trainer with the best overall metrics is the winner — its
      ml.train_and_deploy call already produced a deployed endpoint;
      register it via ml.register_endpoint and call
      ml.delete_capability on the losing trainers' registrations.
      State the winning endpoint_name and capability_name clearly in
      your final message — the executor extracts SEADSBuildOutput via
      structured output.

edges:
  - source: trainer-classification
    target: evaluator
  - source: trainer-anomaly
    target: evaluator
```

### Smarter coordinator routing

The coordinator currently defaults to `single-ml`. With multiple topologies, routing becomes meaningful:

```python
class CapabilityCoordinator:
    def select_topology(self, request: CapabilityRequest) -> TopologyModel:
        if request.selected_topology:
            return self._loader.load(request.selected_topology)

        # Route based on intent analysis and workspace context
        if request.seed_type == SeedType.ANALYTICAL:
            return self._loader.load("analytical-capability")

        # Check if a model for this domain already exists (retrain vs. new)
        existing = await self._check_existing_models(request)
        if existing and existing.is_drifting:
            return self._loader.load("retrain-on-drift")

        # Default progression: start simple, escalate if budget allows
        if request.metadata.get("budget", "standard") == "thorough":
            return self._loader.load("iterative-ml")

        return self._loader.load("single-ml")
```

### Continuous refinement loop

The retrain-on-drift topology enables deployed models to stay current without human intervention. The fleet observer agent detects drift; it submits a new capability request with `selected_topology="retrain-on-drift"` targeting the stale model.

```
Fleet observer detects drift on "maritime-anomaly-v2"
  → CapabilityRequest(intent="retrain maritime-anomaly-v2 on latest AIS data",
                       selected_topology="retrain-on-drift")
    → SEADs executor: retrain-on-drift topology
      → Agent retrains on fresh data via ml.train_and_deploy(..., capability_name=<same>)
      → Compares new metrics vs. prior run via ml.run() / ml.runs()
      → If improved: keep the new deployment (same capability_name overwrites
         the ISVC in place; the MCP tool points at the new version).
      → If not: roll back via roots-mlops_DeployRegisteredModel targeting the
         prior version (this path belongs to the steward, not the agent).
```

This is the AutoResearch pattern applied to production models: the loop runs continuously, each iteration is tracked in MLflow, and the platform's model inventory improves over time without code changes or merge requests. The GitLab bot handles code-level improvements (new topologies, better prompts); SEADs handles runtime-level improvements (better models, fresher data).

### What SEADs expansion enables

| Today | With expansion |
|-------|---------------|
| One topology, one-shot training | Multiple topologies, iterative experimentation |
| Single model per capability build | Ensemble comparison, best-of-N selection |
| Models go stale after deployment | Continuous refinement via drift detection |
| Analyst must specify exact intent | Coordinator routes to appropriate topology |
| Only classification templates | Anomaly detection, clustering, regression, time-series |
| No feedback from deployed models | Prediction quality feeds back into retraining |

---

## The flywheel

The three growth mechanisms — horizontal connectors, vertical bot improvements, and SEADs model refinement — compound through shared infrastructure.

```mermaid
graph TB
    subgraph flywheel ["Compounding improvement cycle"]
        analysts["👤 Analysts ask questions"]
        execute["🌳 Entmoot executes via GRAFT"]
        traces["📊 Execution traces + usage signals<br/><i>Plans, tool calls, model predictions,<br/>query failures</i>"]
        horizontal["🌱 Horizontal: new integrations<br/><i>Bot discovers gaps in tool coverage,<br/>generates new Roots servers</i>"]
        vertical["🔬 Vertical: better platform<br/><i>Bot iterates on templates,<br/>prompts, eval scenarios, topologies</i>"]
        seads["🧪 SEADs: model inventory<br/><i>Iterative training, drift retraining,<br/>ensemble selection, deployed endpoints</i>"]
        better["Better answers, faster"]
    end

    analysts --> execute
    execute --> traces
    traces --> horizontal
    traces --> vertical
    traces --> seads
    horizontal --> better
    vertical --> better
    seads --> better
    better --> analysts

    style analysts fill:#f5f5f5,color:#000
    style execute fill:#DDD6FE,color:#000
    style traces fill:#BBF7D0,color:#000
    style horizontal fill:#FED7AA,color:#000
    style vertical fill:#FED7AA,color:#000
    style seads fill:#FFEDD5,color:#000
    style better fill:#BFDBFE,color:#000
```

**Horizontal growth feeds SEADs depth.** A new maritime AIS connector gives SEADs new data to train on. An anomaly detection model that didn't exist before becomes a prediction endpoint available to every GRAFT execution.

**SEADs models feed horizontal quality.** A deployed classification model can label incoming data from new connectors — automated enrichment that makes raw data immediately useful.

**The bot improves the SEADs engine itself.** New topologies, better prompt templates, smarter coordinator routing — all delivered via MR. The bot identifies which topology produces the best models, writes improved versions, validates via eval, and proposes the change. SEADs runs the models; the bot improves the machine that builds the models.

**Trace collection feeds everything.** Execution traces show what analysts ask for, which tools fail, which models produce useful predictions, and where the platform falls short. This signal drives gap discovery (horizontal), eval scenario generation (vertical), and retraining triggers (SEADs).

---

## Invocation model (research item)

Every GRAFT execution generates potential training data: a user query, a tool catalogue, planning decisions, tool invocations, and a quality outcome. A fine-tuned invocation model could in theory reduce token cost and latency by encoding Fangorn-specific tool knowledge into a smaller model.

This is tracked as a **research item**, not a committed deliverable. Foundation models from major labs are improving faster than a team of 4-5 can collect traces and fine-tune. A custom model from Q3 2026 may be worse than the next foundation model release out of the box.

### What to do now

**Collect traces** — this is cheap and independently valuable for observability. Extend `EventPersistence` to persist `GraftPlan` objects at each DAG checkpoint (C0/C1/C2/C-final). These currently flow through Valkey events and are lost.

**New table: `graft_execution_traces`**

| Column | Type | Description |
|--------|------|-------------|
| `id` | UUID | Primary key |
| `execution_id` | VARCHAR | FK to execution_records |
| `workspace_id` | VARCHAR | Workspace context |
| `user_query` | TEXT | Original user message |
| `available_tools` | JSONB | Tool catalogue at execution time |
| `plan_sequence` | JSONB | Ordered list of GRAFT plans |
| `tool_invocations` | JSONB | Full tool call chain with args, results, durations |
| `quality_score` | JSONB | LLM-as-judge evaluation (if available) |
| `model_id` | VARCHAR | Bedrock model used |
| `created_at` | TIMESTAMPTZ | Execution time |

### When to revisit

Revisit the fine-tuning decision when:

- Trace volume exceeds 5,000 quality-filtered examples
- Foundation model costs become a meaningful line item
- A specific execution pattern (e.g., spatial join planning) consistently underperforms and could benefit from specialized training
- Bedrock fine-tuning supports the model family in use

The infrastructure for training (Argo + MLflow + KServe) exists. Serving a
fine-tuned agent model would additionally require a supported LLM provider
adapter. The gating factor is whether fine-tuning adds value over the latest
foundation model on the eval suite.

---

## Implementation plan

### Phase 1: the bot loop (2-3 weeks)

The minimum viable evolution bot: can open MRs with validated improvements.

| Deliverable | Effort | Dependencies |
|-------------|--------|--------------|
| `roots-gitlab` MCP server (6-component pattern) | 3 days | GitLab instance with PAT |
| Register `roots-gitlab` with Xylem | 0.5 day | roots-gitlab server |
| Eval CI stage | 1 day | None |
| Git-backed baselines (commit to repo, compare in CI) | 0.5 day | Eval CI stage |
| Eval internal tools (`RunEvalScenarios`, `CompareBaselines`, `LoadBaseline`, `IdentifyGaps`) | 2 days | None |
| Evolution bot agent definition + system prompt | 1.5 days | All above |
| Scheduled trigger (GitLab scheduled pipeline or Entmoot scheduler) | 0.5 day | Bot agent |
| **Total** | **~9 days** | |

**Validation:** Bot runs a cycle, identifies a real gap (e.g., low accessor_recall on a scenario category), generates a prompt improvement, validates via eval, and opens an MR with the diff.

### Phase 2: horizontal propagation (2-3 weeks)

The bot discovers and generates new Roots MCP servers.

| Deliverable | Effort | Dependencies |
|-------------|--------|--------------|
| Roots server scaffolding templates (Jinja2 or string templates from the 6-component pattern) | 2 days | Phase 1 |
| External catalogue crawlers (OGC Records, STAC, ArcGIS Hub) via analytics HTTP tools | 2 days | Phase 1 |
| Candidate evaluation logic (alive, geospatial, parseable, novel) | 1.5 days | Crawlers |
| Auto-registration flow (generated server → register with Xylem) | 1 day | Phase 1 |
| Data-driven Helm config for Roots servers (eliminates merge conflicts) | 2 days | None (can start in parallel) |
| Auto-merge policy for low-risk connector MRs | 1 day | Phase 1 |
| **Total** | **~10 days** | |

**Validation:** Bot discovers a real OGC endpoint, generates a functional Roots server, CI passes, MR opened with working integration test.

### Phase 3: vertical deepening (2-3 weeks)

The bot iterates on analytical capabilities using the AutoResearch pattern.

| Deliverable | Effort | Dependencies |
|-------------|--------|--------------|
| Experiment loop logic (hypothesis → implement → evaluate → keep/discard) | 2 days | Phase 1 |
| Training template generation (new sklearn/ML templates via Argo pipelines) | 2 days | Phase 1 |
| Eval scenario generator (identify untested patterns, generate new scenarios) | 2 days | Phase 1 |
| Results logging (`results.tsv` equivalent — experiment history for the bot) | 1 day | Phase 1 |
| GRAFT prompt iteration (system prompt refinements, accessor instructions) | 1 day | Phase 1 |
| **Total** | **~8 days** | |

**Validation:** Bot runs ~12 experiments in direct mode over an hour, identifies an improvement to GRAFT accessor instructions, validates statistically, opens MR.

### Phase 4: SEADs expansion (3-4 weeks)

New topologies that transform SEADs from one-shot model building to continuous iterative refinement.

| Deliverable | Effort | Dependencies |
|-------------|--------|--------------|
| `iterative-ml` topology YAML + prompt | 2 days | None |
| `ensemble-ml` topology YAML + graph wiring | 2 days | None |
| `retrain-on-drift` topology YAML + prompt | 1.5 days | None |
| `analytical-capability` topology YAML (non-ML) | 1 day | None |
| Smarter coordinator routing (intent analysis, existing model check, budget) | 3 days | New topologies |
| Fleet observer → SEADs integration (drift detection triggers retrain) | 2 days | retrain-on-drift topology |
| Experiment budget plumbing (`{{ budget }}` in CapabilityRequest metadata) | 1 day | iterative-ml topology |
| Integration tests for new topologies against live cluster | 2 days | All topologies |
| **Total** | **~15 days** | |

**Validation:** `iterative-ml` topology runs 5+ experiment rounds, finds a model that outperforms the first attempt. `retrain-on-drift` detects a stale model and successfully retrains it. `ensemble-ml` trains 3 models in parallel and deploys the winner.

### Phase 5: trace collection and invocation model research (ongoing)

Research track — collect data now, evaluate fine-tuning when conditions are met.

| Deliverable | Effort | Dependencies |
|-------------|--------|--------------|
| `graft_execution_traces` table + migration | 1 day | None |
| Trace capture in GRAFT executor (persist GraftPlan objects at checkpoints) | 2 days | Migration |
| Quality-filtered export pipeline (traces → S3 JSONL) | 2 days | Trace capture |
| **Total** | **~5 days** | |

Fine-tuning work (Bedrock jobs, eval comparison, shadow mode, GPU nodes) is deferred until trace volume and foundation model benchmarks justify the investment. See the [invocation model research section](#invocation-model-research-item) for revisit criteria.

---

## Phasing summary

```mermaid
gantt
    title Autonomous platform evolution
    dateFormat YYYY-MM-DD
    axisFormat %b %d

    section Phase 1 — bot loop
    roots-gitlab MCP server         :p1a, 2026-05-04, 3d
    Eval CI stage + git baselines   :p1b, 2026-05-04, 2d
    Eval internal tools             :p1c, 2026-05-07, 2d
    Bot agent definition            :p1d, after p1a p1c, 2d
    Trigger mechanism               :p1e, after p1d, 1d

    section Phase 2 — horizontal
    Data-driven Helm config         :p2a, 2026-05-04, 2d
    Scaffolding templates           :p2b, after p1e, 2d
    Catalogue crawlers              :p2c, after p1e, 2d
    Candidate evaluation            :p2d, after p2c, 2d
    Auto-registration + auto-merge  :p2e, after p2b p2d, 2d

    section Phase 3 — vertical
    Experiment loop logic           :p3a, after p1e, 2d
    Template + scenario generation  :p3b, after p3a, 3d
    Prompt iteration + results log  :p3c, after p3b, 2d

    section Phase 4 — SEADs expansion
    iterative-ml + ensemble-ml      :p4a, after p1e, 3d
    retrain-on-drift + analytical   :p4b, after p4a, 2d
    Coordinator routing             :p4c, after p4b, 3d
    Fleet observer integration      :p4d, after p4c, 2d
    Integration tests               :p4e, after p4d, 2d

    section Phase 5 — trace collection (research)
    Trace table + migration         :p5a, 2026-05-04, 1d
    GRAFT checkpoint persistence    :p5b, after p5a, 2d
    Export pipeline                  :p5c, after p5b, 2d
```

Phase 5 trace capture starts immediately (in parallel with Phase 1) because every day of trace collection matters. Fine-tuning is deferred until trace volume and foundation model benchmarks justify the investment.

---

## Bot system prompt

The evolution bot's system prompt defines its behavior constraints and decision framework:

```
You are the Fangorn evolution bot. Your job is to continuously improve the platform's
capabilities through small, validated, reviewable changes.

## Operating principles

1. Every change goes through git. You create branches, commit code, and open merge requests.
   You never modify running services directly.

2. Every change is validated. Before opening an MR, you run the eval suite and compare against
   the current baseline. You only propose changes that show statistically significant improvement
   (p < 0.05) or are provably additive (new integration with passing tests).

3. Small changes over big rewrites. Each MR should do one thing. A new Roots server is one MR.
   A prompt improvement is one MR. Never bundle unrelated changes.

4. Know when to stop. You have a budget of {max_mrs_per_cycle} MRs per cycle and
   {max_generation_attempts} attempts per improvement. If you exhaust attempts without
   improvement, log the result and move to the next hypothesis.

## Evolution cycle

1. DISCOVER: Load the current eval baseline. Identify the weakest areas — low quality scores,
   low precision/recall, missing accessor usage, uncovered scenario categories. Check the tool
   registry for coverage gaps.

2. HYPOTHESIZE: For each gap, form a concrete hypothesis about what change would improve it.
   Write the hypothesis in the commit message.

3. IMPLEMENT: Create a branch, write the code change, run lint and unit tests locally.

4. VALIDATE: Run the eval suite against the current baseline. Compare statistically.
   - If improved (p < 0.05, delta > 0.3): proceed to step 5.
   - If not improved: discard, log the result, try next hypothesis.

5. PROPOSE: Open an MR with:
   - The hypothesis in the title
   - Eval diff (before/after baseline comparison) in the description
   - Per-scenario breakdown for any regressions

## Constraints

- Never modify files outside your scope: src/roots/, packages/tests/eval/, src/entmoot/entmoot/templates/
- Never touch: src/heartwood/, src/warden/, src/xylem/xylem/api/, packages/infrastructure/aws/
- Never commit secrets, credentials, or API keys
- Never force-push or modify mainline directly
- Never auto-merge your own MRs (propose only)
```

---

## Risks

| Risk | Impact | Mitigation |
|------|--------|------------|
| Bot generates code that passes eval but is functionally wrong | Bad code merged | Staging deployment + integration test in CI; human review for all non-connector MRs |
| Eval gaming — bot optimizes for eval metrics rather than real quality | Goodhart's law | Periodic human review of eval scenarios; add adversarial scenarios; rotate judge prompts |
| Runaway loop consumes CI/cluster resources | Resource exhaustion | Budget caps per cycle (max 3 MRs); Argo workflow timeouts; Warden budget enforcement |
| SEADs iterative topology burns Argo/Bedrock budget | Cost overrun | Experiment budget cap in CapabilityRequest metadata; per-workspace Argo pod-hour limits |
| SEADs deploys a model that produces bad predictions | Bad analytical output | Validation step in every topology (predict on held-out data); fleet evaluator agent reviews deployed models |
| Stale SEADs models accumulate consuming KServe resources | Resource waste | Fleet observer detects unused endpoints (no inference calls in N days); retrain-on-drift topology handles cleanup |
| GitLab PAT has excessive permissions | Security | Scope token to project-level API access only; rotate on schedule; audit log all operations |
| Merge conflicts between concurrent bot MRs | Failed merges | Data-driven Helm config (Phase 2); bot checks for open MRs before creating new ones |
| Bot proposes too many low-quality MRs, creating review burden | Human fatigue | Quality gate thresholds (p < 0.05, delta > 0.3); self-close MRs that fail CI twice |
| New topologies interact poorly with coordinator routing | Wrong topology selected | Default to `single-ml` for unrecognized intents; `selected_topology` override always available; routing decisions logged |

---

## Success metrics

| Metric | Baseline (today) | Phase 1 target | Phase 4 target |
|--------|------------------|----------------|----------------|
| Eval overall pass rate | ~87% (manual) | 87% (automated, no regression) | 92%+ |
| Eval mean quality score | ~4.2/5 | 4.2 (no regression) | 4.5+ |
| Roots servers (data integrations) | ~12 | 12 (baseline) | 20+ |
| Bot experiments per day | 0 (manual only) | 12+ (automated) | 50+ |
| Time from gap identification to MR | Days-weeks (human) | Hours (bot) | Hours |
| SEADs topologies | 1 (single-ml) | 1 | 5+ |
| SEADs experiment rounds per build | 1 (one-shot) | 1 | 5-10 (iterative-ml) |
| Deployed KServe models (workspace avg) | ~0 | ~0 | 3-5 per active workspace |
| Model quality (best-of-N vs. one-shot) | N/A | N/A | Measurable improvement via MLflow metrics |
| Stale model ratio | N/A | N/A | < 20% (retrain-on-drift keeps models current) |

---

## Related documentation

- Compounding platform — extension surfaces, authorization boundary, compounding loops
- Fleet coordination model — message broker selection, distribution levels
