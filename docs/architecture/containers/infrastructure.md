# Infrastructure

Infrastructure lives in `packages/infrastructure/`. It covers everything from provisioning AWS accounts to deploying Helm releases to building container images.

## Directory structure

```
packages/infrastructure/
├── aws/                    # CDK stacks (TypeScript)
│   ├── lib/               # Stack definitions
│   ├── bin/               # CDK app entry point
│   └── test/              # jest + cdk-nag compliance
├── clusters/              # Per-environment Helm values
│   ├── local/             # k3s local dev
│   ├── integ/             # Integration test environment
│   ├── review/            # Shared config for the review slots
│   └── template/          # Starting point for a new environment
├── helm/                  # Helm charts
│   ├── fangorn/           # Platform services (all pods)
│   ├── fangorn-data/      # Local-only data services (PostgreSQL via CloudNativePG, Valkey via valkey-operator)
│   ├── auth/              # Keycloak CR + realm import (Keycloak Operator), PostgreSQL via CloudNativePG
│   ├── gateway/           # Envoy Gateway routes
│   ├── observability/     # OTEL Collector, Tempo, Grafana, Fluent Bit (operator CRs; Tempo its own Deployment)
│   └── tests/             # Helm chart tests
├── docker/                # Dockerfiles
│   ├── python/            # Base Python image (all platform services)
│   ├── ui/                # Next.js UI image
│   ├── flink/             # Flink runtime
│   ├── spark/             # PySpark runtime
│   ├── predictor/         # KServe predictor base
│   └── dev/               # Dev utilities
├── scripts/               # Deploy and operations scripts
└── config/                # Shared configuration templates
```

## Deployment model

Deployments are imperative `helm install`/`helm upgrade` commands driven by shell scripts. There is no GitOps controller — CI/CD pipelines and `make` targets call the same scripts that developers run locally.

```mermaid
flowchart LR
    CDK[CDK Stacks] -->|creates| AWS[AWS Resources]
    AWS -->|outputs| SSM[SSM Parameters]
    SSM -->|read by| Clusters[clusters/env/]
    CI[CI/CD Pipeline] -->|pushes images| ECR[ECR]
    Clusters -->|values for| Helm[helm install/upgrade]
    ECR -->|image pull| K8s[Kubernetes Pods]
    Helm -->|deploys| K8s

    style Helm fill:#BBF7D0,color:#000
```

| Layer | Tool | What it does |
|-------|------|--------------|
| AWS resources | CDK | EKS, Aurora PostgreSQL, S3, Cognito, IAM roles (Pod Identity), ACM certs |
| Cluster config | `clusters/{env}/` values files | Per-environment Helm values (operator versions, toggles, resource limits) |
| Service deployment | Imperative Helm | `helm install`/`upgrade` via deploy scripts — no GitOps controller |
| Container images | Docker + ECR | Multi-stage builds pushed to per-environment ECR repos |
| Operations | Shell scripts | Bootstrap, deploy, mirror, register, teardown |

## CDK (`aws/`)

TypeScript CDK stacks that provision all AWS infrastructure:

| Stack | Resources |
|-------|-----------|
| `NetworkStack` | VPC, subnets, and 13 VPC endpoints (security groups belong to the stacks that need them) |
| `EksStack` | EKS cluster (Auto Mode) + Pod Identity roles and associations (platform, predictor, ESO, DNS, observability, and db-init under IAM database auth), plus the `workspace-reader` role the platform role assumes for workspace-scoped S3 reads |
| `DatabaseStack` | RDS PostgreSQL (and RDS Proxy where configured) |
| `StorageStack` | S3 buckets |
| `CacheStack` | Valkey / ElastiCache |
| `AuthStack` | Cognito user pool and clients |
| `KeycloakStack` | SSM parameters + a Secrets Manager secret pointing at an externally-run Keycloak (mutually exclusive with `AuthStack`) |
| `IngressStack` | The published edge contract (`/fangorn/<env>/gateway/edge`), Elastic IPs for an `internet-facing` scheme, and — for `edge.tls: nlb` only — the ACM certificate (Route53 is read for DNS validation only — ExternalDNS creates the records from in-cluster Gateway resources) |
| `EcrStack` | ECR repositories for images and Helm charts |
| `ObservabilityStack` | Log groups and observability wiring |

