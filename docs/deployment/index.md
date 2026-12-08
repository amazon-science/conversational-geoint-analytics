# Deploying Fangorn

Fangorn installs in one of two places:

- **An AWS account (EKS).** The rest of this page: `make bootstrap-env` creates
  the AWS resources and deploys the platform, including in a new region or a
  restricted one.
- **A Kubernetes cluster you already run, k3s included.** See
  [Installing on your own Kubernetes](own-cluster.md): plain `helm` and
  `kubectl` against a registry you load from the release bundles, with no AWS
  account of ours involved.

## Deploying to AWS

This part is for an operator standing up a Fangorn environment in an AWS
account — including a new region, or a restricted region where the managed
services Fangorn defaults to are not available.

The goal is **one config file, one command**. You describe your environment in a
single `config/deployments/<env>.yaml`; the deploy resolves it, validates it, and
brings up the platform. You should not need to edit CDK or Helm source, and you
should not need this repository's issue tracker or any external system to
succeed.

Paths on this page are relative to `packages/infrastructure/`.

## Deploying versus developing

`make bootstrap-env` deploys Fangorn, and the rest of this page walks through
it. The same command covers air-gapped accounts
([pre-bundled containers](air-gapped.md)) and restricted regions
([restricted region](restricted-region.md)). It creates the AWS resources with
CDK, puts the production images in your ECR, installs the cluster operators and
deploys the charts.

