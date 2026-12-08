# Eval Auditor

Open-ended auditor that finds Fangorn agent-quality weaknesses. An LLM auditor
(Strands agent, Bedrock) inspects the environment, runs live probes against the
target agent, judges and classifies each probe, records evidence-backed finding
claims, and proposes candidate eval scenarios.

Two modes, one per run. **Seed mode** investigates a realistic analyst workflow
end to end, with dimensions classifying findings inside that scenario. **Lens
mode** investigates one focused weakness category. Seeds and lenses never form a
Cartesian product: `audit` requires exactly one mode and exits 1 otherwise;
`reaudit --fail-on-regression` exits 2 on regressions or new issues.

A probe waits up to `AuditConfig.probe_timeout_s` seconds for the target
execution to finish; it defaults to `EvalConfig.eval_poll_timeout`
(`FANGORN_EVAL_POLL_TIMEOUT`, the target's execution limit) and `--probe-timeout`
on `audit`/`reaudit` overrides it. `TIMEOUT` means the runner's poll deadline cut
the execution off; the probe is graded on its partial transcript. `SLOW` is
latency only — a completed probe slower than the classifier's
`SLOW_THRESHOLD_MS` — never a score. Lower the timeout only to probe latency
deliberately.

Entry point `uv run python -m packages.tests.eval.harness audit --help` (also
`reaudit`, `publish`); the CLI help is the authority on flags and on probe budgets
(`--budget-per-lens` 6, `--budget` 8 per seed). `AuditConfig` (`models.py`) owns the
other defaults — the auditor/target/judge model ids, the default `chat` mode/agent,
and the 20-probe `AuditBudget` fallback used when no budget is passed.
`auditor/config.py` builds it: `load_audit_config(**overrides)` layers
`AuditSettings` (`FANGORN_WORKSPACE_ID`, `FANGORN_GATEWAY_URL`) and caller
overrides onto `AuditConfig`.

## Persistence

Runs, the run index, and raw probe traces (independently re-inspectable) live
under `~/.fangorn-eval/audits/`. Strands session snapshots for `audit <audit_id>`
resume are written only by `--interactive` runs, at `sessions/<audit_id>.json`
there. Traces are keyed by `execution_id`, so a reused
execution ID overwrites its trace. Every run auto-logs to MLflow experiment
`audit` (best effort; failures print a warning and never fail the run) and
surfaces in the eval viewer's **Audits** tab via `serve`.

## Seeds, Dimensions, Lenses

`seeds/*.yaml`, `dimensions/*.yaml`, `lenses/*.yaml`, each with a matching
`*_loader.py`; the ID is the filename stem. A seed describes a realistic Fangorn
analyst situation, not a preselected bug; its `controls` are grounding probes that
separate real weaknesses from normal limitations. `_build_seed_user_message` raises
`ValueError` if a seed references a dimension with no YAML file, so a seed must
only list IDs present in `dimensions/`.

Dimensions are seed-mode labels and rubrics — never separate runs. The auditor
prompt expands each seed dimension ID into its description plus guidance lines.
`record_finding` in seed mode **rejects** a `subject="target"` finding with no
dimensions, and rejects any dimension not declared by the running seed;
non-target findings should leave dimensions empty. Put seed-mode rubric language
in `dimensions/`, never in `lenses/`.

After a lens run, confirmed target findings with a `focus_area` are appended to
that lens YAML's `discovered` list. These are suggestions, not rails: only
human-authored `focus_areas` reach the prompt unless `--include-discovered` is
passed. Seed mode never mutates lens YAML, and lens YAML never defines seed
dimensions.

## Architecture

```text
cli.py -> orchestrator.py (run_audit | run_seed_audit | run_reaudit)
       -> {seeds,lenses,dimensions}_loader.py
       -> loop.py: run_lens | run_seed | resume_session  (Strands auditor agent)
          -> tools.py -> runner._evaluate_scenario_live -> judges/llm_judge.py
                      -> classifier.py -> store.py (run/trace/session)
       -> reauditor.py (LLM comparator) -> mlflow_logger.log_audit
       -> publish.py (audit JSON in the repo)
```

Auditor tools (`AUDITOR_TOOLS`): the four `inspect_*` tools, `run_probe`,
`list_probe_history`, `record_finding`, `propose_candidate_scenario`, `end_audit`.
`REAUDIT_TOOLS` adds `inspect_baseline` and `replay_baseline_probe`. The auditor
chooses its own strategy; working questions stay in its reasoning, not in state.

`loop.py` tools are module-level `@tool` functions reading module globals
(`_config`, `_probes`, `_findings`, `_current_lens`, `_active_context`), reset by
`run_lens` / `run_seed`. One audit unit per interpreter — never run audit units
concurrently in one process. `AuditConfig.concurrency` exists but lenses run sequentially.

`AuditConfig.synthesizer_model`, `critic_model`, and `determinism_reruns` are
declared but unused; `AuditRun.report` and `critic_verdict` stay `None`. Do not
document a synthesizer or critic stage until one exists.

## Probes

`run_probe` wraps `runner._evaluate_scenario_live`, scores with `LLMJudge`,
classifies, and persists the trace. Non-obvious behaviour:

- Probes always execute an **eval-managed clone** of the target Agent definition
  carrying `config.target_model`; no per-request `model_id` reaches
  `/api/v1/executions`. Clone IDs are deterministic (`eval-{agent}-{model}-{hash}`)
  and reused across runs. Clones persist for inspection unless
  `--cleanup-agents-on-completion` scopes them to the run and deletes them at the end.
- `inspect_agent_capabilities` and `inspect_datasets` call the gateway from
  `AuditConfig` (`FANGORN_GATEWAY_URL`, `FANGORN_WORKSPACE_ID`);
  `inspect_coverage` and `inspect_past_results` read the local datasets and results
  store. Probe execution resolves its endpoint independently through `EvalConfig`
  (`FANGORN_ENTMOOT_URL` overriding the gateway). Keep them pointed at the same
  cluster.
- Probe budget is enforced by count only. `AuditBudget.max_cost_usd` exists but
  `cost_used` is never incremented; only `load_audit_config(max_cost=...)` sets
  `max_cost_usd`, no CLI flag. `replay_baseline_probe` costs a probe from the same
  budget as `run_probe`.
- `ProbeRecord.raw_events` carries the OTEL spans returned by the runner;
  `otel_spans` is left empty. Judge tokens merge into the probe's usage rollups.
- `TIMEOUT` is never inferred from elapsed time: `_evaluate_scenario_live` records
  on the `EvalResult` whether the poll deadline cut the execution off, and
  `run_probe` passes that to the classifier as `deadline_hit`.

Classifier tags (`classifier.py`), thresholds in that module: `INFRA`
(short-circuits everything else), `THRASH`, `TIMEOUT`, `SLOW`, `EMPTY`,
`PROMISED-BUT-ABSENT`, `OK`.

## Operating Rules

- **Probes must be answerable**, and read like real analyst queries. Verify data
  and tools via `inspect_datasets` / `inspect_agent_capabilities` first — a failure
  on an impossible question is a wasted probe, not a finding.
- **Findings cite explicit probe IDs.** `record_finding` rejects empty or unknown
  `evidence_probe_ids`; use `list_probe_history` to recover them. Do not attach
  unrelated or merely recent probes.
- **Attribute every claim.** `subject="target"` for Fangorn agent/tool behaviour,
  `"harness"` for auditor/probe/viewer/persistence/comparator issues, `"seed"` for
  untestable or ambiguous seed design, `"environment"` for credentials or service
  availability. Only target findings drive confirmed/regression counts and
  discovered focus areas; the rest are visible context.
- **Record refutations and inconclusives.** A confirmed "does not hallucinate" is
  as valuable as a confirmed weakness.
- **Candidates stay staged.** `propose_candidate_scenario` appends to
  `datasets/candidate_scenarios.yaml`, never a canonical dataset. "Confirmed target
  findings only" is a prompt instruction, not enforced, and the recorded evidence is
  simply the most recent probe.

## Re-Auditing and Publishing

`reaudit` is seed-only and rejects a lens baseline. It reruns the persisted seed
snapshot (falling back to `load_seed(baseline.seed_id)`), offers the optional
baseline tools, then asks an LLM comparator (`reauditor.compare_audits`, using
`config.judge_model`) to judge baseline vs current in aggregate. The harness never
string-matches findings and never auto-replays old probes. Budget defaults to the
baseline's. `ReauditComparison.verdict` is `IMPROVED | REGRESSED | UNCHANGED |
MIXED | UNKNOWN`; per-finding `FindingDelta.status` is `FIXED | STILL_BROKEN |
REGRESSED | NEW_ISSUE | NOT_RETESTED`.

`publish.py` writes the audit JSON to `packages/tests/eval/audits/`.

## Changing the Auditor

- Unit tests live in `auditor/tests/` (pytest, no cluster). Every module here has
  a matching `test_*.py` — extend it in the same change.
- Adding an auditor tool means: define it in `loop.py`, register it in
  `AUDITOR_TOOLS` or `REAUDIT_TOOLS`, and document the guardrail in its docstring
  (the docstring is the auditor's only spec).
- Changing `FindingClaim`, `ProbeRecord`, or `AuditRun` shape breaks persisted
  runs; the viewer reports unreadable old audits as an unsupported schema rather
  than migrating them.
- New verdicts, subjects, statuses, or classifier tags must be updated in
  `models.py`, the `loop.py` prompt/docstrings, `store.py` index counts,
  `mlflow_logger.log_audit`, and `publish.py` formatting together.