Karpenter NodePools are **not** CDK — the cluster runs EKS Auto Mode and the
NodePools ship in the platform Helm chart. There is no CDK-created NLB either; the
load balancer is created by Envoy's `LoadBalancer` Service.

Tests use jest + cdk-nag for AWS Solutions and NIST 800-53 Rev 5 compliance.

## Helm charts

### `fangorn` (platform chart)

Deploys every platform service from one chart, each behind a
`fangorn.componentEnabled` toggle. `templates/` groups into:

| Group | Templates |
|---|---|
| **Services** | `warden.yaml`, `xylem.yaml`, `entmoot.yaml`, `ui.yaml`, `mlflow.yaml`, `valkey.yaml`, and `mcp-servers.yaml` — which renders every roots server from one loop |
| **Workers and jobs** | `entmoot-worker.yaml` (separate deployment so execution lifetime never couples to request lifetime), `script-scheduler.yaml` (CronJob enqueuing due scripts), `db-init-job.yaml` (schema migration on deploy), `mlops-reaper.yaml`, `spark-compaction.yaml` (Iceberg maintenance, off by default) |
| **Scaling and capacity** | `hpa.yaml`, `pdb.yaml`, `karpenter-nodepools.yaml` |
| **Identity and policy** | `serviceaccount.yaml`, `entmoot-serviceaccounts.yaml`, `warden-rbac.yaml`, `mlops-rbac.yaml`, `mlops-networkpolicy.yaml` |
| **Config and secrets** | `configmaps.yaml`, `secrets.yaml`, `warden-signing-secret.yaml` |

### `gateway`

Envoy Gateway HTTPRoute resources — path-based routing to all services, plus ext-authz via Warden for the MLflow and Grafana routes. Roots servers get no route unless `roots.exposeDirectRoutes` is set (off by default); Xylem reaches them in-cluster.

### `auth`

Keycloak as a Keycloak Operator `Keycloak` CR (`fangorn-auth-keycloak`) with
the `fangorn` realm as a `KeycloakRealmImport` (client secrets substituted from a
Secret; an import never updates an existing realm), behind the
`fangorn-auth-keycloak` alias Service, and its database: a CloudNativePG
`Cluster` (`fangorn-auth-pg`) behind the `fangorn-auth-postgresql` Service.
Deployed on AWS too — by the `auth` phase of `deploy-aws.sh` — for an
environment whose `identity.provider` is `keycloak` and which does not point at
a Keycloak it runs itself (`auth_in_cluster_keycloak` in `_deploy-common.sh`);
`install-operators.sh` then installs the CloudNativePG and Keycloak operators
there as well. A `cognito` environment skips all of it. On AWS the deploy
refuses the chart's dev credentials: the Keycloak admin, the database password
and both realm client secrets must come from the environment
(`FANGORN_AUTH_*`, documented in `helm-deploy-auth.sh`). It also refuses to
upgrade a release from before the CloudNativePG move, whose database PVC the
upgrade would delete, unless `FANGORN_AUTH_ACCEPT_DATA_LOSS=true`.

### `observability`

OTEL Collector (the OpenTelemetryCollector CR `otel`, which the OpenTelemetry Operator runs as `otel-collector`; receives traces from all services), Tempo (trace storage), Grafana (dashboards; the Grafana CR `grafana` and its GrafanaDatasource CRs, which the Grafana Operator runs as `grafana-service`), Fluent Bit (container logs; the FluentBit CR `fangorn-fluent-bit` and its Cluster* pipeline CRs, which the Fluent Operator runs as a DaemonSet shipping to CloudWatch Logs on AWS and to the OTEL Collector locally).

