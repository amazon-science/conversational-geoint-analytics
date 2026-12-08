---
name: local-setup
description: Stand up a full Fangorn platform on a local k3s cluster from scratch, including the EC2-host / Bedrock credential setup
---

Guide a developer through standing up the full Fangorn platform locally on k3s.
This orchestrates the documented `make` targets — it does NOT reinvent them.
Source of truth for steps is the `Makefile` and
`docs/deployment/local-development.md`. If a command here disagrees with those,
trust those and flag the drift.

## Audience & environment recommendation

**Use a large Linux host, such as an EC2 instance.** The full stack builds large
Docker images (~18 min cold) and runs ~20 pods — a large EC2 instance has the
CPU, RAM, disk, and network for this; a laptop usually struggles.

⚠️ **The EC2 credential trap (read this before step 4):** on an EC2 host, AWS
credentials resolve from its *instance role* by default. That role is
frequently a **different account** than your AWS CLI profile and **often lacks
Bedrock access**. The platform needs Bedrock for
the agent (entmoot). If you skip this, deployment "succeeds" but every agent
query fails with `AccessDeniedException ... bedrock:InvokeModelWithResponseStream`.
Step 4 handles it.

## Prerequisites

Confirm these exist before starting (install per `docs/deployment/local-development.md` §1 if
missing): `docker`, `uv`, `node`/`npm`, `k3s` (with `~/.kube/config` readable),
`helm`, `kubectl`. Quick check:

```bash
for t in docker uv node npm k3s helm kubectl; do command -v $t >/dev/null && echo "ok: $t" || echo "MISSING: $t"; done
kubectl get nodes
docker info >/dev/null 2>&1 && echo "docker ok" || echo "docker NOT ready"
```

Also confirm Docker Hub pulls work (the Flink base image is on Docker Hub and
anonymous pulls are rate-limited). If a build later fails with `429 Too Many
Requests`, run `docker login` (a free account raises the limit).

## Step 1 — Environment file

```bash
make setup-env        # scaffolds .env from .env.template if you don't have one
```

Then edit `.env`:
- `S3_BUCKET` — your dev bucket, e.g. `fangorn-dev-local-$USER` (create with
  `aws s3 mb s3://fangorn-dev-local-$USER` if needed).
- `S3_REGION` / `AWS_DEFAULT_REGION` — usually `us-east-1`.
- Leave `AWS_ACCESS_KEY_ID` / `_SECRET_ACCESS_KEY` / `_SESSION_TOKEN` blank for
  now (step 4 decides how creds are resolved).

## Step 2 — Dependencies

```bash
uv sync --all-packages --all-groups
npm install
```

## Step 3 — Choose your credential source (DO THIS BEFORE DEPLOYING)

Decide how pods get AWS credentials, then run `make refresh-creds` — it prompts
for a source (an AWS CLI profile, `env`, or `imds`), validates it is live, saves
its keys to `.env` (for `imds` it clears them), and pushes it to the cluster.
The single resolver behind it is
`packages/infrastructure/scripts/resolve-aws-creds.sh`. Skip the prompt with
`make refresh-creds SOURCE=<name>`.

- **On an EC2 host (recommended path):** the instance role usually can't call
  Bedrock, and it's often a different account than your S3 bucket. Use your
  CLI profile explicitly — do NOT rely on `imds`. Log the profile in first:

  ```bash
  aws sso login --profile <your-profile>   # or however your profile refreshes
  # verify the profile can actually invoke the model the platform uses:
  aws bedrock-runtime converse --region us-east-1 --profile <your-profile> \
    --model-id us.anthropic.claude-sonnet-5-5 \
    --messages '[{"role":"user","content":[{"text":"ok"}]}]' \
    --inference-config '{"maxTokens":5}' \
    --query 'output.message.content[0].text' --output text
  ```

  If that prints a reply, run `make refresh-creds SOURCE=<your-profile>`. If it
  returns `AccessDeniedException`, that profile lacks Bedrock — get model access
  granted (or pick a different profile) before continuing.

- **On a laptop / non-EC2:** `make refresh-creds SOURCE=<your-profile>`, or paste
  static creds into `.env` and use `SOURCE=env`.

- **On EC2 where the instance role DOES have Bedrock + S3:**
  `make refresh-creds SOURCE=imds` (or just let `make dev`'s `aws-secret` step
  pick up the instance role automatically). The pods then fetch the role from
  IMDS themselves, which needs the instance's metadata hop limit at 2 or more.
  Check it first:
  `docs/deployment/local-development.md#aws-credentials-on-an-ec2-host`.

