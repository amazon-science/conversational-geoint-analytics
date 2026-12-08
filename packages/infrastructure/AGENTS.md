---
name: infrastructure-guide
description: Infrastructure standards — CDK for AWS, Helm for Kubernetes, imperative deploys.
---
# Infrastructure Standards

CDK provisions AWS resources; scripts install operators from ECR and `helm upgrade` the
platform. There is no GitOps controller — humans and CI run the same scripts in
`scripts/`. No Kustomize, no per-service IAM roles, no mutable chart or image tags in
production. `scripts/README.md` plus each orchestrator's header comment are the
authority on the scripts themselves: every phase, flag, and env var, including the
`bootstrap-env.sh` / `deploy-aws.sh` phase lists and their `--only` / `--from` /
`--check` / `--dry-run` / `SKIP_*` selectors — do not duplicate them here. Namespace
layout lives in the root `AGENTS.md` (`### Namespaces`). This file is the model: what owns what, and the
constraints not visible from a single file. Deploy scripts are **transactions, not
control loops**. They run, exit, and report. They do not retry across invocations, watch
ECR, daemon-reconcile, or detect drift. Do not grow them into a controller.

## Source of Truth Chain

```
config/deployments/{env}.yaml
  → values-generator.ts --cdk-context   → cdk deploy -c …
  → values-generator.ts --env-contract  → FANGORN_* env vars
      → CDK → SSM → envsubst → clusters/{env}/*.yaml + helm values.yaml.tpl
```

- `values-generator.ts` (`aws/lib/outputs/`) has exactly two modes: `--env-contract` and
  `--cdk-context`. It is not a drift detector; there is no `--validate`.
- A config resolves through **profile → tier defaults → explicit overrides**. Profiles:
  `managed-aws`, `self-contained`. Tiers derive from the environment NAME (`prod` →
  prod, `integ` → integ, everything else → dev). Sizing (storage, Multi-AZ, NAT count,
  backup/log retention, Serverless ACUs) is tier-derived in
  `aws/lib/config/environments.ts` (`TIER_DEFAULTS`), never in the profile. `review*`
  is dev-tier but takes integ's ACU bounds and defaults IAM database auth on
  (`defaultDbIamAuth`).
- Boolean toggles are tri-state via `parseBooleanContext`: unset → tier default,
  `"true"`/`true` → on, anything else → off. Never coerce unset to `false`.
- `_deploy-common.sh` sources the generated contract, so every deploy script inherits
  it. An explicit env var wins; a config that fails to resolve aborts the deploy.
- `AWS_PROFILE` is **never** defaulted — `aws eks update-kubeconfig` bakes it into the
  kubeconfig exec block, and CI has no per-target profile. (`TARGET` is required for
  `MODE=aws` and defaults to `local` under `MODE=local`;
  `AWS_ACCOUNT` resolves from `sts get-caller-identity`; `AWS_DEFAULT_REGION` is
  required — no default region.)

## Charts and Images from ECR

Charts are mirrored to one per-env OCI registry,
`oci://<acct>.dkr.ecr.<region>.<ECR_DOMAIN>/fangorn-{env}-helm/<chart>`, authenticated
with Pod Identity. `AWS_PARTITION` derives from the region and `ECR_DOMAIN` from the
partition (`aws`, `aws-us-gov`, `aws-iso`, …), so non-commercial partitions work without
per-script edits. Adding an upstream chart or image: version into
`operator-versions.env`, one line into the matching `*.manifest`, then redeploy the ECR
stack. `mirror-charts.sh`, `mirror-base-images.sh`, `verify-ecr-mirror.sh`, `bundle.sh`,
and `ecr-stack.ts` all loop over the manifest — a chart cannot be mirrored before its repo exists. An operator
version belongs in `operator-versions.env`, never in the Makefile. An image with a
`docker/third-party/<name>/Dockerfile` ships as that Dockerfile built on the upstream
image, and its `trivyignore.yaml` holds its scan exceptions (CONTRIBUTING.md, "Security scan").
A rebuild never ships under the upstream tag: builds aren't reproducible, so that tag
would be re-pushed with a new digest every pipeline and never change `image.tag`. It
ships as `<upstream tag>-fangorn.<hash>` (`image_ship_tag` in `_manifest-lib.sh`), the
hash over its build inputs as `rebuild-stamp.sh third-party/<name>` defines them. The tag moves exactly when a build input does, so the skip gate
rolls it out with no special code, `IfNotPresent` stays correct, and a tag already in ECR
is never rebuilt or overwritten. Every consumer that sets a rebuilt image's tag for a
registry calls `image_ship_tag`, and the chart defaults are the ship tags
(`sync-derived-versions.py`); only a local k3s, which has no registry, uses upstream
tags, which `make build-third-party` overrides in containerd. Bump `SECURITY_PATCH_EPOCH` to force a base-image OS-package rebuild.

`install-operators.sh` refuses an incomplete ECR mirror on `MODE=aws`
(`verify-ecr-mirror.sh`, see `scripts/README.md`). `deploy-aws.sh`'s mirror phase
mirrors only the images the deploy needs, never a chart, so run `mirror-charts.sh`
after bumping a chart pin.

Every operator follows one scheme in `install-operators.sh`: its chart from
`chart_url <op> <version>` / `pull_chart` (`CHART_SOURCE`: the environment's ECR on
EKS, `--charts` or the registry's `-helm` repository elsewhere, else its
`operator-charts.manifest` row), its images under `IMAGE_PREFIX` (the environment's
ECR on EKS, else `--registry` / `global.imageRegistry`) at their
`operator-images.manifest` paths, and `PULL_SECRET` (`global.imagePullSecrets[0].name`)
through the chart's own pull-secret value (`--pull-secret-key`, or
`--pull-secret-list` for the Valkey Operator's list of names). The fork's operators —
CloudNativePG, the Keycloak Operator (`keycloak-operator.sh` takes `IMAGE_PREFIX` and
`PULL_SECRET` from the script), the Valkey Operator and the OpenTelemetry, Grafana and
Fluent Operators — follow it like upstream's, with their gating unchanged.

`first-party-images.env` (name → Dockerfile → dev/prod targets) is read only by
`bundle.sh`; its header lists the other image lists a new image must be added to.
The Python image creates per-service entry points (`xylem-server`, `roots-geospatial-esri`, …) at build
time; hot reload mounts source but does not regenerate them, so a new service needs a
rebuild.

Two operators do **not** live in `fangorn-infrastructure`: Envoy Gateway — controller,
Gateway, HTTPRoutes, and proxy all sit in `fangorn-gateway` — and the Keycloak Operator,
which runs in `fangorn-auth` and watches only that namespace.