### `fangorn-data`

Local-only: PostgreSQL and Valkey for k3s development (formerly
`fangorn-dev`), deployed by `helm-deploy-data.sh` (`make
dev-infra`), which refuses `MODE=aws` — AWS uses Aurora and ElastiCache. Its
release holds only custom resources the operators run, plus Secrets, alias
Services and a NetworkPolicy; no workload of its own. PostgreSQL is a
CloudNativePG `Cluster` (`fangorn-pg`, operator installed by
`install-operators.sh` in local mode) behind the `fangorn-data-postgresql`
Service, which every DSN uses. CNPG bootstraps the database and runs the
chart's `init.sql`; the platform chart's db-init hook still owns the
per-service roles and schemas, the same path as Aurora. Valkey is a
valkey-operator `ValkeyCluster` (`fangorn-valkey`, one shard, operator installed
by `install-operators.sh` in local mode only) behind the `fangorn-data-valkey`
Service. Like ElastiCache Serverless it runs in cluster mode, so clients issue
no multi-key command or transaction across hash slots.

## Scripts

Key operational scripts in `scripts/`:

| Script | Purpose |
|--------|---------|
| `bootstrap-env.sh` | End-to-end new environment provisioning |
| `deploy-aws.sh` | Redeploy to existing environment |
| `install-operators.sh` | Install/upgrade the k8s operators listed in `operator-charts.manifest` — Envoy Gateway, cert-manager, KServe, ExternalSecrets, ExternalDNS, metrics-server, Spark, Flink, CloudNativePG and the Keycloak Operator (local; AWS only with the in-cluster Keycloak), the Valkey Operator (local only) |
| `helm-deploy-fangorn.sh` | Deploy the platform chart |
| `helm-deploy-gateway.sh` | Deploy gateway routes |
| `helm-deploy-observability.sh` | Deploy observability stack |
| `helm-deploy-auth.sh` | Deploy the auth chart (in-cluster Keycloak); no-op for a `cognito` environment |
| `helm-deploy-data.sh` | Deploy the local-only `fangorn-data` chart (PostgreSQL, Valkey) and wait for both CRs; `MODE=local` only |
| `keycloak-operator.sh` | Install the Keycloak Operator from the upstream `keycloak-k8s-resources` manifests (`operator-files.manifest`); called by `install-operators.sh`. Its teardown is `keycloak_operator_teardown` (`_keycloak-operator-lib.sh`), by label and CRD name, shared by `teardown-local.sh` and `helm-destroy.sh` |
| `teardown-local.sh` | `make clean-all`'s teardown after `make clean`: the kept data CRs, every local operator and its CRDs, the PVCs and the namespaces |
| `mirror-charts.sh` | Mirror upstream Helm charts to ECR |
| `mirror-base-images.sh` | Mirror upstream container images to ECR |
| `register-servers.sh` | Register MCP servers with Xylem (laptop or in-cluster; `make register-servers-job` runs it as an in-cluster Job — the reliable path for an externally managed Keycloak) |
| `register-datasets.sh` | Register datasets from `DATASETS_FILE` into existing workspaces (no-op without a file) |
| `configure-llm-policy.sh` | Store the platform LLM routing policy, trigger model discovery, then verify the primary is invocable + tool-capable and selectable (fails the deploy otherwise; `SKIP_VERIFY` skips it, on by default in local mode). Declares the caller's personal workspace (provisioned via `POST /api/v1/workspaces/personal`) for the admin call |
| `discover-endpoint.sh` | Find the gateway URL after deploy: domain, NLB, or `http://localhost:3000` in tunnel mode |
| `gateway-tunnel.sh` | Sourced by CI review-slot clients: port-forward to the gateway through the Kubernetes API |
| `port-forward.sh` | Set up kubectl port-forwards for local access |
| `resolve-aws-creds.sh` | Resolve AWS credentials (a CLI profile, `.env` or the EC2 instance role) into exports |
| `push-aws-credentials.sh` | Write the resolved credentials into the local `aws-credentials` secret (`make aws-secret`, `make refresh-creds`) |
| `resolve-machine-client-secret.sh` | Sourced: resolves the Cognito machine-client secret into `COGNITO_CLIENT_SECRET` for the deploy jobs that call a Fangorn admin API |