The machine you deploy from doesn't need root. It needs credentials for the
target account, the tools listed under [prerequisites](#1-prerequisites), and a
Docker daemon your user can reach. If you can't use `sudo`, rootless Docker with
the Buildx plugin works; see [Building the images from source](build-from-source.md).
Everything else talks to AWS APIs or the EKS API and writes only under the repo,
your home directory and temporary directories.

`make dev` is the developer loop in
[Local development](local-development.md): a single-node k3s cluster on a
workstation, with hot reload, for people changing Fangorn's source. It needs
root to install k3s, import images with `sudo k3s ctr` and copy the kubeconfig
out of `/etc/rancher`. It runs `:dev` images built from a checkout with that
checkout mounted into the pods, and still calls real S3 and Bedrock. Don't use
it for a shared or production environment.

A deployment runs only `-prod-` images: `fangorn-python-prod` and
`fangorn-ui-prod` always, plus `fangorn-predictor-prod` with MLOps and
`fangorn-flink-prod` and `fangorn-spark-prod` with streaming. The `-dev-` images
are for `make dev` and CI. `fangorn-ui-dev` is also a build input: the offline UI
rebuild takes its `node_modules`
([Rebuilding on the shipped image](build-from-source.md#rebuilding-on-the-shipped-image)).

## The shape of a deployment

```
config/deployments/<env>.yaml         the one file you edit
        │
        ▼  (generator resolves profile → tier defaults → your overrides)
   ┌────────────────────┬─────────────────────────┐
   ▼                    ▼                         ▼
CDK context        env-var contract        deploy scripts
(cdk deploy)       (Helm values)           (bootstrap-env.sh)
   │                    │                         │
   ▼                    ▼                         ▼
AWS resources      platform pods           one command, resumable
(VPC, EKS, DB…)    (services, gateway)     end to end
```

The deployment topology — network, data services, TLS, identity, egress, model
— is all driven by the deployment config. If a value can be discovered (account,
region, partition — from your AWS credentials), you can omit it. Platform
*sizing* (replica counts, resource requests) is the one thing still set in the
`clusters/<env>/values.yaml` overlay the template ships, not the deployment config
yet — its defaults suit a normal deployment, so you usually leave it untouched.

## Steps

### 1. Prerequisites

- An AWS account and credentials that can create VPC/EKS/RDS/etc. Verify with
  `aws sts get-caller-identity`.
- The tools the deploy needs: `aws`, `kubectl`, `helm`, `jq`, `yq`, `envsubst`,
  `npm`, `node`, `docker`. `make bootstrap-env-check` verifies these for you.
- An S3 bucket is created for you by CDK; you do not pre-create it.

### 2. Scaffold your environment

```bash
TARGET=my-region make new-env
```

This scaffolds three files: the deployment config `config/deployments/my-region.yaml`
(the one you edit next), the cluster overlay `clusters/my-region/`, and the gateway
values `helm/gateway/values-my-region.yaml`. The last is per-environment because the
gateway deploy has no fallback — it refuses rather than inherit another environment's
routes and edge ACL — so hand-writing only the deployment config leaves the deploy
failing at the gateway step. The template is a maintained starting point — its sizing
and service posture mirror the continuously-exercised `integ` environment, but nothing
account-, region-, or domain-specific is baked in.

### 3. Edit `config/deployments/my-region.yaml`

This is the only file you should need to touch. It is heavily commented; the
short version:

- **Account/region** — omit to discover from your credentials, or set them to
  pin.
- **Profile** — `managed-aws` (the default; AWS managed services) is the only
  fully-usable profile today. Individual options can still be overridden.
- **Data services, network, certificate, connectors** — each is a choice with a
  working default. See [Deploying to a restricted region](restricted-region.md)
  for the non-default combinations (provisioned database, node-based cache,
  bring-your-own VPC, imported certificate, no egress).

Any option whose implementation has not landed yet is annotated
`(not yet implemented)` in the file and is refused at resolve time with a
plain-language reason — it is never silently ignored.

### 4. Preflight — catch problems before creating anything

```bash
TARGET=my-region make bootstrap-env-check
```

This makes **no changes**. It runs a battery of read-only checks and, for
anything that would fail, prints the exact fix. It catches the errors that
otherwise surface deep into a deploy:

- required tools present (`aws`, `kubectl`, `helm`, `jq`, `yq`, `envsubst`, …)
- AWS credentials work **and** match the account you declared (the "wrong
  account" disaster, caught before any resource is made)
- your config resolves — an unsupported or inconsistent choice fails
  here with the reason and the fix, not mid-deploy
- **imported VPC, subnets, and certificate ARN actually exist** in your region,
  the VPC **holds the declared `network.cidr`**, and the subnets **span ≥2 AZs
  with free IPs** (the CDK import path trusts these blindly, so a typo'd id, a
  wrong range or a single-AZ set would otherwise only fail partway through the
  deploy)
- the **Bedrock model** you configured is reachable in the region (the most
  common agent runtime failure — an unenabled model or wrong region)
- the account is **CDK-bootstrapped** in the region (a brand-new account is not)

Fix everything it flags, then re-run until it prints `✓ preflight passed`. See
[What preflight and dry-run catch](verification-and-teardown.md#what-preflight-and-dry-run-catch)
for the full list and — importantly — what they **cannot** catch.

### 5. Dry-run — see exactly what would happen

```bash
TARGET=my-region make bootstrap-env-dry-run
```

Runs preflight, then prints every phase's exact command **without executing
any** — including a real, read-only `cdk diff` so you see the precise AWS
resource delta before a single resource is created. Nothing is mutated.

### 6. Deploy

```bash
TARGET=my-region make bootstrap-env
```

One command, six phases (scaffold → CDK → mirror images → push images → deploy →
register), each printed as it runs. It is idempotent and resumable: if a phase
fails, fix the cause and re-run — completed phases are skipped, and the failure
message prints the exact resume command.

**Prefer one step at a time?** Each phase is independently runnable, so a failure
is trivial to re-run in isolation:

```bash
# Run exactly one phase (preflight always runs first):
TARGET=my-region PHASE=cdk make bootstrap-env-phase

# Resume from a phase onward (everything before it is skipped):
TARGET=my-region PHASE=deploy FROM=1 make bootstrap-env-phase

# Preview a single phase without running it:
TARGET=my-region PHASE=cdk DRY_RUN=1 make bootstrap-env-phase
```

Valid phases: `scaffold cdk mirror push deploy register`.

### 7. Verify

The deploy waits for the platform to be healthy. Confirm and find your URL:

```bash
make status              # pods across all namespaces
kubectl get gateway -A   # the gateway's address
```

## Where to go next

- [Verification, teardown, and troubleshooting](verification-and-teardown.md) —
  confirm the deploy is healthy, tear it down, and recover from the failures
  people actually hit. Includes an FAQ.
- [Edge TLS and certificate rotation](edge-tls.md) — where TLS terminates, which
  port and addresses the edge serves on, and the rotation runbook.
- [Deploying with pre-bundled containers](air-gapped.md) — one air-gapped path:
  build the images and charts on a connected machine, carry them across, and
  deploy with no public internet. Step by step.
- [Building the images from source](build-from-source.md) — the other air-gapped
  path: we ship the source, and you build the python and ui images against your
  own mirrors and keep your changes across our releases.
- [Deploying to a restricted region](restricted-region.md) — the non-default
  service substitutions (imported VPC, provisioned database, no proxy/egress),
  worked through end to end.
- [Bring your own connector](bring-your-own-connector.md) — add your own data
  source when the public connectors are off.
- [Configuration reference](configuration-reference.md) — every deployment-config
  field.
- [Performance tuning](performance-tuning.md) — the connector row caps, what
  raising them costs, and what the benchmark evidence says they buy.
- [Local development](local-development.md) — `make dev`, the developer loop
  on a workstation.
