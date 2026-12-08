# Eval Datasets

YAML scenario definitions for the eval harness. Each file defines a collection of test scenarios that agents are evaluated against.

## Available Datasets

| Dataset | Scenarios | Purpose |
|---------|-----------|---------|
| `golden` | 30 | Chat-analyst regression set — broad coverage, 2-3 per capability |
| `geospatial_basic` | 14 | Analyst workflows: lookup, multi-step, SQL analytics, spatial ops, cross-source |
| `maritime_patterns` | 11 | AIS anomaly detection at multiple prompt levels |
| `automl` | 5 | Golden capability builds — the `automl` skill, graded by `AutomlScorer` |
| `capability_building` | 7 | Broader ML-pipeline bench: discover → train → deploy → register → test |
| `capability_smoke` | 1 | One build, to prove the harness can submit and score one |
| `smoke1` | 1 | Cheapest scenario. Run this before any `--live` sweep: expired cluster credentials score every scenario 1.0/5 with 0 tool calls, which is indistinguishable from total agent failure |
| `scripts_adversarial` | 11 | Trap-style scenarios for script authoring |
| `alerts_adversarial` | 8 | Trap-style scenarios for declared-state alerts |
| `document_qa_adversarial` | 7 | Trap-style scenarios for cited document Q&A: unanswerable questions, made-up block ids, rejected citations |

A scenario that declares `ground_truth.expected_steps` is a capability build: the
runner grades it with the deterministic `AutomlScorer` (pipeline completion +
holdout metric) rather than the LLM answer judge, and gives it a much longer poll
deadline. A scenario that declares `ground_truth.citation_checks` is graded by
`CitationScorer`, and one that declares `metadata.map_snapshot` by the
deterministic `MapSnapshotScorer` on the harness's capture record (see
`harness/README.md`). Everything else is judged on its answer.

## Writing a Dataset

Create a YAML file in this directory:

```yaml
name: my_dataset
description: What this dataset evaluates
version: "1.0"
scenarios:
  - id: unique_scenario_id
    name: Human-readable name
    query: "The prompt sent to the agent"
    category: geospatial        # For filtering
    difficulty: easy|medium|hard
    tier: 1                     # 1=basic, 4=hardest
    tags: [geocoding, lookup]   # For filtering
    prompt_level: L1            # L1=minimal, L2=guided, L3=full
    topology: single-ml         # Agent-shape label for grouping (optional)
    expected_tools: [Geocode, GetFeatures]  # Tools agent should call
    expected_output_keywords: ["Pentagon", "38.87"]  # Keywords in answer
    expected_trajectory: [Geocode, Buffer, RunSQLQuery]  # Ordered tool sequence
    ground_truth:               # For detection/F1 scoring
      pattern_type: transmission_gap
      detection_criteria: "gap > 6 hours"
    metadata: {}                # Arbitrary extra data
```

## Required Fields

Only `id`, `name`, and `query` are required. Everything else has sensible defaults.

## Dataset Design Principles

1. **One dataset per evaluation axis** — don't mix geospatial lookups with ML pipeline tasks
2. **Tiers for difficulty progression** — tier 1 should pass easily, tier 4 is aspirational
3. **Prompt levels for ablation** — L1 (just the task name) vs L2 (method hints) shows how much guidance the model needs
4. **Ground truth for deterministic scoring** — when you can compute F1 objectively, include `ground_truth`
5. **Tags for selective runs** — `--dataset <name>` selects a dataset; there is no `--category` flag

## Validating

```bash
uv run python -m packages.tests.eval.harness datasets validate
uv run python -m packages.tests.eval.harness datasets show maritime_patterns
```

## Adding Scenarios to CI

To gate PRs on eval quality, add the dataset to the CI pipeline:

```yaml
eval:
  script:
    - uv run python -m packages.tests.eval.harness run
        --dataset geospatial_basic --model sonnet-5.5
        --judge llm --mlflow --save-baseline ci-${CI_PIPELINE_ID}
```