## Step 4 — Build images and deploy everything

```bash
IMPORT_TO_K3S=true make build dev
```

This builds the Docker images (python, ui, flink) and runs the full deploy:
operators (Envoy, cert-manager, KServe, Flink, Spark, CloudNativePG, the Keycloak
Operator, the Valkey Operator, the OpenTelemetry, Grafana and Fluent Operators) →
data services (`make dev-infra`: the `fangorn-data` release — the CNPG `Cluster`
`fangorn-pg` and the `ValkeyCluster` `fangorn-valkey`) → auth (the Keycloak CR and
the `fangorn` KeycloakRealmImport) → observability (the `otel`, `grafana` and
`fangorn-fluent-bit` FluentBit CRs; Tempo) → platform → gateway, then registers
MCP servers and datasets, configures the platform LLM routing policy, and seeds
templates. First run is ~18 min. Every service but Tempo is an operator CR; there
is no single-container mode.

To run the phases separately: `make infrastructure`, then
`IMPORT_TO_K3S=true make build`, then `make dev`.

## Step 5 — Verify

```bash
kubectl get pods -A | grep -vE 'Running|Completed'    # should print only headers
curl -s -o /dev/null -w "UI %{http_code}\n" http://localhost:3000/        # expect 200
curl -s -o /dev/null -w "KC %{http_code}\n" http://localhost:8080/         # expect 302
kubectl get keycloak,keycloakrealmimport -n fangorn-auth  # Keycloak Operator CRs
kubectl get pods -n fangorn-auth -l app=keycloak,app.kubernetes.io/instance=fangorn-auth-keycloak
kubectl get cluster,valkeycluster -n fangorn-platform      # fangorn-pg, fangorn-valkey: Ready
```

Then confirm the agent path actually works end-to-end (this is what catches the
Bedrock credential problem) — run an agent query. Use the `query` skill if
available, or the programmatic flow:

```bash
GATEWAY=http://localhost:3000; KC=http://localhost:8080
TOKEN=$(curl -sf -X POST "$KC/realms/fangorn/protocol/openid-connect/token" \
  -H 'Content-Type: application/x-www-form-urlencoded' \
  -d grant_type=password -d client_id=fangorn-api -d client_secret=fangorn-api-secret \
  -d username=admin -d password=admin | jq -r .access_token)
WS=$(curl -s "$GATEWAY/warden/api/v1/workspaces?limit=20" -H "Authorization: Bearer $TOKEN" | jq -r '.items[0].id')
EXEC=$(curl -s -X POST "$GATEWAY/entmoot/api/v1/executions" -H "Authorization: Bearer $TOKEN" \
  -H "X-Fangorn-Workspace: $WS" -H 'Content-Type: application/json' \
  -d '{"execution_type":"agent","params":{"type":"agent","agent_id":"chat","messages":[{"role":"user","content":"In one sentence, what can you help me analyze?"}]}}' | jq -r .execution_id)
sleep 5
curl -s "$GATEWAY/entmoot/api/v1/executions/$EXEC/events?format=json" \
  -H "Authorization: Bearer $TOKEN" -H "X-Fangorn-Workspace: $WS" \
  | jq -r '[.[] | select(.type=="content") | .content] | join("")'
```

A non-empty sentence = the platform (including Bedrock) is fully working. The UI
is at http://localhost:3000/ (demo users: `analyst`/`analyst`, `admin`/`admin`).

## Troubleshooting

- **Agent query returns an error event / `AccessDeniedException` on Bedrock** —
  the instance role (or chosen profile) lacks Bedrock. Re-run with a profile that
  has it: `make refresh-creds SOURCE=<your-profile>` (Step 3).
- **`ExpiredTokenException`** — creds expired. Refresh the source login
  (e.g. `aws sso login`), then `make refresh-creds` and
  pick that profile. It validates before pushing, so it won't re-push a stale token.
- **Build fails with `429 Too Many Requests`** — Docker Hub rate limit on the
  Flink base image. Run `docker login`.
- **Pods `CrashLoopBackOff` after a long-idle cluster** — usually expired creds
  or config drift; `make refresh-creds`, or `make redeploy` for a clean slate.
- **`make dev-infra` stops: "the old fangorn-dev release is still installed"** —
  the cluster predates the `fangorn-dev` → `fangorn-data` chart rename. Run
  `make clean-all && make dev` once; local PostgreSQL and Valkey data do not carry
  over.
- **General health triage** — use the `preflight` skill.
