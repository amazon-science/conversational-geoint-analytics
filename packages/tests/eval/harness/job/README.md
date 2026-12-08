# Eval Harness Kubernetes Job

Runs the eval harness as a Kubernetes Job on EKS — no local creds,
no port-forward, no session expiry. Uses EKS Pod Identity for Bedrock access.

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│ EKS Cluster                                                  │
│                                                              │
│  eval-job (fangorn-platform namespace)                      │
│  ├── Uses: fangorn-platform ServiceAccount (Pod Identity)           │
│  ├── Calls: Bedrock (agent execution + judge)               │
│  ├── Calls: Entmoot API (in-cluster, no gateway needed)     │
│  ├── Calls: MLflow (in-cluster)                             │
│  └── Stores: results to S3 + MLflow                         │
│                                                              │
│  fangorn-entmoot-worker (processes executions)              │
│  fangorn-mlflow (receives eval metrics)                     │
└─────────────────────────────────────────────────────────────┘
```

## Usage

```bash
# From laptop (submits job, doesn't run locally)
make eval DATASET=benchmark MODEL=opus-4.5 MODE=chat

# Or directly
kubectl apply -f packages/tests/eval/harness/job/eval-job.yaml

# Watch progress
kubectl logs -f job/eval-benchmark -n fangorn-platform

# Get results
kubectl cp fangorn-platform/eval-benchmark-pod:/results/run.json ./results.json
```

## Benefits over local execution

- No credential expiry (Pod Identity → infinite Bedrock access)
- No port-forward (in-cluster networking)
- No local resource usage (runs on EKS nodes)
- Team-triggerable (anyone with kubectl access)
- CI/CD integratable (trigger from pipeline)

## Optional `run-eval.sh` inputs

All default to the ad-hoc behaviour above; a scheduled sweep sets them.

| Variable | Default | Purpose |
|----------|---------|---------|
| `EXPORT_S3_URI` | unset (no export) | Durable export target, e.g. `s3://fangorn-integ-eval-history` |
| `EVAL_GIT_SHA` / `EVAL_GIT_BRANCH` / `EVAL_PIPELINE_ID` | local git / unset | Provenance stamped on the export |
| `COGNITO_CLIENT_ID` + `COGNITO_SECRET_NAME` + `COGNITO_SECRET_KEY` | machine client / `fangorn-auth-secrets` / `COGNITO_MACHINE_CLIENT_SECRET` | Principal the pod runs as |
| `COGNITO_DOMAIN` | `https://fangorn-$TARGET-auth.auth.$AWS_REGION.amazoncognito.com` | Cognito token endpoint |
| `CONCURRENCY` | `1` | Scenario-runs in flight at once (`--concurrency`) |
| `ACTIVE_DEADLINE_SECONDS` | `21600` | Job hard stop |
| `JOB_NAME_FILE` | unset | File to append the submitted Job name to |

The S3 export needs the eval-history bucket, which CDK creates only for integ
and prod (`hasEvalHistoryBucket` in `lib/config/eval-history.ts`); the platform role can
only `PutObject` under `runs/` and `summaries/`.
