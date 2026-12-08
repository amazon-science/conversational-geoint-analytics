---
name: eval
description: Run an agent eval sweep with the unified harness, compare against saved baselines, analyze deltas, and update baselines
---

Run an eval sweep across models and/or execution modes with the **unified harness**
(`packages/tests/eval/harness/`), compare against saved baselines, and report the
deltas with causes.

Full CLI reference lives in `packages/tests/eval/harness/README.md`. This skill is
the procedure, not a second copy of that.

## Context

Current git HEAD:
!`git log --oneline -1`

Saved baselines:
!`ls packages/tests/eval/harness/baselines/*.json 2>/dev/null | xargs -n1 basename | sort || echo "none"`

Available datasets:
!`ls packages/tests/eval/datasets/*.yaml 2>/dev/null | xargs -n1 basename | sed 's/\.yaml//' | tr '\n' ' '`

AWS identity:
!`aws sts get-caller-identity --query 'Arn' --output text 2>/dev/null || echo "NO AWS CREDENTIALS"`

## The knobs

| Flag | Values |
|---|---|
| `--dataset` | any name from `packages/tests/eval/datasets/` |
| `--mode` | `chat`, `script` — one or several |
| `--model` | canonical names from `harness/config.py` `MODEL_REGISTRY` (`sonnet-5.5`, `opus-4.5`, `nova-pro`, …) |
| `--live` | **required** against a real cluster — without it `tool_count` is 0 and every score is meaningless |
| `--judge` | `llm` (the working judge). `composite` currently resolves to the LLM judge; `strands` scores nothing — don't use it |
| `--runs N` | repeat each scenario when you need variance, not a single sample |
| `--mlflow` | log the run for team-wide comparison across MRs |

## Procedure

### 1. Preflight — stop if any of these fail

1. AWS credentials above must be live. If not: `make refresh-creds SOURCE=<profile>`.
2. Cluster healthy — no CrashLoopBackOff in `fangorn-platform`.
3. Canary passes: `uv run pytest packages/tests/integration/canary/ -x -q`.
4. Credentials actually reach the gateway: `uv run python -m packages.tests.eval.harness run --dataset smoke1 --model sonnet-5.5 --live --require-attempt`. This step is judge-free — it exits non-zero with `ATTEMPT GATE FAILED` when no tool was called. That is expired creds; in a judged sweep the same zero-tool condition scores every scenario 1.0/5 and reads as agent failure. Refresh before you sweep.

Do not run a sweep against partial infrastructure; the scores will be noise.

Also confirm the target workspace is **owned by the authenticating user** — if it
isn't, agent creation returns 403.

### 2. Choose where it runs

- **k8s job (preferred — no credential expiry mid-sweep):**
  `./packages/tests/eval/harness/job/run-eval.sh <dataset> <model> <mode>`
- **locally:** needs live creds plus `make port-forward`.

State the plan (dataset, models, modes, runs, where) and get confirmation before
launching a long sweep.

### 3. Run

```bash
uv run python -m packages.tests.eval.harness run \
  --dataset benchmark --model sonnet-5.5 --mode chat \
  --live --judge llm --mlflow
```

Pass several models or modes to compare them side by side
(`--model sonnet-5.5 opus-4.5`, `--mode chat script`).

### 4. Compare and analyze

```bash
uv run python -m packages.tests.eval.harness compare <baseline_a> <baseline_b>
uv run python -m packages.tests.eval.harness history --model-filter <model>
uv run python -m packages.tests.eval.harness serve --port 8888   # leaderboard
```

Report per scenario: score deltas, tool-selection changes, and any scenario that
flipped pass/fail. **Name the cause of each regression** — a table of numbers with
no diagnosis is not an analysis.

### 5. Treat every failure as a hypothesis

A failed scenario is not automatically a product bug. Before changing product code,
check whether the *scenario* is wrong: stale `expected_tools`, a renamed tool, a
changed SDK verb, or an external service that 4xx'd. Historically about half of
adversarial failures were harness or ground-truth problems.

Ground truth lives in the dataset YAML (`expected_tools`,
`expected_output_keywords`, `expected_trajectory`, `ground_truth`). Evals only run
live, so **unit CI cannot catch a stale expectation** — it silently mis-scores. If a
change renamed a tool or altered a pipeline step, update the dataset in that same
change.

### 6. Update baselines

Save a baseline only for a run you would defend as the reference:

```bash
uv run python -m packages.tests.eval.harness run ... --save-baseline <name>
```

Baselines live in `packages/tests/eval/harness/baselines/`. `--save-baseline <name>`
appends the canonical model name, so pass `<dataset>-<mode>-<where>` and you get
`benchmark-chat-eks-sonnet-5.5`. The k8s runner (`run-eval.sh`) instead builds
`<dataset>-<model>-<mode>-<timestamp>`; match whichever produced the run.

## Guardrails

- **Never fabricate a number.** Read every score and baseline from the JSON on
  disk. An invented delta is worse than no report.
- **Retry a failed sweep once.** If it fails again, report the failure and stop —
  do not keep burning cluster time.
- A sweep running longer than 30 minutes is normal. Long ≠ hung.
