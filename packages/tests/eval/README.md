# Evaluation Framework

Fangorn's evaluation framework lives in `packages/tests/eval/`. It measures agent quality across models, execution modes, and code changes.

```
packages/tests/eval/
├── harness/           # Unified eval harness (this is what you run)
├── datasets/          # YAML scenario definitions
└── audits/            # Red-team audit reports
```

## Quick start

```bash
# Run eval (direct Bedrock, no cluster needed)
uv run python -m packages.tests.eval.harness run \
  --dataset geospatial_basic --model sonnet-5.5 --judge llm

# Compare models
uv run python -m packages.tests.eval.harness run \
  --dataset geospatial_basic --model sonnet-5.5 opus-4.6 --judge llm

# View results
uv run python -m packages.tests.eval.harness serve --port 8888

# Compare across PRs (requires MLflow)
uv run python -m packages.tests.eval.harness mlflow compare --dataset geospatial_basic
```

## Documentation

- [Eval Harness](harness/README.md) — Architecture, CLI reference, configuration
- [Datasets](datasets/README.md) — How to write and manage eval scenarios