`install-operators.sh` installs, in `fangorn-infrastructure`: cert-manager, KServe
(CRDs, controller, runtime configs; `features.mlops`), Flink and Spark operators
(`features.streaming`; the Spark operator's `crds/` are applied server-side from the
pulled chart before the release, as the Valkey Operator's are below), and — by mode — metrics-server, External Secrets and
external-dns (AWS only), and the CloudNativePG operator (`cloudnative-pg`). CNPG always
installs locally; on AWS it installs only when `auth_in_cluster_keycloak`
(`_deploy-common.sh`) is true — `identity.provider: keycloak` with no external Keycloak
URL, the same gate `helm-deploy-auth.sh` uses — because Keycloak's database is then a
CNPG Cluster. No current AWS environment meets it (they run Cognito and Aurora), so none
installs it. CNPG's chart, operator image and Postgres operand image are three pins
(`CNPG_VERSION`, `CNPG_OPERATOR_IMAGE_VERSION`, `CNPG_POSTGRES_IMAGE_VERSION`); Renovate
tracks the chart on ghcr.io (where the install pulls it) and the operand (held on PG 17),
and the operator image is derived from the chart (see "Chart-derived operator images"
below); on AWS
the chart, operator and operand all come from the ECR mirror, so an environment that
switches to the in-cluster Keycloak must have run the mirror for those rows first.
The Valkey Operator (`valkey-operator`, chart `VALKEY_OPERATOR_VERSION`, image
`VALKEY_OPERATOR_IMAGE_VERSION`) installs on MODE=local only — AWS runs ElastiCache
Serverless, and its AWS `chart_url` row refuses. Helm never upgrades a chart's `crds/`,
so the script pulls the pinned chart, applies its `crds/` with `kubectl apply
--server-side --force-conflicts`, installs the release from that pull and waits for its
rollout; a version bump therefore moves the CRDs before the controller, as the operator's
UPGRADE.md requires. Its manifest rows exist so a bundle carries it. Like every row, they
also get ECR repos (`ecr-stack.ts`) and are mirrored by `mirror-charts.sh` /
`mirror-base-images.sh all`; nothing on AWS installs it.
`POSTGRES_VERSION` is separate: it is the psql client db-init uses.

The OpenTelemetry Operator (`opentelemetry-operator`, chart `OTEL_OPERATOR_VERSION`,
image `OTEL_OPERATOR_IMAGE_VERSION` — the chart's appVersion, derived from the chart)
installs in both modes,
after the script has waited for the cert-manager webhook and its CA bundle (that wait
now runs for every profile, not only with `features.mlops`), and its rollout is waited
for. Its webhook certificate comes from cert-manager; its pod-mutation webhook is scoped
to `fangorn-observability`; `manager.collectorImage` is the core collector image
(`OTEL_COLLECTOR_IMAGE_VERSION`, the chart refuses an empty one); on AWS the chart, the
operator image and that collector image come from the ECR mirror. The chart templates
its CRDs, so they carry `helm.sh/resource-policy: keep`: `install_operator` uninstalls a
release before a chart version change, and without `keep` that would delete the CRDs and
the `otel` CR with them. The chart's busybox `helm test` pods have no switch and are
never run, so busybox is not mirrored. It reconciles helm/observability's one
OpenTelemetryCollector `otel` into `deployment/otel-collector` and `svc/otel-collector`
(the operator names them after the CR — the name every `otelEndpoint` needs):
core → Tempo locally, ADOT → X-Ray and CloudWatch EMF under the
`fangorn-observability` ServiceAccount on AWS. `helm-deploy-observability.sh` waits for
that Deployment after `helm upgrade`. `make clean-all` uninstalls the operator after
the observability release (which takes the CR while the operator still runs) and then
deletes the `*.opentelemetry.io` CRDs; `helm-destroy.sh` and `cleanup-orphan-crds.sh`
sweep the `opentelemetry.io` group on AWS.

**AWS prerequisite before the next `deploy-observability`** on every AWS
environment: the CDK ECR stack must create the new repos (`fangorn-<env>-helm/
opentelemetry-operator` and `fangorn-<env>/open-telemetry/opentelemetry-operator/
opentelemetry-operator`), then `mirror-charts.sh <env> all` and `mirror-base-images.sh
<env> all` must push them, then `install-operators.sh` must run — the observability
chart refuses to render without the `opentelemetry.io/v1beta1` API. A hand deploy
runs `deploy-aws.sh` (which orders operators before observability) after the mirror.
The first deploy hands the chart-owned `svc/otel-collector` (and `deployment/
adot-collector`) to the operator: telemetry export pauses until the operator's
`otel-collector` rolls out.

The Grafana Operator (`grafana-operator`, OCI chart `GRAFANA_OPERATOR_VERSION`, image
`GRAFANA_OPERATOR_IMAGE_VERSION` — the chart's appVersion `v<chart>`, lockstep-tested and
one Renovate group) installs in both modes right after the OpenTelemetry Operator, and
its rollout is waited for. `crds.immutable=false` makes its CRDs chart templates, so they
upgrade with the chart and carry `helm.sh/resource-policy: keep` (the uninstall
`install_operator` runs before a chart version change cannot cascade-delete the Grafana
CR); `watchNamespaces=fangorn-observability`; on AWS the chart and the operator image
come from the ECR mirror. It reconciles helm/observability's Grafana CR `grafana` into
`deployment/grafana-deployment` and `svc/grafana-service` — the gateway's `/grafana`
backend, so keep the CR's name — and applies each GrafanaDatasource (Tempo, the default;
X-Ray and the environment's CloudWatch namespace on AWS) through Grafana's API, re-applying
every `grafana.datasourceResyncPeriod` (1m) because Grafana is stateless. The CR keeps the
namespace's `default` ServiceAccount (no Pod Identity association) and the
values' image, resources and probes; the GF_* env became `spec.config` (proxy auth on
`X-WEBAUTH-USER` with sub-path serving behind ext_authz, anonymous Viewer without it, and
`plugins.preinstall_auto_update=false` — the operator's read-only root filesystem breaks
Grafana's start-up update of its bundled Tempo plugin). No CR lists `spec.plugins`, so
the operator never downloads a plugin. The admin login is the operator-generated Secret
`grafana-admin-credentials`; the chart's admin/admin values are gone.
`helm-deploy-observability.sh` waits for `deployment/grafana-deployment` and for every
GrafanaDatasource to be `DatasourceSynchronized`. `make clean-all` uninstalls the operator
after the observability release (which takes the CRs while the operator still runs, so
their finalizers clear) and then deletes the `*.grafana.integreatly.org` CRDs;
`helm-destroy.sh` and `cleanup-orphan-crds.sh` sweep that group on AWS.

**AWS prerequisite before the next `deploy-observability`** (and the gateway deploy, whose
`/grafana` route now targets `grafana-service`) on every AWS environment:
the CDK ECR stack must create `fangorn-<env>-helm/grafana-operator` and
`fangorn-<env>/grafana/grafana-operator`, then `mirror-charts.sh <env> all` and
`mirror-base-images.sh <env> all` must push them, then `install-operators.sh` must run —
the observability chart refuses to render without the `grafana.integreatly.org/v1beta1`
API. `/grafana` is unavailable between the observability deploy (which removes the old
`svc/grafana`) and the gateway deploy that follows it.

The Fluent Operator (`fluent-operator`, https chart `FLUENT_OPERATOR_VERSION`, operator
image `FLUENT_OPERATOR_IMAGE_VERSION` — the chart's appVersion — and Fluent Bit image
`FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION` — the chart's default `fluentbit.image.tag`;
both derived from the chart) installs in both modes after the Grafana Operator, and its rollout is
waited for. Helm never upgrades a chart's `crds/`, so `install-operators.sh` pulls the
pinned chart, applies its `crds/` (`fluentbit.fluent.io` and `fluentd.fluent.io`)
server-side, and installs from that pull with `fluentbit.enable=false` (no chart-owned
FluentBit, pipeline or DaemonSet), `containerRuntime=containerd`,
`fluentbit.input.systemd.enable=false` and `operator.disableComponentControllers=fluentd`;
on AWS the chart and the operator image come from the ECR mirror. It reconciles
helm/observability's FluentBit CR and its `ClusterFluentBitConfig` `fangorn-fluent-bit`,
`ClusterInput` (tail `/var/log/containers/fangorn-*.log`, minus its own pods; 5MB memory
buffer; no position DB, no PVC), `ClusterFilter` (kubernetes, merge-log, labels),
`ClusterParser` (CRI, or json-file on a docker k3s) and `ClusterOutput` (CloudWatch Logs
`/fangorn/<env>/platform` on AWS, one auto-created stream per pod; OTLP/HTTP to `otel-collector:4318` locally, where the
collector's logs pipeline prints each batch with the `debug` exporter). The operator
renders those into the Secret `fangorn-fluent-bit` and runs the CR as a DaemonSet under a
ServiceAccount **named after the CR**, which it owns (deleting the CR deletes it; the CRD
has no field to name another). So the CR is `fangorn-fluent-bit`, never the shared
`fangorn-observability` ServiceAccount apply-cluster-config creates for the ADOT collector
and the canary: the EKS stack gives `fangorn-fluent-bit` its own Pod Identity association
to the observability role (CloudWatch Logs), and CDK must deploy it before the
observability chart. The operator also grants that ServiceAccount `get pods` for the
kubernetes filter.
`helm-deploy-observability.sh` sets the CR's image in both modes (the chart's default tag
is a copy of the pin, kept in step by `sync-derived-versions.py`, for a direct `helm
install`), reads the local node's container runtime (`docker info` names a docker k3s's
log root) and sets `fluentBit.inotify=false` locally — a desktop k3s's container shims
hold root's inotify instances (one each, default limit 128), so Fluent Bit polls the
config and the files there — then waits for `daemonset/fangorn-fluent-bit`. The old
`daemonset/fluent-bit` and `configmap/fluent-bit-config` carry other names, so Helm just
deletes them. `make clean-all` deletes any FluentBit and Cluster* CRs left while the
operator still runs, uninstalls it, then deletes both CRD groups and the
`fluent-operator-fluent-bit[-<CR>]` ClusterRole and ClusterRoleBinding the operator
creates for the DaemonSet (its finalizer leaves them); `helm-destroy.sh` does the same on
AWS, and `cleanup-orphan-crds.sh` sweeps both CRD groups.

**AWS prerequisite before the next `deploy-observability`** on every AWS
environment: the CDK ECR stack must create `fangorn-<env>-helm/fluent-operator`,
`fangorn-<env>/fluent/fluent-operator/fluent-operator` and
`fangorn-<env>/fluent/fluent-operator/fluent-bit` (it keeps
`fangorn-<env>/aws-observability/aws-for-fluent-bit`, which the old DaemonSet pulls
until this deploy replaces it and a rollback pulls again), then `mirror-charts.sh <env> all` and
`mirror-base-images.sh <env> all` must push them, then `install-operators.sh` must run —
the observability chart refuses to render without the `fluentbit.fluent.io/v1alpha2` API.
Log shipping pauses between Helm deleting `daemonset/fluent-bit` and the operator's
DaemonSet rolling out; a restarted Fluent Bit starts at the tail of each file (no position
DB), so lines written in that gap are not shipped.

The Keycloak Operator is the one operator installed from plain manifests, not a chart
(upstream publishes none): `keycloak-operator.sh install` — called by
`install-operators.sh` under the same gate as CNPG (always locally, on AWS only when
`auth_in_cluster_keycloak`) — applies the four `k8s.keycloak.org` CRDs server-side from
`keycloak/keycloak-k8s-resources` at `KEYCLOAK_OPERATOR_VERSION`, then renders
`kubernetes.yml` through a throwaway kustomization into `fangorn-auth` (with the
operator image and its `RELATED_IMAGE_KEYCLOAK` under `IMAGE_PREFIX` when there is one —
the ECR mirror on AWS — and the pod pulling with `PULL_SECRET`) and waits for
`deploy/keycloak-operator`. The files are listed in `operator-files.manifest`;
`bundle.sh operators` ships them under `files/`, `install.sh` extracts them, and
`OPERATOR_FILES_DIR=<dir>` makes the script read them instead of downloading.
`KEYCLOAK_OPERATOR_VERSION` must equal `KEYCLOAK_VERSION` (one operator release supports
one Keycloak release): one Renovate group moves both, and `test_version_lockstep.py`
fails if they differ. Teardown needs no manifests: `keycloak_operator_teardown`
(`_keycloak-operator-lib.sh`) deletes the Keycloak CRs while the operator runs, then every
object labelled `app.kubernetes.io/name=keycloak-operator` (the Deployment, its RBAC and
the ClusterRoles), then the four CRDs. It is the one path, called by `teardown-local.sh`
(`make clean-all`) and `helm-destroy.sh`; `keycloak-operator.sh` has no `uninstall`.

**Chart-derived operator images.** The OpenTelemetry, CloudNativePG and Fluent Operator
images are the ones their chart ships, so Renovate tracks only the chart. Its minor and
patch bumps ride `infrastructure-dependencies` with the other ungrouped infrastructure pins, and the
ungroup-majors rule gives a major its own MR. A Renovate group cannot make an image tag equal a chart's appVersion: it moves
each dependency to its own newest release, and ghcr publishes an operator image before
the chart that ships it. Instead `sync-derived-versions.py`, a Renovate `postUpgradeTask`
in the bot's `fangorn-dev` image (which has helm, mikefarah yq v4 and the network), runs
`helm show` on the bumped chart — from the `operator-charts.manifest` source the install
pulls — and writes the appVersion (and Fluent's default `fluentbit.image.tag`), read with
yq, into
`operator-versions.env` in the same MR. The comment above each derived pin records the
chart release it was read from and the value it held, so `sync-derived-versions.py
--check` (unit CI, offline) fails a chart bump that skipped the sync and an image pin
edited by hand (the sync restores it). To bump by hand: change the chart pin, then run
`python3 packages/infrastructure/scripts/sync-derived-versions.py` from the repo root
(helm and mikefarah yq v4 on `PATH`). The Envoy proxy image
(`ENVOY_PROXY_IMAGE_VERSION`) is derived the same way from the `gateway-helm` pin,
but gateway-helm leaves the proxy image empty, so the sync reads the release's
`DefaultEnvoyProxyImage` from the Envoy Gateway source at that tag
(raw.githubusercontent.com) — the proxy the controller was released against.

`install-operators.sh` applies a chart version change as a plain `helm upgrade`. It
uninstalls a release only when the release is not deployed, its CRDs went missing, or a
dependency was reapplied (`--force-after`). An uninstall deletes every CRD the chart
templates without a keep policy, and every custom resource of that type. So the External
Secrets CRDs carry `helm.sh/resource-policy: keep`, as cert-manager's do. After an
uninstall, and before the External Secrets install, the script waits for terminating
CRDs to finish deleting and fails if they take longer than `CRD_SETTLE_TIMEOUT`
(default 5m).

The Spark and Flink images fetch their Maven jars in a `jars` stage that takes only the
jar versions, so the layer cache serves it until a version changes. `docker/maven-jars.sh`
checks each jar against its published SHA-1. Maven Central rate-limits (429) the CI
addresses, so the `MAVEN_REPOSITORY` build arg defaults to Google's Maven Central
mirror; set it to use another.

The dev image makes the root `.npmrc` npm's global config, so `npm install -g` and `npx`
honour its `min-release-age` like `npm ci` does.

## Pod Identity

Five consolidated roles — `platform`, `predictor`, `eso`, `dns`, `observability` — never
per-service, bound to service accounts by `CfnPodIdentityAssociation` in `eks-stack.ts`.
Under IAM database auth with an RDS Proxy there is a sixth, `db-init`: it alone can log
in as the master user (`rds-db:connect` on the cluster), so that capability is not
shared with every pod on the platform role. It has no Secrets Manager access.
Password-auth and proxy-less environments do not create it.
The Pod Identity Agent (bundled with EKS Auto Mode) injects credentials via
`AWS_CONTAINER_CREDENTIALS_FULL_URI`, so service accounts need no
`eks.amazonaws.com/role-arn` annotation. `predictor` is deliberately minimal (S3 read on
`predictors/*` only) because user code runs in those pods. A model-backed compute
deployment therefore *stages* its MLflow artifact into `predictors/_models/{workspace}/
{capability}/` at deploy time (`predictor_artifact.py`) rather than serving it from
MLflow's own prefix — widening the role to `mlflow/*` instead would let one workspace's
capability code read every other workspace's models, since MLflow paths are
experiment/run-keyed and cannot be workspace-scoped in IAM.

The same reasoning keeps the role off the **data** prefix, which is why a dataset-backed
capability does not read S3 with the pod's credentials at all. `roots-mlops-capabilities`
validates the request-supplied location against the caller's workspace, then presigns a
GET for exactly that object and passes the URL in the handle
(`fangorn/roots/mlops/capabilities/dataset_access.py`); the harness fetches it over plain HTTPS with no
credentials. So the workspace boundary is something the pod *cannot* widen rather than
something it is trusted not to — agent-authored code calling boto3 directly reaches
nothing. URLs are minted per invocation and never persisted. The consequence to know
about: an endpoint POSTed to directly in-cluster, around the capabilities server, cannot
read workspace data — `read_dataset` refuses a handle with no URL instead of attempting
it. Granting `xylem/*` to the role would fix that and reintroduce the cross-workspace
read.

One more role is **assumed, not associated**: `workspace-reader`
(`createWorkspaceReaderRole`). It is the scope for workspace-data reads by xylem and the
roots servers, whose platform role otherwise reads and writes the whole data bucket. An
association gives a pod one role for its lifetime, but one pod serves every workspace,
so the platform role calls `sts:AssumeRole` per workspace with two session tags,
`workspace_id` and `workspace_ns` (the Iceberg namespace), and the role's `s3:GetObject`
/ `s3:ListBucket` grant substitutes them into its resources:
`xylem/<ws>/*`, `xylem/iceberg/<ws_ns>/*` and `<ws>/*`, each ending in `/` so `ws-a`
cannot match `ws-ab`. Read only; the bucket is SSE-S3, so no KMS grant. The trust admits
only the platform role and requires both tags, so leaving one off cannot widen the
grant; the only other keys it accepts are the transitive EKS Pod Identity tags, which
the grant never reads. Sessions last at most an hour (the role-chaining limit).
It also pins the tag values: `workspace_id` must match `ws-?*` and `workspace_ns`
`ws_?*`, and neither may contain `/`, so a value like `xylem` cannot turn `<ws>/*` into
every workspace. Ids are not all `ws-<12 hex>` (seeded `ws-test-1`), so IAM checks only
the prefix. IAM cannot tie the two tags together: the credential provider must derive
`workspace_ns` from `workspace_id` (`-` → `_`), never accept it from the caller, or a
session can pair one workspace's files with another's Iceberg tables.
The prefixes are `WORKSPACE_LAYOUT_PREFIXES` in `constants.ts` and must match where
heartwood writes. The ARN is published to `/fangorn/{env}/iam/workspace-reader-role-arn`
(not `/irsa/`: it is not a Pod Identity role) and reaches the pods as
`FANGORN_STORAGE_READER_ROLE_ARN` via `helm-deploy-fangorn.sh` →
`objectStorage.readerRoleArn`; the deployment config's `storage.scopedCredentials` rides
the env contract as `FANGORN_STORAGE_SCOPED_CREDENTIALS` → `objectStorage.scopedCredentials`
and is off by default. With it on, heartwood's `WorkspaceCredentialProvider`
(`fangorn.heartwood.aws.workspace_credentials`) issues and caches one session per
workspace (refreshed at 80% of its hour), and every reader in xylem and roots signs
with it; writes stay on the platform role. A pod with the flag on and no ARN refuses
to start, except on local k3s, where `objectStorage.allowLocalCredentials`
(`FANGORN_STORAGE_ALLOW_LOCAL_CREDENTIALS`, set only by `clusters/local`) lets it read
with its own credentials. Local k3s renders no ARN unless a developer configures a
dev reader role: the same `WorkspaceReaderRole` construct
(`aws/lib/constructs/workspace-reader-role.ts`) built for their own identity and
dev bucket. Without one, local has no S3-enforced isolation. Under
`iamPermissionsBoundaryArn` the boundary must allow S3 read on the reader and
`sts:AssumeRole`/`sts:TagSession` on the platform role.

An association is per **(namespace, service account)**. A workload with its own service
account — `fangorn-entmoot-worker`, `fangorn-script-scheduler` (distinct SA names so
each workload's Warden capability is granted separately; only the worker projects a
Warden-audience token, the scheduler mounts none) — still uses the platform role but
needs its own association, or its pods get no credentials at all.
`SERVICE_ACCOUNTS` in `aws/lib/config/constants.ts` is the list. Bedrock resource ARNs
use `*` for the region under `bedrockRegionScope: all-regions` (default, so cross-region
inference profiles resolve) and the environment's own region under `single-region`.

## CDK Stacks

Stack ids are `{env}-Fangorn-<Name>`, one file per stack in `aws/lib/stacks/`.
`aws/bin/app.ts` reads every input from CDK context, and each context key it reads has a
matching emitter behind `values-generator.ts --cdk-context` (`renderCdkContext` in
`aws/lib/config/deployment-config.ts`) — except the CI/identity
keys (`ciRoleArn`, `saml*`,
`keycloakClientSecret`), which come from `cdk.json` or an explicit `-c`. Conditional
creation:

- `-Auth` is one stack id with two implementations — `AuthStack` under
  `identity.provider: cognito`, `KeycloakStack` otherwise, so a region without Cognito
  never provisions a pool it cannot use.
- `-Ingress` is created whenever `envConfig.edge.termination !== "none"`. Do not gate
  it on a hostname or a hosted zone: an environment can terminate TLS with a
  certificate it brought and have no DNS of its own. `hostedZoneId` is mandatory only
  for the `integ` and `prod` tiers — dev/review deploy without one.
- `networkMode: create` builds a 2-tier VPC + endpoints; `import` deploys into an
  existing VPC/subnets.
- `synthesizer: cli-credentials` deploys with the caller's own credentials instead of
  the bootstrap execution roles; `iamNamePrefix` / `iamPermissionsBoundaryArn` attach
  the `IamConventions` aspect. All three are no-ops when unset, so existing environments
  synthesize unchanged.

Stacks publish SSM under `/fangorn/{env}/…` (`SSM_PATHS` in `constants.ts`); Pod
Identity role paths keep the legacy `/irsa/` segment.
`ssm-helpers.sh::export_infra_vars` reads them into the env envsubst consumes.

## Values Resolution

`clusters/template/` is the scaffold for a new env — integ's posture, nothing
account/region/domain-specific. `helm-deploy-fangorn.sh` value order (AWS): rendered
`values.yaml.tpl` → `config/components.yaml` → `clusters/{spec}/global.yaml` →
`clusters/{spec}/values.yaml`; reversing components and values.yaml would let global
feature defaults beat an env that opts a subsystem on.

`clusters/{spec}/global.yaml` is optional and holds the `global:` block every chart
shares (pull secrets, extra env, volumes and mounts, registries). Every chart deploy
passes it with `-f` (`add_global_values` in `_deploy-common.sh`), and `make dev-infra`
passes the local one to `fangorn-dev` when it exists.

`helm-deploy-gateway.sh` value order (AWS): `config/components.yaml` →
`clusters/{SPEC}/global.yaml` → its own per-env file → the `features` block of
`clusters/{SPEC}/values.yaml`. The per-env
file resolves keyed on `CLUSTER_SPEC` (so review1..reviewN share `values-review.yaml`
by declaration): `values-{SPEC}.yaml`, then `values-{SPEC}.yaml.tpl`, then a named
error. There is deliberately NO fallback to another environment's file — inheriting
one hands this env that one's MCP routes and edge ACL, which is how an env came up
unreachable behind review's allowlist while every health check reported green.
`make new-env` scaffolds `values-<TARGET>.yaml` from `values-template.yaml`; for a
`dev-<you>` env that file is written but not covered by `.gitignore`, so don't commit
it. The edge
ACL itself is not a values-file concern: it is `edge.sourceRanges` in the deployment
config, applied by the deploy as one `--set`.

The profile comes LAST and **only** its `features` block is taken, via
`_features-lib.sh::features_block`: which heavy subsystems an environment runs is
platform-wide, so one file decides it for both charts and no gateway values file may
carry its own copy (`test_no_gateway_values_file_declares_the_profile`). Nothing else
from `clusters/{env}/values.yaml` may reach this chart — those are fangorn-chart
values, and several of their keys (`mlops`, `observability`, `global`) mean different
things here. `MODE=local` is the one exception, passing the whole file because the
local gateway's `roots` routes are declared in it.

Those `/roots/<routePath>` routes (and their BackendTrafficPolicies) render only with
`roots.exposeDirectRoutes: true`. It defaults to `false` in the gateway chart's
`values.yaml` and no overlay sets it: a direct route lets a caller hand roots any dataset location, bypassing Xylem's resolution, and
Xylem reaches roots on in-cluster service URLs anyway
(`test_gateway_direct_roots_routes.py`). `register-servers.sh` run from a host
therefore never probes a roots server through the gateway — Xylem's registration
introspect is its readiness wait, retried on 503 for the server's `waitTimeout`. The
preflight render's dangling-backend check renders with the flag on, so server lists a
cluster could switch on still need their Services.

## Helm Charts and Features

`fangorn-data` (local PostgreSQL/Valkey; formerly `fangorn-dev`) is deployed
only by `helm-deploy-data.sh` (`make dev-infra`), which refuses `MODE=aws` — Aurora and
ElastiCache cover it there. The script takes both images from `operator-versions.env`
and waits for the Cluster and the ValkeyCluster to be Ready. It also stops when the old
`fangorn-dev` release is still installed: the CRs and Secrets kept their names but not
their release ownership, so a cluster from before the rename needs one `make clean-all`.
Its PostgreSQL is a CloudNativePG `Cluster` named by `postgresql.clusterName`
(`fangorn-pg`), fronted by the `fangorn-data-postgresql` Service every DSN uses. CNPG
only bootstraps the `fangorn` database and runs the chart's `init.sql`; per-service roles
and schemas still come from the fangorn chart's db-init hook, as on Aurora. The Cluster
carries `helm.sh/resource-policy: keep`, so `make clean` keeps the data and `make
clean-all` deletes the Cluster, then the operator, then the `*.cnpg.io` CRDs.
Its Valkey is a valkey-operator `ValkeyCluster` named by `valkey.clusterName`
(`fangorn-valkey`, at most 41 characters): one shard, no replicas, StatefulSet, 1Gi AOF
persistence on the default storage class, exporter and PDB off, image `valkey.image`
(`helm-deploy-data.sh` sets it from `VALKEY_VERSION`; unset, as on a direct `helm
install` from a bundle, it is `valkey/valkey` at `valkey.imageTag` under
`global.imageRegistry`, and the Cluster's operand likewise `postgresql.image.*`; those
tags are copies of the pins `sync-derived-versions.py` keeps in step). It is cluster mode, so a
multi-key command or MULTI/EXEC across hash slots fails with CROSSSLOT, exactly as on
ElastiCache Serverless — the entmoot client and the UI only issue single-key commands and
non-transactional pipelines (`test_valkey_cross_slot.py`, `valkey-cross-slot.test.ts`).
The default user stays `nopass`: the chart declares it in `spec.acl.users` (enabled,
`password.type: Any`, `+@all ~* &*`), because valkey-operator v0.9 switches an undeclared
`default` off and every client then fails with NOAUTH; the operator adds only its own
`_operator` / `_replication` users, so clients need no credentials. The `fangorn-data-valkey` Service
selects `valkey.io/cluster: fangorn-valkey`, keeping `valkey.url` in `clusters/local`. The
operator owns `app.kubernetes.io/component` on its pods (`valkey-node`) and rejects it in
`podMetadata`, so the pods carry `fangorn.io/component: valkey`, which the fangorn chart's
entmoot-worker and script-scheduler egress policies select under `valkey.mode: off`
(the fangorn chart runs no Valkey of its own: `valkey.mode` is `off` or `aws`, and the
retired `local` fails the render); the
chart's ingress policy admits entmoot, entmoot-worker, ui and script-scheduler on 6379 and
the operator namespace on 6379/16379. The ValkeyCluster is `keep` too; `make clean-all`
deletes it, its retained PVCs (`-l valkey.io/cluster`), the operator and the `*.valkey.io`
CRDs.
`auth` (in-cluster Keycloak + its PostgreSQL) is installed by `helm-deploy-auth.sh` only
when `auth_in_cluster_keycloak` is true (`identity.provider: keycloak` without an
externally-run Keycloak); cognito environments skip it. Its PostgreSQL is a CloudNativePG
`Cluster` (`fangorn-auth-pg`, `postgresql.clusterName`) with no superuser access; initdb
creates the `keycloak` database owned by `keycloak` from a basic-auth Secret built from
`postgresql.auth.*`. The `fangorn-auth-postgresql` Service selects the CNPG primary.
Keycloak itself is a `k8s.keycloak.org/v2beta1` `Keycloak` CR, `fangorn-auth-keycloak`,
run by the Keycloak Operator (production `start`, so a first boot is slower than the old
`start-dev`): `spec.db` points at `fangorn-auth-postgresql` with the owner Secret,
`bootstrapAdmin` at a Secret from `keycloak.auth.*`, and `hostname` is required —
`http://localhost:8080` locally, `https://$FANGORN_DOMAIN_NAME` (with
`proxy.headers: xforwarded`) on AWS, where an unset domain fails the deploy. The
`fangorn-auth-keycloak` Service is an alias selecting the operator's pods
(`app=keycloak`, `app.kubernetes.io/instance=fangorn-auth-keycloak`), so every consumer URL
keeps working. The realm is the `fangorn` `KeycloakRealmImport`; its client secrets are
`spec.placeholders` from the `fangorn-auth-realm-clients` Secret
(`keycloak.realm.clients.*`, equal to the platform's copies in `clusters/local/values.yaml`).
A realm import creates the realm and never updates it, so a realm edit needs `make
clean-all && make dev`. The script sets `postgresql.imageName` and `keycloak.image.tag`
from `CNPG_POSTGRES_IMAGE_VERSION` and `KEYCLOAK_VERSION` (upstream locally, the ECR
mirror on AWS); unset, as on a direct `helm install` from a bundle, both are derived
from `global.imageRegistry` and the chart's copies of those pins
(`postgresql.image.tag`, `keycloak.image.tag`, kept in step by
`sync-derived-versions.py`). It then waits for `cluster/fangorn-auth-pg` Ready,
`keycloak/fangorn-auth-keycloak` Ready and `keycloakrealmimport/fangorn` Done. The Cluster
and its Secret are `keep`, so `make clean` keeps Keycloak's users. The chart defaults
its credentials (`keycloak.auth.admin*`, `postgresql.auth.password`,
`keycloak.realm.clients.*`) to dev literals; locally they stand, but on AWS the script
fails closed unless `FANGORN_AUTH_KEYCLOAK_ADMIN_USER`,
`FANGORN_AUTH_KEYCLOAK_ADMIN_PASSWORD`, `FANGORN_AUTH_POSTGRES_PASSWORD`,
`FANGORN_AUTH_UI_CLIENT_SECRET` and `FANGORN_AUTH_API_CLIENT_SECRET` are all set and none
equals its chart default (each goes to helm through a mode-600 `--set-file`, never
argv). It also stops when the installed release still owns
`PersistentVolumeClaim/fangorn-auth-postgresql` (the pre-CloudNativePG database, which
the next upgrade would delete): run `make clean-all` locally, or back up the `keycloak`
database and rerun with `FANGORN_AUTH_ACCEPT_DATA_LOSS=true`. `observability` (the
OpenTelemetryCollector CR `otel`, Tempo, the Grafana CR `grafana` and its
GrafanaDatasource CRs) is installed by `helm-deploy-observability.sh`.

Connector mTLS client certs and the CA bundle are not ExternalSecrets:
`helm-deploy-fangorn.sh` runs `materialize-certs.sh` when a
`config/deployments/{TARGET|SPEC}-certs.yaml` manifest exists, rebuilding each declared
Secret (`immutable: true`) from the git-ignored PEMs in the adjacent `certs/` dir on
every deploy, replicating the CA bundle into `fangorn-mlops`. With no `certs/` dir it
runs `--verify-only` and fails if a declared Secret is absent.

Air-gapped: `bundle.sh` builds tarballs on a connected machine; `install.sh` loads them
into the per-env ECR, any OCI registry named with `--registry` (a cluster of your own
installs from it with plain helm and `MODE=local install-operators.sh --values`, as
`docs/deployment/own-cluster.md` shows; `deploy-aws.sh` deploys from ECR only), or a
developer's k3s with `--k3s`, and `bootstrap-env.sh` with `BUNDLE_DIR`
calls it in place of the mirror + push phases. `bundle.sh source` ships the repo as a
git bundle plus build inputs instead, for a recipient who builds the images against
their own mirrors (`docs/deployment/build-from-source.md`). The python and ui Dockerfiles
never download: non-mirrorable inputs come from `scripts/fetch-build-inputs.sh`, and every
package source is an ARG fed by `scripts/build-sources-args.sh`. The deploy's CDK `npm ci`
(`install_repo_npm_deps`) reads the same `NPM_REGISTRY` and trusts the same `docker/ca/`.

The `fangorn` chart deploys cross-namespace: MLflow and KServe resources land in
`.Values.mlops.namespace` (`fangorn-mlops`), not the release namespace. `features` in
`config/components.yaml` AND-gates whole subsystems across every layer — the charts
(`fangorn.featureEnabled`), `install-operators.sh` (mlops off → no KServe; streaming
off → no Spark/Flink; cert-manager installs in every profile, because the OpenTelemetry
Operator takes its webhook certificate from it), `bundle.sh` (lite bundles), and the
integration suite. `scripts/_features-lib.sh` is the shared non-Helm reader: it merges the files
Helm gets with yq as Helm does (`cluster_values_files`: components.yaml, then
`clusters/<spec>/global.yaml` and `values.yaml`; a cluster of your own passes its own with
`--values`) and refuses a switch that is not a boolean, so operator install cannot skip a
controller the charts still render. Heavy subsystems default OFF globally; `integ`, `review` and `local`
opt back in through their overlay — `local` included because the SEADS/predictor path is
developed and tested there.

## Cluster Overlays

`clusters/{env}/infrastructure.yaml` applies BEFORE operators (namespaces,
ServiceAccounts, StorageClasses, NodePools); `platform.yaml` AFTER operators and
AWS-only (ClusterSecretStore + auth ExternalSecrets). Two more files apply in the same
phase, each gated on the database topology (see Secrets): `platform-password-secrets.yaml`
(the master `db-credentials` ESO) only when IAM database auth is off, and
`platform-proxy-secrets.yaml` (per-service ESOs) only when `FANGORN_DB_PROXY_ENABLED !=
false`, IAM auth is off, and the file exists. A third, `platform-test-seed-secrets.yaml`,
applies whenever the overlay ships it (review, integ): it projects AuthStack's
`fangorn-{env}-test-seed-secret` (non-production only) as `fangorn-test-seed-secret`,
which the UI reads through `ui.envFromSecrets` and the verify and UI E2E jobs read to
seed sessions. CDK generates it once, so overlapping pipelines on one environment agree.
All are `envsubst`-rendered, so role ARNs and registries resolve at apply time.
`network-policy.yaml` applies last, from `helm-deploy-fangorn.sh` after a successful
`helm upgrade` (see below).
Tracked overlays: `template`, `integ`, `review` and `local`.
Name a personal environment `dev-<you>` — `clusters/dev-*/` and
`config/deployments/dev-*.yaml` are gitignored.

`CLUSTER_SPEC` defaults to `$TARGET` when `clusters/$TARGET/` exists, else `review` for
a `review*` target; any other target with no overlay is an error (run `make new-env`).

EKS Auto Mode enforces none of the chart's NetworkPolicies unless `kube-system/amazon-vpc-cni`
sets `enable-network-policy-controller: "true"`. Each EKS overlay declares that ConfigMap in
its `network-policy.yaml` (review, integ and template do; any overlay still to roll out is
listed in `render_invariants.ENFORCEMENT_PENDING`). `helm-deploy-fangorn.sh` applies it only after a
successful `helm upgrade`, so enforcement starts against the policies just rendered; never put
it in `infrastructure.yaml` or `platform.yaml`, which apply before Helm. The render check fails
an overlay that renders policies without it or declares it before Helm, and after an AWS deploy
`verify-network-policy-enforcement.sh` fails any policy the VPC CNI has written no
PolicyEndpoint for. No policy may use
`ipBlock.except`: the VPC CNI turns an excepted range into a deny that beats every other
rule. See `docs/deployment/network-policy-enforcement.md`.

Locally, `make infrastructure` runs both apply/install steps in `MODE=local` against
upstream OCI charts (no ECR mirror), and `clusters/local/infrastructure.yaml` creates
`fangorn-gateway`, `-infrastructure`, `-observability`, `-mlops` plus the
`fangorn-observability` ServiceAccount (the chart creates the platform and predictor
accounts) — the rest come from `--create-namespace`. Local mode skips the `platform`
phase (no ExternalSecrets) and external-dns.

## Secrets

Only credentials come from ExternalSecrets — never non-credential config — and under
IAM database auth no *database* credential does either. The topologies:

- **IAM auth (proxy + `database.iamAuth`, review/integ)**: NOTHING authenticates to
  Postgres with a password. Every DSN is passwordless plain config and the client mints
  a per-connection IAM token (Pod Identity → `rds-db:connect`), including:
  - the service pools, through `fangorn.heartwood.db.build_pool_kwargs` (asyncpg);
  - the Iceberg catalog — `fangorn.icebergCatalogEnv` emits a `xylem_user` DSN plus
    `<PREFIX>ICEBERG_IAM_AUTH=true` for xylem, every Roots MCP server and the Spark
    compaction driver; `fangorn.heartwood.iceberg.attach_iam_auth` hooks the PyIceberg engine's
    `do_connect`, and the Spark job mints one for its JDBC catalog at start;
  - MLflow, which builds its own engine from `MLFLOW_BACKEND_STORE_URI` and takes no
    arguments — so its DSN carries `?plugin=rds_iam`, the SQLAlchemy create-engine
    plugin `fangorn.heartwood.db.sqlalchemy_iam` registers as an entry point. MLflow goes
    through the proxy here (it is in `DB_PROXY_SERVICE_USERS`), unlike under password
    auth, where it reaches Aurora directly;
  - db-init, whose `db-iam-bootstrap` init container mints a token for the master user
    at the DIRECT cluster endpoint and writes it into an in-memory `/credentials`
    volume for the main container (tokens are accepted for ~15 minutes when OPENING a
    connection, so they are minted in the pod, never carried in the chart);
  - the deploy and teardown scripts, through `db_admin_dsn` in `ssm-helpers.sh`
    (`aws rds generate-db-auth-token`, percent-encoded with `jq @uri`), authorized by
    `rds-db:connect` on the deploying role.

  The proxy authenticates to Aurora the same way: `defaultAuthScheme: IAM_AUTH`, no
  `secrets` in its auth list, and an explicit proxy role holding `rds-db:connect` for
  every `DB_PROXY_SERVICE_USERS` entry. The Postgres login roles have no password at
  all — `00-bootstrap.sql` run with `-v iam_auth=true` creates them without one,
  `ALTER ROLE … PASSWORD NULL`s any a previous password-auth deploy left, and grants
  `rds_iam`. No database ESO exists in the cluster, and `apply-cluster-config.sh
  platform` deletes any left from an earlier password-auth deploy (ESO before Secret,
  or ESO recreates it — plus the Secrets db-init itself created, MLflow's in
  `fangorn-mlops` included), then waits only for `auth-secrets` and
  `test-client-secrets`.

  **The master user has no password.** The cluster sets
  `MasterUserAuthenticationType=iam-db-auth` (an L1 override in `database-stack.ts`;
  the construct has no property for it), so Aurora creates `fangorn_admin` as an
  `rds_iam` member and stores no credential: no CDK secret, no Aurora-managed
  `rds!cluster-…` secret. db-init (its own Pod Identity role, `rds-db:connect` only)
  logs in with a token. `fangorn-<env>-db-credentials`, its `<env>-db-secret-arn`
  output and its SSM parameter exist only under password auth.
- **Password auth (proxy, `database.iamAuth` off)**: the pre-IAM behavior. The four
  per-service `*-db-credentials-eso` ExternalSecrets project the proxy users' secrets
  into the cluster, plus `db-credentials` (`platform-password-secrets.yaml`) for
  db-init's superuser DSN and the Iceberg catalog. Each apply and its wait share one
  predicate (`password_secrets_present`, `proxy_secrets_present` — the latter also
  requires the proxy) so they cannot drift. No rotation anywhere: DSN env vars are
  injected at pod start, so a rotation would break every running pod.
- **Proxy-less**: db-init generates each service's k8s secret directly; the per-service
  Secrets Manager secrets don't exist.

`DB_PROXY_SERVICE_USERS` in `constants.ts` is the IAM-auth set (five users, MLflow
included) and must match the login roles created by
`helm/fangorn/sql/init/00-bootstrap.sql` plus `helm/fangorn/sql/mlflow/bootstrap.sql`.
`DB_PASSWORD_AUTH_PROXY_USERS` is the same list minus `mlflow_user` — the four
per-service Secrets Manager secrets, the proxy's auth list, and the ExternalSecrets in
`platform-proxy-secrets.yaml` under password auth.

A first deploy that switches an existing environment to IAM auth is disruptive by
design: the old passwords stop working the moment the bootstrap grants `rds_iam`, and
running pods keep their startup DSNs until they restart. There is no cutover path.

The switch is also one-way in code. Nothing revokes `rds_iam`, and the master user has
no password under IAM auth, so setting `dbIamAuth=false` on an environment already on
IAM auth wedges the next deploy: db-init's password login as `fangorn_admin` is refused
before any SQL runs. Pick the mode when the environment is created. To go back anyway:

1. Purge the old CDK secret, whose name CloudFormation reserved for 30 days when it
   deleted it: `aws secretsmanager delete-secret --secret-id
   fangorn-<env>-db-credentials --force-delete-without-recovery`.
2. Connect as `fangorn_admin` with a token (`aws rds generate-db-auth-token`) and
   `REVOKE rds_iam FROM` every service user.
3. Redeploy CDK with `dbIamAuth=false`, which creates the CDK secret again, then give
   the master user that password: `aws rds modify-db-cluster
   --master-user-authentication-type password --master-user-password …`.
4. Run the platform deploy.

`verify:db-passwordless` (MR and mainline pipelines) checks this after every deploy
with `scripts/verify-db-passwordless.sh <target>`. It tries any per-service
`fangorn-<env>-db-<user>` password still in Secrets Manager against the cluster
endpoint and the proxy (it does not read the master password: the `rds_iam` check
covers the master user),
checks that every login role is an `rds_iam` member, and checks that no database
credential Secret or ExternalSecret exists in the cluster. Any accepted password, any
password-capable role, or any login attempt that never reached the credential check
fails the job. Password-auth environments report "not applicable".

## Database Migrations

**dbmate**, ordered files in `helm/fangorn/db/migrations/`
(`YYYYMMDDHHMMSS_description.sql`, each with `migrate:up` and `migrate:down`).

1. `helm/fangorn/sql/init/00-bootstrap.sql` creates schemas, login roles, and grants as
   superuser; `dbmate up` then applies migrations in timestamp order, each setting its
   own role (`SET ROLE <svc>_user; SET search_path TO <svc>; …; RESET ROLE;`). Role-drop
   migrations (`drop_retired_*_user`) are the exception: they run as the migrating
   admin, with no `SET ROLE`.
2. The db-init Job is a `pre-install,pre-upgrade` hook at weight `-4` (its RBAC at
   `-5`, ConfigMaps at `-6`), so every `helm upgrade` runs it. `SKIP_HOOKS=true` (helm
   `--no-hooks`) suppresses it.
3. Existing clusters have `schema_migrations` seeded so baselines never re-run.

`db/migrations/` is the authoritative schema. Do not add per-service snapshots under
`helm/fangorn/sql/<service>/` — no template applies them. Rewrite SQL is tested in
`packages/tests/migrations/`. `make db-migrate` re-runs the hook locally in an
in-place upgrade, which rolls only the pods the pulled chart renders differently.

MLflow is the exception to dbmate: its `db-upgrade` init container runs MLflow's own
`_initialize_tables` (create-then-migrate via Alembic), not these migrations. On a
shared, persisted slot a newer MLflow can leave an Alembic head this image can't
downgrade, wedging `helm --wait`. Setting `mlops.mlflow.database.resetOnMigrationConflict`
makes the init container drop the MLflow-schema tables (owner-scoped to `mlflow_user`,
lock-bounded by `resetLockTimeout`) on that specific conflict and rebuild. It is
**unconditional data loss for the MLflow store** — enabled only in `clusters/review`;
never set it anywhere the store matters, including `clusters/integ`.
`helm/tests/test_mlflow_schema_reset_guard.py` pins which clusters may set the flag
and runs the rendered script against a faked SQL layer; its docstring names what
only a real PostgreSQL decides (no test covers that in this fork).

## Edge: NLB, DNS, TLS, SSE

`Route53 → NLB (static EIPs) → Envoy proxy (3000/443, ns fangorn-gateway) → services`.
Don't delete a namespace casually — the NLB is destroyed and recreated with it.

- **One declared intent.** `edge:` in the deployment config states where TLS
  terminates (`none`/`nlb`/`envoy`), the hostname if there is one, the certificate
  source, and which network the load balancer faces (`scheme`, plus the
  `privateIps` an internal one is pinned to); `aws/lib/config/edge.ts` derives
  everything else ONCE. Both config entry points (a config file and cdk.json context)
  call that derivation, so they cannot disagree. `EnvironmentConfig.edge` is the shape
  every consumer reads — do not re-derive intent from a spread of fields, and do not
  put an edge property under `network:`, which is what this replaced.
  Operator guide + rotation runbook: `docs/deployment/edge-tls.md`.
- **Every TLS-terminating edge is on 443, hostname or not.** The gateway chart's 443
  listener is gated on `gateway.tlsTermination != none` and NOTHING else. It used to
  also require `gateway.hostname`, so an imported-certificate or bring-your-own-DNS
  environment silently served only `gateway.port`. The chart default is `none`, so
  local k3s needs no TLS values and every AWS deploy must pass the termination point.
- The edge contract is published as ONE SSM parameter, `/fangorn/{env}/gateway/edge`
  (JSON), and rides the deploy env contract as one variable, `FANGORN_EDGE`. It
  replaced five scalars, three of which encoded "unset" as the literal string `"none"`
  because SSM rejects an empty string — and a missed decode put that word into a
  rendered manifest. Do not add a scalar-per-field back; JSON carries empty strings,
  and lists. The load-balancer scheme and its pinned addresses are FIELDS of that
  document, read with `jq` by `helm-deploy-gateway.sh` and `_preflight.sh` — not
  parameters of their own. Only genuinely CloudFormation-produced values (the ACM cert
  ARN, the EIP allocations) stay as their own parameters, and they are omitted when
  absent.
- **Placement is resolved once.** `aws/lib/config/network-placement.ts` answers "which
  subnets", and any stack PLACING a resource reads `networkStack.placement` — never
  `vpc.privateSubnets`, which under an imported VPC is only what `fromVpcAttributes`
  was told and is silently empty when the config omitted the ids (that produced an
  empty ElastiCache subnet group: valid CloudFormation, failed deploy). The placement
  carries subnets only; the scheme it selected them with, and the addresses the load
  balancer takes, belong to the edge.
- CDK creates the EIPs and, for `edge.tls: nlb` only, the ACM cert; EIPs are separate
  resources so they survive EKS rebuilds and can be pre-registered with
  DNS/firewalls. EKS Auto Mode provisions the NLB once the Envoy Service is
  `LoadBalancer`. Under `edge.tls: envoy` there is no ACM certificate at all — the
  proxy presents an operator-created `kubernetes.io/tls` secret and no private key
  reaches AWS. Nothing provisions or rotates that secret by design (cert-manager
  would make gateway TLS depend on an operator reached *through* the gateway;
  External Secrets assumes a secret store an air-gapped target may not have), so the
  platform's job is to fail fast: config resolve/synth, then `check_edge_tls*` in
  `_preflight.sh`, then the chart's `required`.
- external-dns writes Route 53 records from the annotations the gateway chart sets, and
  installs only when the environment has a domain — never locally. Gateway API CRDs are
  applied server-side before the Envoy chart. EKS takes the experimental channel from
  the envoy-gateway chart's own `crds/`. Every other cluster takes the standard channel
  from `gateway-crds-helm` at the same version, because make dev's k3s already holds
  the standard channel and Gateway API's safe-upgrades policy refuses experimental CRDs
  over it (`GATEWAY_API_VERSION` is the release both charts ship).
- SSE routes need `timeout.http.requestTimeout: 0s` in their BackendTrafficPolicy —
  Envoy's default 15s request timeout otherwise kills the stream. Only streaming routes
  in `helm/gateway/templates/backendtrafficpolicy.yaml` are zeroed.
- A server must hold an idle connection longer than Envoy does, or Envoy sends a
  request down a socket the server just closed and the client gets a `503 UC`. The
  entmoot, warden, xylem and UI routes set `connectionIdleTimeout` (300s; the Roots
  routes 120s). The `fangorn` chart appends `--timeout-keep-alive` from
  `global.serverKeepAliveSeconds` to every container whose command is `uvicorn`, and
  sets the standalone UI's Next.js `KEEP_ALIVE_TIMEOUT` from the same value. The
  hot-reload UI (local) keeps Node's default. An `args` list, or a standalone UI
  `env`, that sets either itself fails the render. A uvicorn started from the command
  line ignores the services' own `timeout_keep_alive` settings, which only their
  `main()` reads.
  `helm/tests/test_server_keep_alive.py` checks both sides.

## Tests

These three suites, plus the `lint:migrations`, `migrations:sql`, and
`verify:db-passwordless` CI jobs, are the **only** pre-merge gates for infrastructure
behaviour; a chart or script change lands with the matching suite updated.

- `npm test --workspace=packages/infrastructure/aws` — synthesis, stack deps, cdk-nag
  (AWS Solutions + NIST 800-53), retention, HA
- `uv run pytest packages/infrastructure/helm/tests/` — rendered-manifest invariants
  (features, resource contract, TLS, sizing, PDBs, NetworkPolicies, air-gap)
- `uv run pytest packages/infrastructure/scripts/tests/` — phase selection, config
  resolution, envsubst

`helm/render_invariants.py` holds the deploy-blocking chart invariants (every
HTTPRoute has a backing Service, every image resolves inside the private registry,
every required Secret reference has a name and a creator, no container lists an env
name twice, the edge Service is a LoadBalancer, an EKS overlay that renders
NetworkPolicies declares their enforcement) as pure functions over `helm template` output — asserted by the
helm-tests suite **and** by `check_helm_render` in `_preflight.sh`, so a property that
gates a merge also gates a bring-up. Run it standalone (offline, no cluster): `uv run
python packages/infrastructure/helm/render_invariants.py --env review`; it fails on
missing inputs. `check_helm_render` is what degrades to an **announced** advisory skip
(never a silent pass) when the module or overlay doesn't exist yet or no PyYAML is
reachable.

## Troubleshooting

**`refusing to run a local-only operation: the current cluster is not a local k3s`** —
a local target (`make dev`, `clean`, `clean-all`, `dev-*`, `port-forward`, `restart*`,
`register-*`, `configure-llm-policy`, `db-migrate`, the secret targets) or a `MODE=local`
script ran against a cluster that `scripts/require-local-k3s.sh` did not accept. It
decides from the cluster, never the context name: the server `gitVersion` must carry
`+k3s`, every node's `providerID` must start with `k3s://`, and the API server must be
loopback. The message lists what it saw. Point `KUBECONFIG` at the local k3s; for a k3s on
another host set `FANGORN_ALLOW_REMOTE_K3S=true` (the version and providerID checks still
apply). AWS targets (`TARGET=<env>`, `MODE=aws`) never run this guard.

**Local PostgreSQL not up / db-init cannot connect** — `make dev-infra` (`helm-deploy-data.sh`) waits for
`cluster/fangorn-pg` to be Ready before the fangorn release (whose db-init hook needs it)
installs. Inspect it with `kubectl get cluster -n fangorn-platform` (STATUS and PRIMARY)
and `kubectl describe cluster fangorn-pg -n fangorn-platform`; instance logs are on the
`fangorn-pg-1` pod, operator logs on `deploy/cloudnative-pg` in `fangorn-infrastructure`.
The `kubectl cnpg` plugin (`kubectl cnpg status fangorn-pg -n fangorn-platform`) is
optional. A Cluster CR rejected with `failed calling webhook` means the operator is not
serving yet — rerun `make infrastructure`, which waits for its rollout.

**Local Valkey not up / CROSSSLOT errors** — `make dev-infra` (`helm-deploy-data.sh`) waits for
`valkeycluster/fangorn-valkey` to be Ready (condition `Ready`, reason `ClusterHealthy`).
Inspect it with `kubectl get valkeycluster,valkeynode -n fangorn-platform` and `kubectl
describe valkeycluster fangorn-valkey -n fangorn-platform`; the server runs in pod
`valkey-fangorn-valkey-0-0-0`, the operator in `deploy/valkey-operator`
(`fangorn-infrastructure`). A `CROSSSLOT Keys in request don't hash to the same slot`
error is a client bug, not an infrastructure one: a multi-key command or a transactional
pipeline over keys in different slots. Batch with a non-transactional pipeline of
single-key commands, or put keys that must change atomically in one slot with a
`{hash tag}` — ElastiCache Serverless rejects the same command.

**No traces / otel-collector missing** — `kubectl get opentelemetrycollector otel -n
fangorn-observability` shows the CR (READY, IMAGE); the operator creates
`deployment/otel-collector` from it and logs on `deploy/opentelemetry-operator` in
`fangorn-infrastructure`. A CR rejected with `failed calling webhook`, or a
`helm-deploy-observability.sh` that fails with `does not serve that API`, means the
operator is not installed or not serving — rerun `make infrastructure` (AWS:
`install-operators.sh`, after the mirror). Collector export errors are on `kubectl logs
deploy/otel-collector -n fangorn-observability`.

**Grafana missing / no datasources** — `kubectl get grafana,grafanadatasource -n
fangorn-observability` shows the CR's STAGE/STAGE STATUS and each datasource's sync; the
operator logs on `deploy/grafana-operator` in `fangorn-infrastructure`. A datasource with
NO MATCHING INSTANCES means the Grafana is not ready yet (it retries). A restarted Grafana
has no datasources until the next resync (`grafana.datasourceResyncPeriod`, 1m). The
admin password: `kubectl get secret grafana-admin-credentials -n fangorn-observability -o
jsonpath='{.data.GF_SECURITY_ADMIN_PASSWORD}' | base64 -d`.

**Keycloak not Ready / realm not imported** — `kubectl get keycloak,keycloakrealmimport
-n fangorn-auth` shows both CRs; `kubectl describe` either for its conditions. Keycloak
runs as the operator's StatefulSet pod `fangorn-auth-keycloak-0` (`make logs-keycloak`);
on a first install it retries until `cluster/fangorn-auth-pg` (`kubectl get cluster -n
fangorn-auth`, pod `fangorn-auth-pg-1`) has finished initdb. The realm import runs as the
Job `fangorn` (`kubectl logs -n fangorn-auth job/fangorn`); `Realm 'fangorn' already
exists. Import skipped` is expected on every deploy after the first. Operator logs are on
`deploy/keycloak-operator` in `fangorn-auth`; a Keycloak CR that never gets a status means
the operator is not running — rerun `make infrastructure`.

**KServe InferenceServices not reconciling** — CRD and controller must share a minor
version, and `kserve-runtime-configs` must be installed (v0.17+ split the built-in
ClusterServingRuntimes out of the controller chart). Without it every ISVC reports `No
ClusterServingRuntimes with the name: kserve-sklearnserver`.

**Cognito `redirect_mismatch` on a new env with no domain** — Cognito requires HTTPS
callbacks and the raw NLB endpoint is HTTP. Port-forward `svc/<gateway-svc>` in
`fangorn-gateway` to 3000 (localhost is pre-registered), or add `edge` to the
deployment config and redeploy.

**Serving 3000 but not 443** — the edge resolved to `edge.tls: none`, or the deploy did
not pass `gateway.tlsTermination`. `TARGET=<env> make bootstrap-env-check` prints the
effective shape; the gateway deploy prints it too. Check `/fangorn/{env}/gateway/edge`.

**Every request through the NLB fails but the pod answers directly** — both ends are
terminating. Under `edge.tls: envoy` the load balancer must pass TLS through: remove
the `aws-load-balancer-ssl-*` annotations from that env's gateway values file. The
gateway deploy warns when it sees this combination.

**Storage stack CREATE fails with "fangorn-<env>-eval-history already exists"** —
the eval-history bucket is RETAIN with a fixed name, so it outlives a deleted integ or
prod Storage stack (as prod's data and artifacts buckets do). Adopt it rather than
deleting it: it holds the sweep's trend history. With the failed stack rolled back,
run `cd aws && npx cdk import <env>-Fangorn-Storage` with the same `-c` context
`bootstrap-env` passes, give the existing bucket name when prompted for
`EvalHistoryBucket`, then rerun `make bootstrap-env TARGET=<env>`.

**Gateway not PROGRAMMED** — the controller is not running; check pods and proxy logs in
`fangorn-gateway`. **Wedged teardown** — `cleanup-orphan-crds.sh` sweeps orphan CRDs and
aggregated APIServices and unsticks namespaces.
