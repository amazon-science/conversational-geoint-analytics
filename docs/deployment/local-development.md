# Local development (k3s on your laptop)

This is the fastest way to see Fangorn running end to end. It brings the whole
platform up in a local [k3s](https://k3s.io/) cluster with hot-reload, so you
edit code and watch it reload in seconds. It is a **different flow** from an AWS
deployment — no CDK, no ECR, no managed AWS services — so it has its own page.

This page is for developers changing Fangorn's source. To deploy an environment,
start at [Deploying versus developing](index.md#deploying-versus-developing).

## What you get

One command brings up operators, authentication (Keycloak), all platform
services, the gateway, and port-forwards — everything reachable at
`http://localhost:3000/`.

| URL | What |
|---|---|
| `http://localhost:3000/` | The Fangorn UI |
| `http://localhost:8080` | Keycloak (identity) |
| Demo logins | `analyst`/`analyst`, `admin`/`admin` |

Local dev uses **real AWS S3** for object storage and **real AWS Bedrock** for
the agent — those are not mocked — so you need AWS credentials with access to an
S3 bucket and Bedrock, even though the cluster itself is local.

## 1. Prerequisites

This flow assumes **Linux x86_64** with passwordless `sudo`. `make build` imports
images via `sudo k3s ctr`, and the port-forward helper uses `setsid`, so macOS
needs a Linux VM or an EC2 instance.

```bash
# Docker
sudo yum install -y docker && sudo systemctl enable --now docker   # Amazon Linux / RHEL
sudo usermod -aG docker $USER                                      # then re-login

# k3s, plus the kubeconfig fix — a fresh install writes it root-owned 0600
curl -sfL https://get.k3s.io | sh -
sudo chmod 644 /etc/rancher/k3s/k3s.yaml
mkdir -p ~/.kube && sudo cp /etc/rancher/k3s/k3s.yaml ~/.kube/config
sudo chown $(id -u):$(id -g) ~/.kube/config

# Helm
curl -fsSL https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash

# uv (Python) and Node (via nvm)
curl -LsSf https://astral.sh/uv/install.sh | sh
curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.4/install.sh | bash
nvm install --lts
```

Also needed, and easy to miss because the deploy scripts assume them: **`jq`**,
**`yq`** (mikefarah v4) and **`envsubst`** (GNU gettext). The AWS CLI must be configured with credentials that
can reach S3 *and* Bedrock — model access is granted per model per region, so
confirm the model in your `.env` is enabled or every agent turn will fail while
every pod looks healthy.

Verify Kubernetes is reachable before you start:

```bash
kubectl get nodes        # must succeed and show a Ready node
```

## 2. Create an S3 bucket

Object storage and MLflow artifacts live in a real S3 bucket. Create one in your
dev account (the `$USER` suffix keeps it unique):

```bash
aws s3 mb s3://fangorn-dev-local-$USER
```

Then allow the UI to upload to it from the browser. Document uploads PUT
straight from `localhost:3000` to the bucket, and without this rule the browser
blocks them — see [Document surface](../architecture/containers/ui.md#document-surface)
for why. The CDK-managed buckets carry an equivalent rule for their deployed
domain, never for `localhost`.

```bash
aws s3api put-bucket-cors --bucket fangorn-dev-local-$USER --cors-configuration '{
  "CORSRules": [{
    "AllowedOrigins": ["http://localhost:3000"],
    "AllowedMethods": ["GET", "PUT"],
    "AllowedHeaders": ["*"],
    "MaxAgeSeconds": 3000
  }]
}'
```

`put-bucket-cors` **replaces** the bucket's whole CORS configuration — on a bucket
that already has rules, merge this one into them
(`aws s3api get-bucket-cors --bucket <bucket>`) instead.

## 3. Configure `.env`

```bash
make setup-env          # copies .env.template to .env
# or, by hand:
cp .env.template .env
```

`setup-env` does not prompt. It copies the template, and **on EC2 it probes IMDS**
and fills `S3_BUCKET=fangorn-dev-local-<hostname>`, resolving credentials from the
instance role. That name will not match the `fangorn-dev-local-$USER` bucket
suggested above — create the bucket it actually chose, or set `S3_BUCKET` by hand.
Getting this wrong surfaces late, as an S3 error mid-agent-run.

At minimum, set:

- `S3_BUCKET` — the bucket you just created (the template ships a
  `CHANGE-ME` placeholder that `make dev` refuses to run against)
- `S3_REGION` — the bucket's region (also where Bedrock/Cognito calls go)

You rarely edit AWS credentials by hand. Instead:

```bash
make refresh-creds                 # prompts you to pick a source (a CLI
                                   # profile, the .env lines, or the EC2
                                   # instance role), validates it is live,
                                   # saves its keys to .env (or, for the
                                   # instance role, clears them), and pushes
                                   # it to pods
make refresh-creds SOURCE=<name>   # non-interactive (a profile name, or
                                   # `env` / `imds`)
```

`refresh-creds` validates the source is live *before* writing, so a stale token
can never reach the cluster.

### AWS credentials on an EC2 host

Which sources expire depends on where the keys come from:

| Source | What the pods get | Expires |
|---|---|---|
| `imds` (the EC2 instance role) | no keys, only the region; each pod's SDK fetches the role's current credentials from the instance metadata service | no |
| a CLI profile (SSO, `credential_process`, a role) | the session's keys, copied into the `aws-credentials` Secret | with the session; run `make refresh-creds` again |
| `env` (keys in `.env`) | those keys, copied the same way | if they are temporary |

`imds` works only when the instance role has Bedrock and S3 access and the
instance's metadata hop limit is 2 or more. An EC2 instance's role often lacks
Bedrock (`AccessDeniedException ... bedrock:InvokeModelWithResponseStream`) or
belongs to a different account from your bucket. Then use a CLI profile or
`.env`. Either works, but temporary keys expire with their session, and you
run `make refresh-creds` again each time they do.

With `SOURCE=imds` (or `make dev` on an EC2 host whose `.env` holds no keys),
`push-aws-credentials.sh` writes only the region into the `aws-credentials`
Secret. A pod with no keys in its environment falls through the SDK's default
credential chain to the instance role, and the SDK refreshes those credentials
before they expire. That holds for boto3 and for the AWS C++ SDK behind
DuckDB's `credential_chain`. The chart reads the keys through optional
references, so the pod spec is the same for every source, and switching only
takes the pod restart that `refresh-creds` does anyway.

The pods reach IMDS only when the instance allows two network hops (the node,
then the pod network). Before it writes the Secret, `push-aws-credentials.sh`
runs a short probe pod (the `fangorn-python:dev` image, `IMDS_PROBE_IMAGE` in
the Makefile) that asks IMDS for a token. If the pod gets no answer, the push
stops with the fix below and leaves the Secret and `.env` as they were. If the
probe pod fails or doesn't finish within a minute, for example before
`make build`, you get a warning instead. To check the hop limit yourself:

```bash
TOKEN=$(curl -s -X PUT http://169.254.169.254/latest/api/token \
  -H "X-aws-ec2-metadata-token-ttl-seconds: 60")
ID=$(curl -s -H "X-aws-ec2-metadata-token: $TOKEN" \
  http://169.254.169.254/latest/meta-data/instance-id)
aws ec2 describe-instances --instance-ids "$ID" \
  --query 'Reservations[0].Instances[0].MetadataOptions.HttpPutResponseHopLimit'
```

If it prints `1`, raise it (this changes only the instance's metadata
options):

```bash
aws ec2 modify-instance-metadata-options --instance-id "$ID" \
  --http-put-response-hop-limit 2
```

Training Jobs and predictors that roots-mlops-training creates read the same Secret
and find the role the same way. KServe's storage-initializer, which downloads
a predictor's model, reads the environment of the `default`
ClusterStorageContainer instead, so `make aws-secret` and `make refresh-creds`
write the same keys, or the region alone, there too.

`make dev` passes over keys in `.env` that STS rejects as expired or invalid,
and a copy of this instance's own role, such as one an older
`refresh-creds SOURCE=imds` wrote. On an EC2 host it warns, uses the instance
role instead, and clears those keys from `.env` once the push has succeeded.
Keys STS can't check, because it is unreachable, throttling or sees a clock
skew, are pushed as they are, with a warning.

## 4. Build the images (first time only)

Local dev runs the platform's own images from a local build
(`imagePullPolicy: Never`), so build them once before the first deploy.
Third-party images (PostgreSQL, Valkey, Keycloak, LiteLLM, Ollama and others) are pulled
from their registries on first start. `make build-third-party` builds the ones
Fangorn patches for CVEs (`packages/infrastructure/docker/third-party/`) and
imports them, and the cluster then runs those instead.

```bash
make build              # ~18 min the first time, then Docker-layer cached
```

Images are auto-imported into k3s containerd when your kubectl context's API
server is on loopback (`127.0.0.1`, `localhost`, `0.0.0.0`, `[::1]`), whatever the
context is named. If detection is wrong, force it with
`IMPORT_TO_K3S=true make build`. A k3s node on the Docker runtime (`k3s --docker`)
runs images straight from Docker's store, so the import is skipped there; on a
containerd node a failed import fails the build.

Re-run `make build` only when dependencies or a Dockerfile change — not for
ordinary code edits, which hot-reload.

### From a bundle instead

On a machine that can't build the images, import a bundle from `make bundle`
into k3s's image store instead. It runs `sudo k3s ctr`:

```bash
bash packages/infrastructure/scripts/install.sh local --k3s --bundle-dir /media/transfer
make dev
```

## 5. Bring it up

```bash
make dev
```

`make dev` is idempotent — safe to re-run. In order it: checks `.env` and the
cluster, pushes the AWS secret, generates types, installs operators, then
deploys the local data services (`make dev-infra`), auth, observability, platform, and the gateway; finally it
sets up port-forwards, registers the MCP servers (and any datasets in `DATASETS_FILE`), and configures the platform LLM routing policy (`configure-llm-policy.sh`). In local mode that script defaults `SKIP_VERIFY=true`, so it does not probe Bedrock — `make dev` works on an EC2 host without Bedrock access. Set `SKIP_VERIFY=false` to verify the primary against a Bedrock-capable local cluster.

The platform PostgreSQL is a [CloudNativePG](https://cloudnative-pg.io/)
`Cluster` named `fangorn-pg` in `fangorn-platform`, declared by the local-only
`fangorn-data` chart: `make infrastructure` installs the operator, and `make
dev-infra` (`scripts/helm-deploy-data.sh`) waits for the Cluster to be Ready
before the platform release, whose db-init hook creates the per-service roles
and schemas. Everything connects through the `fangorn-data-postgresql` Service,
and `make port-forward` exposes it on `localhost:5432`. Check it with
`kubectl get cluster -n fangorn-platform`.

Valkey is a [valkey-operator](https://github.com/valkey-io/valkey-operator)
`ValkeyCluster` named `fangorn-valkey` in `fangorn-platform`, with one shard and
an append-only file on a 1Gi volume. `make infrastructure` installs the operator
(and applies its CRDs), and `make dev-infra` waits for the ValkeyCluster to be
Ready. Clients use `redis://fangorn-data-valkey:6379`. It runs in cluster mode,
like ElastiCache Serverless on AWS, so a multi-key command or MULTI/EXEC whose
keys hash to different slots fails with `CROSSSLOT` locally too. Check it with
`kubectl get valkeycluster -n fangorn-platform`.

Keycloak runs from the [Keycloak Operator](https://www.keycloak.org/operator/installation),
which `make infrastructure` installs into `fangorn-auth` from the official
`keycloak/keycloak-k8s-resources` manifests at `KEYCLOAK_OPERATOR_VERSION`. The
auth chart renders a `Keycloak` CR, `fangorn-auth-keycloak`, and the `fangorn`
realm as a `KeycloakRealmImport`; the `fangorn-auth-keycloak` Service selects the
operator's Keycloak pod, so `localhost:8080` and every in-cluster URL are as
before. The operator runs Keycloak in production `start` mode, so its first boot
takes longer than `start-dev` did. Keycloak's database is a second
CloudNativePG `Cluster`, `fangorn-auth-pg` in `fangorn-auth`, behind the
`fangorn-auth-postgresql` Service. `make dev-auth` waits for the Cluster to be
Ready, the Keycloak CR to be Ready and the realm import to be Done. Check them
with `kubectl get cluster,keycloak,keycloakrealmimport -n fangorn-auth`.

A realm import creates the realm and never updates it: after the first deploy
the import Job logs `Realm 'fangorn' already exists. Import skipped`. A change
to `helm/auth/templates/realm-import.yaml` therefore reaches your cluster only
through a fresh Keycloak database — `make clean-all && make dev`.

When it finishes it prints the URLs above. Open `http://localhost:3000/` and log
in as `analyst`/`analyst`.

### The self-hosted model path

A self-hosted model on the openai_compatible path (LiteLLM in front of Ollama
serving `llama3.2:3b`, CPU-only) is off by default locally: Ollama takes 4-6Gi
and pulls about 2 GB of weights on every pod start. Review slots run it for the
`components llm` CI leg. To run it locally, set `ollama.enabled` and
`litellm.enabled` to `true` in `packages/infrastructure/clusters/local/values.yaml`
and `make dev`. The platform primary stays on Bedrock unless you run
`make configure-llm-policy` with `FANGORN_LLM_PROVIDER=openai_compatible` and
`FANGORN_LLM_PRIMARY_MODEL_ID=llama3.2-3b`.

The proxy's master key comes from `litellm-dev-secret` (`make litellm-secret`),
read by both the proxy and the entmoot adapter; a mismatched key 401s every
gateway call.

### Did it work?

```bash
make status              # pod status across all namespaces — all Running
curl http://localhost:3000/xylem/health     # data transport
curl http://localhost:3000/entmoot/health   # agent orchestration
```

If pods are stuck, [Troubleshooting](verification-and-teardown.md#troubleshooting)
covers the common causes (expired credentials, image pulls, stuck Helm
releases).

## The iteration loop

Source is mounted into the pods, so most changes hot-reload with no rebuild:

- **Python services** reload on save (uvicorn `--reload`). Editing shared
  Heartwood code reloads every service that depends on it.
- **UI** hot-reloads in the browser (Next.js HMR).
- **Rebuild only for dependency or Dockerfile changes** (`pyproject.toml`, a new
  service entry point). Then `make build` and `make dev` again.

Fast feedback while you work:

```bash
make logs                # tail all platform logs
make logs-xylem          # tail one service (xylem, entmoot, warden, …)
make restart-xylem       # restart one deployment
make watch               # continuous pod status
uv run pytest src/xylem/tests/               # unit tests (no cluster needed)
```

DuckDB extensions are never downloaded at runtime: the images bake them in and
every connection loads them from `DUCKDB_EXTENSION_DIR`. Unit tests run inside
the dev image in CI; to run them on your host, populate a cache for the
image's duckdb version and export the variable (re-run after a duckdb bump):

```bash
sh packages/infrastructure/scripts/fetch-build-inputs.sh \
  --platform osx/arm64 --out ~/.cache/fangorn/duckdb    # your host: osx|linux / arm64|amd64
export DUCKDB_EXTENSION_DIR=~/.cache/fangorn/duckdb
```

## Tear it down

```bash
make clean               # remove the Helm releases; keeps data volumes (PVCs)
make clean-all           # full teardown: releases + operators + PVCs + namespaces
```

Every local target refuses a cluster that is not a local k3s (see
[Refused: not a local k3s](#refused-not-a-local-k3s)), so a teardown cannot hit
an EKS context by accident.

`make clean` is the everyday reset (a `make redeploy` is just `clean` + `dev`).
It keeps both PostgreSQL `Cluster`s — the platform's and Keycloak's — and the
`ValkeyCluster` (all annotated `helm.sh/resource-policy: keep`), and so their
data, including Keycloak's users; the next `make dev` adopts them. `make
clean-all` also deletes the CloudNativePG Clusters, the operator and its CRDs,
the ValkeyCluster, its volume, the Valkey Operator and its CRDs, the Keycloak Operator (its
CRs, the operator objects and its four CRDs), the data volumes and the other
operators — use it when you want a truly fresh cluster. Its teardown after `make
clean` is `packages/infrastructure/scripts/teardown-local.sh`, which you can also run on
its own. Neither touches your S3 bucket; delete that with
`aws s3 rb` if you no longer need it.

Every local service runs on an operator — CloudNativePG, the Valkey Operator,
the Keycloak Operator, and the OpenTelemetry, Grafana and Fluent Operators —
except Tempo, which the observability chart still runs itself. There is no
single-container mode and no `fangorn-dev` chart any more: the local PostgreSQL
and Valkey CRs moved to the `fangorn-data` release. A cluster brought up before
that rename needs one `make clean-all && make dev` — the CRs and Secrets are
owned by the old release, so `make dev-infra` stops with a message saying so —
and its local PostgreSQL and Valkey data do not carry over.

## Troubleshooting

### Refused: not a local k3s

`make dev`, `make clean`, `make clean-all` and the other local targets, plus any
deploy script run with `MODE=local`, first run
`packages/infrastructure/scripts/require-local-k3s.sh`. It stops with
`refusing to run a local-only operation` unless the current cluster is a local
k3s, judged from the cluster rather than the context name:

- the API server answers and its version carries `+k3s` (EKS reports `-eks-`);
- every node's `providerID` starts with `k3s://` (EKS nodes report `aws://`);
- the API server is on loopback (`127.0.0.1`, `localhost` or `::1`).

The message lists the context, server URL, version and providerIDs it saw.
Point `KUBECONFIG` (or the current context) at your local k3s and retry. For a
k3s running on another host, set `FANGORN_ALLOW_REMOTE_K3S=true`; the version
and providerID checks still apply. Pods that are stuck after a successful
`make dev` are covered in
[Troubleshooting](verification-and-teardown.md#troubleshooting).