### Bootstrap commands

| Command | When |
|---------|------|
| `TARGET=foo make bootstrap-env` | Brand-new AWS account — full end-to-end |
| `TARGET=foo make deploy-aws` | Redeploy changes to existing environment |
| `TARGET=foo make new-env` | Scaffold `config/deployments/<TARGET>.yaml`, `clusters/<TARGET>/`, and `helm/gateway/values-<TARGET>.yaml` |

Skip phases with env vars: `SKIP_CDK`, `SKIP_MIRROR`, `SKIP_PUSH`, `SKIP_DEPLOY`, `SKIP_REGISTER`.

## Cluster configurations (`clusters/`)

One directory per environment. Two kinds of file live here, and the distinction
matters when you go looking for something to change:

| File | What it is |
|------|------------|
| `values.yaml` | The only Helm values file — resource limits, replicas (`global.replicaCount`), per-service toggles for this environment |
| `infrastructure.yaml` | A raw manifest applied with `kubectl apply` (via `apply-cluster-config.sh`): StorageClass, Namespaces, ServiceAccounts |
| `platform.yaml` | Also a raw manifest: the `ClusterSecretStore` and its auth `ExternalSecret`s |
| `platform-password-secrets.yaml` | Raw manifest for the master database credential — applied only under password auth (`database.iamAuth` off) |
| `platform-proxy-secrets.yaml` | Raw manifest for the per-service proxy credentials — applied only with the proxy on AND password auth |
| `platform-test-seed-secrets.yaml` | Raw manifest for the UI's test-seed shared secret — shipped (and applied) only by overlays that enable test seeding (review, integ) |
| `network-policy.yaml` | Raw manifest that turns EKS NetworkPolicy enforcement on, applied by `helm-deploy-fangorn.sh` after a successful upgrade. See [NetworkPolicy enforcement](../../deployment/network-policy-enforcement.md) |

Two things people expect to find here and won't: **operator versions** live in
`operator-versions.env`, and **which components are enabled at all** lives in
`config/components.yaml`.

Deploy scripts read these files and pass them as `--values` to `helm install`/`upgrade`. Values that come from CDK (endpoints, ids, ARNs) are not duplicated here — they are read from SSM at deploy time, so there is nothing to drift.

## Docker images

| Image | Base | Services |
|-------|------|----------|
| `fangorn-python` | `python:3.13-slim` | All Python services (entmoot, xylem, warden, roots) |
| `fangorn-ui` | `node:24-alpine` | Next.js UI |
| `fangorn-flink` | `flink:2.1.x-java17` | Flink runtime with the Iceberg, Kafka and PostgreSQL connectors; no jobs yet |
| `fangorn-spark` | `apache/spark:4.1.x-scala2.13-java17-ubuntu` | PySpark maintenance jobs |
| `fangorn-predictor` | `python:3.13-slim` | KServe custom predictor |

Most images are multi-stage (`predictor` and `dev` are single-stage): build dependencies → runtime-only layers. Pushed to per-environment ECR repos.

`fangorn-predictor` must track `fangorn-python` on both the Python minor version
and the scientific-stack pins: training pickles a model in one image and the
predictor unpickles it in the other, with nothing at request time to catch a
skew. `packages/roots/mlops/tests/predictor/test_image_pins.py` enforces this against
`uv.lock`.
