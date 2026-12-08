# Infrastructure scripts

Reference for every shell script in this directory.

**One source of truth per deploy step.** Each helm-installable chart has ONE
script that handles both local k3s and AWS, controlled by `MODE=local|aws`.
The Makefile's `make dev-*` targets call the scripts with `MODE=local`;
`deploy-aws.sh` and any CI pipeline call them with `MODE=aws` (the default). To change how
the platform chart deploys — anywhere — edit one file: `helm-deploy-fangorn.sh`.

```
                    helm-deploy-fangorn.sh
                    helm-deploy-gateway.sh        ← one script per chart
                    helm-deploy-observability.sh
                    helm-deploy-auth.sh
                    apply-cluster-config.sh
                       ╱        ╲
                MODE=local    MODE=aws
                   ╱              ╲
       make dev-platform        deploy-aws.sh / CI pipeline
       make dev-gateway
       make dev-observability
```

The exception is `helm-deploy-data.sh` (`make dev-infra`): the `fangorn-data`
chart holds the local PostgreSQL and Valkey CRs, which AWS replaces with Aurora
and ElastiCache, so it is `MODE=local` only and refuses `MODE=aws`.

Mode-specific behavior is gated by `if [[ "$MODE" == "local" ]]`. The Makefile
becomes a thin wrapper that humans read for local-dev recipes.

## Quickstart

```bash
# Brand-new AWS account — end-to-end (~30 min cold)
TARGET=my-region make bootstrap-env-check     # validate prereqs first
TARGET=my-region make bootstrap-env-dry-run   # preview every command (optional)
TARGET=my-region make bootstrap-env           # actual deploy

# Redeploy to an existing env (~5 min)
TARGET=integ make deploy-aws

# Local k3s dev — first time
make setup-env                                # create .env from template
# edit .env to set S3_BUCKET
make refresh-creds SOURCE=<profile>           # resolve, validate and push creds
make dev                                      # bring up the cluster
```

All AWS commands honor the same env-var contract — `TARGET` required;
`AWS_ACCOUNT` auto-resolved from `aws sts`; `AWS_DEFAULT_REGION` required
(no default region). Errors at the right layer with actionable messages.

## Scripts at a glance

### Orchestrators (humans run these)

| Script | What it does |
|---|---|
| `bootstrap-env.sh` | End-to-end new-account bring-up: scaffold → cdk → mirror → push → deploy → register. Phases skippable via `SKIP_*` env vars. |
| `deploy-aws.sh` | Redeploy the platform to an existing env: CDK, then the mirror phase (each image the deploy needs that its ECR lacks), the operators and the charts. It builds no images. Pipeline calls this too. Its operators phase refuses an incomplete ECR mirror (`verify-ecr-mirror.sh`), and the mirror phase mirrors no charts: run `mirror-charts.sh` first when a chart pin moved. |
| `new-env.sh` | Scaffold a new environment — `config/deployments/<TARGET>.yaml`, `clusters/<TARGET>/`, and `helm/gateway/values-<TARGET>.yaml` — `bootstrap-env` does this for you. |

### Deploy primitives (called by orchestrators + pipeline)

| Script | What it does |
|---|---|
| `apply-cluster-config.sh` | `kubectl apply` cluster-level config (namespaces, service accounts, ESO ExternalSecrets) |
| `install-operators.sh` | Installs the operators (Envoy Gateway, cert-manager, KServe, ESO, Flink, Spark, external-dns, metrics-server) with Helm, and the Gateway API CRDs: the experimental channel from the Envoy Gateway chart on EKS, the standard channel from `gateway-crds-helm` elsewhere. `MODE=aws` installs from the environment's ECR, `MODE=local` on any other cluster: `make dev`'s, or one of your own with `--values` naming the files you install the fangorn chart with. Which operators install, and on `MODE=local` the registry (`global.imageRegistry`) and pull secret (`global.imagePullSecrets`), come from those files; see `--help` |
| `helm-deploy-fangorn.sh` | Helm deploy the platform chart. After a successful upgrade it applies `clusters/<spec>/network-policy.yaml` when the overlay has one, so NetworkPolicy enforcement starts against the policies just rendered |
| `materialize-certs.sh` | Create the NPE/CA cert secrets from files declared in a `<target>-certs.yaml` manifest, before helm mounts them (run by `helm-deploy-fangorn.sh`). Immutable + idempotent; `--verify-only` for credential-less redeploys of a provisioned cluster |
| `helm-deploy-gateway.sh` | Helm deploy the gateway chart |
| `helm-deploy-observability.sh` | Helm deploy the observability chart |
| `_omit-otel-collector-cr.sh` | Helm post-renderer that drops the `OpenTelemetryCollector` from a render. `helm-deploy-observability.sh` uses it once, while the release still lists the pre-operator `otel-collector` Service/Deployment, so Helm prunes those before the operator creates its own under the same names |
| `helm-deploy-auth.sh` | Helm deploy the auth chart (in-cluster Keycloak). No-op unless `identity.provider: keycloak` and no external Keycloak is configured |
| `helm-deploy-data.sh` | Helm deploy the local-only `fangorn-data` chart (`make dev-infra`): the CloudNativePG `Cluster` `fangorn-pg` and the `ValkeyCluster` `fangorn-valkey`, images from `operator-versions.env`, then waits for both to be Ready. `MODE=local` only (AWS uses Aurora/ElastiCache); stops if the pre-rename `fangorn-dev` release is still installed (run `make clean-all` once) |
| `keycloak-operator.sh` | `install` / `render` the Keycloak Operator from the upstream `keycloak/keycloak-k8s-resources` manifests at `KEYCLOAK_OPERATOR_VERSION` (`operator-files.manifest`; `OPERATOR_FILES_DIR` for an air-gap bundle). Called by `install-operators.sh`. Teardown is `keycloak_operator_teardown` in `_keycloak-operator-lib.sh` |
| `_keycloak-operator-lib.sh` | Sourced: the Keycloak Operator's namespace, label and CRD names, and `keycloak_operator_teardown` — its CRs while it runs, then its objects by `app.kubernetes.io/name=keycloak-operator`, then its CRDs; nothing downloaded. The one teardown path, shared by `teardown-local.sh` and `helm-destroy.sh` |
| `teardown-local.sh` | `make clean-all` after `make clean`: the kept CNPG Clusters and ValkeyCluster, then every local operator and its CRDs (each operator's CRs while it runs), the PVCs and the namespaces. Refuses anything but a local k3s |
| `discover-endpoint.sh` | Resolve `FANGORN_GATEWAY_URL` (domain, NLB, or `http://localhost:3000` under `FANGORN_GATEWAY_TUNNEL=1`) — emits dotenv on stdout |
| `gateway-tunnel.sh` | **Sourced, not executed.** Port-forwards the Envoy gateway Service to `localhost` through the Kubernetes API, restarts a dropped forward, stops it on shell exit. Env: `GATEWAY_TUNNEL_PORT` (3000), `GATEWAY_TUNNEL_NAMESPACE` (`fangorn-gateway`), `GATEWAY_TUNNEL_LOG`, `GATEWAY_TUNNEL_WAIT_SECONDS` (120). CI review-slot clients use it |
| `register-servers.sh` | Register MCP servers with Xylem post-deploy (laptop or in-cluster) — reads the `fangorn-server-registry` ConfigMap and POSTs each server to Xylem's admin API. Exits non-zero, naming them, when a platform server or `xylem-workspace` isn't registered; a server tagged `external` in `config/components.yaml` only warns |
| `register-servers-job.yaml` | Manifest to run `register-servers.sh` as an in-cluster Job (SA + RBAC + Job). Applied by `make register-servers-job` — see below |
| `register-datasets.sh` | Register datasets from `DATASETS_FILE` into the workspace each entry names (or `WORKSPACE_ID`); creates no workspaces, and is a no-op without a file |
| `configure-llm-policy.sh` | Store the platform LLM routing policy (idempotent), trigger model discovery, then **verify the primary** is invocable + tool-capable and selectable — failing the deploy if not, so a non-routable environment surfaces here rather than at first execution. Declares the caller's personal workspace (provisioned via `POST /api/v1/workspaces/personal`) for the admin call. `SKIP_VERIFY` skips the check (defaults on in local mode, which often lacks Bedrock); `SKIP_REGISTER` skips the whole step from `deploy-aws.sh` |
| `lint-component-enabled.sh` | CI lint: detect drift between the fangorn and gateway charts' copies of `componentEnabled`, `componentExternal` and `featureEnabled` |
| `verify-db-passwordless.sh` | Post-deploy check under IAM database auth: fails if any stored per-service (`fangorn-<env>-db-<user>`) password logs in (cluster endpoint or RDS Proxy) — the master user has no password (IAM master-user authentication); the `rds_iam` membership check covers it — if any login role is not an `rds_iam` member, or if a database credential Secret/ExternalSecret exists. Run by the `verify:db-passwordless` CI job; "not applicable" under password auth |
| `db_password_scan.py` | The in-cluster half of `verify-db-passwordless.sh`: runs in a pod (credentials arrive on stdin) and performs the login attempts and role-catalogue check |
| `verify-network-policy-enforcement.sh` | Post-deploy check run by `helm-deploy-fangorn.sh` on AWS: fails if a NetworkPolicy in `fangorn-platform` or `fangorn-mlops` has no PolicyEndpoint, the object the VPC CNI's controller writes for each policy it enforces. Warns, and passes, on a cluster that does not switch the controller on. Wait: `FANGORN_POLICY_ENDPOINT_WAIT_SECONDS` (default 120) |
| `collect-pod-logs.sh` | Save the logs of each pod whose `app.kubernetes.io/component` label matches the given values or globs to `<out_dir>/<component>/<pod>.log` (plus `<pod>.previous.log` after a restart). Run by the `.review-verify` after_script when a verify leg fails, so entmoot (API + worker), xylem and every roots connector's logs are published as a job artifact. `LOG_SINCE` bounds the current run's window (`<pod>.previous.log` holds the whole crashed run), `LOG_TAIL` the lines per container; never exits non-zero |

### Image / chart movement

| Script | What it does |
|---|---|
| `mirror-charts.sh` | Pull upstream Helm charts → push to per-env ECR |
| `mirror-base-images.sh` | Pull upstream container images → push to per-env ECR; an image with a `../docker/third-party/<name>/Dockerfile` is built (or, in CI, copied from the pipeline's build) and pushed instead |
| `build-third-party-images.sh` | Build the patched third-party images into the local docker daemon under the upstream references they replace, and print those references (`make build-third-party`) |
| `verify-ecr-mirror.sh` | Read-only check that every manifest chart (`fangorn-<env>-helm/<name>:<version>`, a `+` in the version stored as `_`) and image (`fangorn-<env>/<ecr_repo>:<tag>`) is in the per-env ECR. `install-operators.sh` runs it first on `MODE=aws` (so both `deploy-aws.sh` and the CI operator jobs do); on a miss it exits non-zero listing every missing item and the mirror command. Rows of a subsystem the `features` profile turns off are not checked (the install skips them). Skips on `MODE=local` |
| `import-k3s-image.sh` | `make build`'s import of a built image into the local k3s node (gated by `IMPORT_TO_K3S`). Reads the node's container runtime: a `docker://` node already sees Docker's images, so it skips with a message; a `containerd://` node gets `docker save \| k3s ctr images import -`, and a failed import fails the build. An undeterminable runtime fails closed |
| `dev-push.sh` | Build + push first-party images (fangorn-python, fangorn-ui, …) to ECR |
| `_manifest-lib.sh` | Sourced loader for the shared image/chart manifests (see below) |
| `_features-lib.sh` | Sourced reader for the deployment profile: the `features` map and the switches beside it, merged from the caller's `FEATURES_FILES` as Helm merges values files. `cluster_values_files` lists a cluster's files in Helm's order (`../config/components.yaml`, then `clusters/<spec>/global.yaml` and `values.yaml`), and `features_values_files` puts the chart's own `values.yaml` under them to fill `FEATURES_FILES`. Also provides `features_block`, `feature_enabled`, `values_get` / `values_bool` / `values_string`, `artifact_in_profile` and `artifact_runs` (whether a deploy runs an image or chart: its feature, and for Flink and Spark the chart's switch), shared by `bundle.sh`, `install-operators.sh`, `deploy-aws.sh` and `helm-deploy-gateway.sh` so a bundle, its operators and the routes in front of them cannot disagree |
| `_build-sources-lib.sh` | Sourced `load_source_args` — the `--build-arg` list from `build-sources-args.sh`, shared by `bundle.sh` and `dev-push.sh` |
| `_ecr-lib.sh` | Sourced `resolve_aws_partition` / `resolve_ecr_domain` — the one region → partition → ECR DNS suffix table — and the repository names every deploy script uses: `fangorn_image_prefix`, `fangorn_third_party_repo`, `fangorn_first_party_image`, `fangorn_chart_repo`, `fangorn_chart_repository` and `fangorn_chart_repository_for_prefix`. Also `unmirrored_images`, the ECR check of `deploy-aws.sh`'s mirror phase. The CI image builds and the CDK ECR stack, not being bash, build the same names themselves. `install.sh` ships alone in a bundle and carries an identical copy (held by `tests/test_standalone_ecr_scripts.py`) |
| `_diagnose-lib.sh` | Sourced failed-deploy diagnostics: `not_ready_pods` / `describe_not_ready_pods` select pods by READY count (a STATUS or phase filter misses Running-but-not-Ready and CrashLoopBackOff), shared by the `helm-deploy-*.sh` scripts and `install-operators.sh` |
| `_admin-lib.sh` | Sourced admin-API helpers: `resolve_cognito_client_secret` (env → legacy secret → ESO `fangorn-auth-secrets` → `describe-user-pool-client`) and `wait_for_health` (10 s per probe, stops on a DNS failure), used by `register-datasets.sh` and `configure-llm-policy.sh`. `register-servers.sh` ships as a single-file ConfigMap and carries an identical copy (held by `tests/test_admin_lib.py`) |
| `_deploy-common.sh` | Sourced by every deploy script: resolves `TARGET`/`CLUSTER_SPEC`/`MODE`, the deployment config, and the AWS account/region/partition contract; `deployed_image_tag` is the one python/ui image tag rule (`helm-deploy-fangorn.sh` and the `deploy-aws.sh` banner) |

The inventory of upstream images and charts lives in two manifest files —
`../operator-images.manifest` and `../operator-charts.manifest` — the single
source of truth consumed by `mirror-base-images.sh`, `mirror-charts.sh`,
`verify-ecr-mirror.sh`, `bundle.sh`, and CDK's `ecr-stack.ts` (which creates the
ECR repos). To add a new upstream image or chart: add its version to
`../operator-versions.env`, add one line to the matching manifest, and redeploy
the ECR stack. Nothing else to update — every consumer loops over the manifest.
An image Fangorn patches for CVEs also has a Dockerfile in
`../docker/third-party/<name>/`; the manifest's header and CONTRIBUTING.md
("Security scan") say how it is built.

### Registering MCP servers (and adding a connector)

Registration tells Xylem which MCP servers exist so agents can invoke their
tools. It reads the `fangorn-server-registry` ConfigMap (built by the fangorn
chart) and POSTs each server to Xylem's admin API.

Two ways to run it:

- **`make register-servers`** — runs the script from your shell. Fine for a
  local cluster with the bundled Keycloak (`admin`/`admin`, `fangorn-api-secret`).
- **`make register-servers-job`** — runs the script as an **in-cluster Job**.
  Use this when auth is an **externally managed Keycloak**: from a laptop the
  script can neither reach the internal Keycloak/Xylem service DNS nor read the
  realm's client secret. In-cluster the Job injects the `fangorn-api` service
  client's secret as `KEYCLOAK_CLIENT_SECRET` from `fangorn-auth-secrets` (key
  `COGNITO_MACHINE_CLIENT_SECRET`, shared by both auth providers;
  `COGNITO_CLIENT_SECRET` is the separate UI login client). The default grant is
  `password` (works on the bundled realm and any existing cluster); set
  `REGISTER_JOB_GRANT_TYPE=client_credentials` for an external realm whose
  `fangorn-api` service account carries the admin role — granted by the
  `service-account-fangorn-api` entry in `users[]` (`serviceAccountClientId:
  fangorn-api`, `realmRoles: [admin]`) in `helm/auth`'s `realm-import.yaml`.
  The realm import ignores an already-existing realm, so an already-deployed
  cluster needs a one-time `kcadm.sh add-roles --uusername
  service-account-fangorn-api --rolename admin`. On an ECR-only or air-gapped
  cluster the default `alpine/kubectl` image (Fangorn's build, with bash and jq;
  a local k3s gets it from `make build-third-party`) won't pull — set
  `REGISTER_JOB_IMAGE` to the mirrored ref, and `REGISTER_JOB_PULL_SECRETS` to the Job pod's
  `imagePullSecrets` when that registry needs one (for example
  `REGISTER_JOB_PULL_SECRETS='[{"name":"registry-pull"}]'`). The Job publishes `register-servers.sh` as a ConfigMap
  from its single source, never duplicated.

**Adding a new connector**: add the server to the chart's server list, (re)deploy,
and run one of the registration commands above. Its registry entry in the chart
(`configmaps.yaml`) carries the `tool_group` discriminator that decides SDK
visibility — `data-layers` for a data source surfaced in `data.sources`. See
`packages/roots/AGENTS.md` for the authoring details.

### Airgap installer flow

| Script | What it does |
|---|---|
| `bundle.sh` | Build tarball bundles (images + operators + charts) on a connected machine |
| `rebuild-from-bundle.sh` | Rebuild a prod image with changed source, offline, on the shipped one (`docker/<image>/Dockerfile.overlay`); refuses inside the build what needs the full build |
| `rebuild-stamp.sh` | Print a prod image's rebuild stamp, the hash its `fangorn.rebuild-stamp` label carries, or with `--inputs` what it covers; for `third-party/<name>`, the hash of a third-party rebuild's inputs, or with `--ship-tag` the tag it ships under |
| `install.sh` | Load tarball bundles into the airgap ECR, into any OCI registry named with `--registry` (a non-ECR registry gets no aws calls), or into local k3s |
| `setup.sh` | Spin up a dev container on an airgap EC2 |
| `fetch-build-inputs.sh` | Download the DuckDB extensions the python images COPY, so the python and ui builds download nothing themselves |
| `build-sources-args.sh` | Turn `packages/infrastructure/docker/build-sources.local.env` into `--build-arg`s for the image builds |

### Other

| Script | What it does |
|---|---|
| `helm-destroy.sh` | Tear a review environment back down to bare EKS (see the danger note in [Verification and teardown](../../../docs/deployment/verification-and-teardown.md)) |
| `cleanup-orphan-crds.sh` | Sweep orphan operator CRDs and aggregated APIServices, then unstick namespaces a wedged teardown left behind |
| `resolve-aws-creds.sh` | The single source of truth for resolving AWS credentials (a CLI profile, `.env` or the EC2 instance role) |
| `push-aws-credentials.sh` | Writes them into the `aws-credentials` secret for `make aws-secret` and `make refresh-creds` (see [AWS credentials on an EC2 host](../../../docs/deployment/local-development.md#aws-credentials-on-an-ec2-host)) |
| `port-forward.sh` | Local k3s port-forwards for postgres / keycloak (`start` runs `require-local-k3s.sh` first) |
| `require-local-k3s.sh` | Local-only guard: exits non-zero unless the current cluster is a local k3s (`+k3s` server version, every node `k3s://`, loopback API server; `FANGORN_ALLOW_REMOTE_K3S=true` allows a remote k3s). Run by `make k8s-check`, by `_deploy-common.sh` when `MODE=local`, and by the register/LLM-policy scripts on their localhost fallback |
| `version.sh` | Derive version from git tags |
| `ssm-helpers.sh` | Sourced helpers for SSM Parameter Store reads |
| `resolve-machine-client-secret.sh` | Sourced: resolves the Cognito machine-client secret into `COGNITO_CLIENT_SECRET` for the deploy jobs that call a Fangorn admin API |
| `sync-derived-versions.py` | Sync derived versions across files |
| `_deploy-common.sh` | Sourced setup: validates env-var contract (with `MODE=local` it first runs `require-local-k3s.sh`; `MODE=aws` never does), exports `INFRA_DIR`, sources `operator-versions.env` |
| `_preflight.sh` | Sourced `preflight_check` — the checks every AWS deploy script runs first; `check_helm_render` runs `helm/render_invariants.py` offline (the same chart invariants the helm-tests suite asserts — see `../AGENTS.md`) |

## Standard env-var contract

Every deploy script honors the same env vars:

| Variable | Required | Default | Purpose |
|---|---|---|---|
| `TARGET` | Yes | — | Environment name (review1, integ, my-region, ...) |
| `AWS_ACCOUNT` | Auto | from `aws sts get-caller-identity` | AWS account ID |
| `AWS_DEFAULT_REGION` | Yes | — | AWS region (no default region) |
| `AWS_REGION` | Image/chart movement + airgap only | — | Region for `mirror-charts.sh`, `mirror-base-images.sh`, `verify-ecr-mirror.sh` (falls back to `AWS_DEFAULT_REGION`), `dev-push.sh`, `setup.sh`, `install.sh` (ECR path) — a distinct name from `AWS_DEFAULT_REGION`. `bootstrap-env.sh` sets it from `AWS_DEFAULT_REGION` for the orchestrated path. |
| `AWS_PROFILE` | No | (unset) | AWS SSO profile. Leave unset in CI — vended creds use the default profile. Humans set explicitly (e.g. `AWS_PROFILE=integ`). |
| `AWS_PARTITION` | No | derived from region (`aws`, `aws-us-gov`, `aws-iso`, `aws-iso-b`, `aws-cn`) | ARN partition, substituted into `clusters/<env>/` IAM role ARNs |
| `ECR_DOMAIN` | No | derived from partition (`amazonaws.com`, `c2s.ic.gov`, ...) | ECR DNS suffix |
| `ECR_REGISTRY` | No | `<acct>.dkr.ecr.<region>.<ECR_DOMAIN>` | Full registry hostname; set to override entirely. For `install.sh`, a host that is not ECR turns off every aws call, as `--registry` does |
| `CLUSTER_SPEC` | No | `$TARGET` if `clusters/$TARGET/` exists, else `review` | Subdir under `clusters/` for overlays |
| `CONTENT_HASH_PYTHON` | helm-deploy-fangorn | `latest` | Image tag for fangorn-python |
| `CONTENT_HASH_UI` | helm-deploy-fangorn | `latest` | Image tag for fangorn-ui |
| `CONTENT_HASH_FLINK` | helm-deploy-fangorn | (skipped) | Image tag for fangorn-flink |
| `CONTENT_HASH_SPARK` | helm-deploy-fangorn | (skipped) | Image tag for fangorn-spark |
| `PYTHON_IMAGE_TAG` / `UI_IMAGE_TAG` | helm-deploy-fangorn | (the content-hash tag) | fangorn-python / fangorn-ui tag used as given, with no `ctx-` prefix, such as an image `rebuild-from-bundle.sh` built; the predictor keeps its tag |
| `FANGORN_CERTS_MANIFEST` | helm-deploy-fangorn | `config/deployments/<TARGET>-certs.yaml`, then `<CLUSTER_SPEC>-certs.yaml` | Certs manifest for `materialize-certs.sh`; set to override the path |
| `FANGORN_CERTS_DIR` | helm-deploy-fangorn | `<manifest dir>/certs` | Directory holding the git-ignored PEM files the manifest names; absent → the declared secrets are verified (`--verify-only`), not materialized |
| `FANGORN_ALLOW_REMOTE_K3S` | `MODE=local` only | (unset) | `true` lets the local-only guard accept a k3s whose API server is not loopback; the `+k3s` version and `k3s://` providerID checks still apply |

`deploy-aws.sh` extras:

| Variable | Default | Purpose |
|---|---|---|
| `SKIP_CDK` | false | Skip `cdk deploy` (CDK already applied) |
| `SKIP_MIRROR` | false | Skip the mirror phase. `bootstrap-env.sh` passes its own `SKIP_MIRROR` here |
| `BUILD_SOURCES` | `packages/infrastructure/docker/build-sources.local.env` | Package-source file. Its `NPM_REGISTRY` and the CAs in `packages/infrastructure/docker/ca/` reach the cdk phase's `npm ci`, as they reach the image builds |
| `SKIP_OPERATORS` | false | Skip operator install |
| `SKIP_OBSERVABILITY` | false | Skip observability deploy |
| `SKIP_HOOKS` | false | Run helm with `--no-hooks` — chart hooks (the db-init pre-upgrade Job) don't fire |
| `ONLY` | (unset) | Comma-separated phase list: `cdk,kubeconfig,infra,mirror,operators,platform-config,auth,fangorn,observability,gateway,endpoint,llm-policy` |

**Deploy order: gateway after Warden.** The Grafana SecurityPolicy points at
Warden's `/api/v1/ext-authz/platform-admin` path; an older Warden serves that path
as a plain membership check, so the admin gate **fails open (200 for any workspace
member) rather than erroring**. The default phase order (`fangorn` →
`observability` → `gateway`) is safe; `ONLY=gateway` against an un-upgraded
platform, or a platform rollback that leaves the new gateway, is not. Verify with
`curl -s -o /dev/null -w '%{http_code}' <url>/grafana/api/health` as a
non-admin member — expect `403`, not `200`.

## Known issue: Cognito OAuth requires HTTPS

After `bootstrap-env` completes on a new account **without a custom domain**,
the UI will fail to load with a Cognito `redirect_mismatch` error. This
happens because Cognito requires HTTPS for OAuth callback URLs, but the NLB
endpoint is plain HTTP (`http://<nlb-hostname>:3000`).

**Quick workaround — port-forward (works immediately):**

```bash
# Find the gateway service name
kubectl get svc -n fangorn-gateway

# Port-forward (localhost is pre-registered in Cognito callbacks)
kubectl port-forward -n fangorn-gateway svc/<gateway-svc-name> 3000:3000
# Open http://localhost:3000
```

**Proper fix — declare the edge in the deployment config:**

For an environment with a `config/deployments/<env>.yaml`, TLS, the hostname, and
the certificate are declared in one `edge:` block in that file (not `cdk.json`).
See `docs/deployment/edge-tls.md` for every shape; the common one is the load
balancer terminating with a certificate issued for you:

1. Register or delegate a domain (e.g. `my-env.example.com`).
2. In `config/deployments/<env>.yaml`, add an `edge:` block — `tls: nlb` with a
   `hostname` and either a `hostedZoneId` (to have an ACM cert issued + DNS
   managed here) or a `certificateArn` (to bring your own, with external DNS):
   ```yaml
   edge:
     tls: nlb
     hostname: my-env.example.com
     hostedZoneId: Z0XXXXXXXXX   # or drop it and set certificateArn for a BYO cert
   ```
3. Re-run `TARGET=<env> make deploy-aws`. The generated CDK context + env-contract
   drive the ACM cert, where TLS terminates, external-dns, and the
   `https://my-env.example.com` callback URL — the hostname has one source
   (`edge.hostname` → `FANGORN_DOMAIN_NAME`), consumed by discovery, the gateway,
   and the UI alike.

(Environments that predate the deployment config — integ/review/prod — still carry
`domainName` in `cdk.json`; that remains the fallback source.)

Until a domain is configured, use port-forward for local testing.

## What these scripts intentionally don't do

These scripts are deploy transactions, not control loops. They run, exit, and
report success or failure. They do NOT:

- Run as a daemon
- Auto-retry on the cluster between executions
- Watch ECR for new image versions
- Reconcile drift after a manual `kubectl edit`
- Reapply on a schedule

Those are the job of a GitOps controller, deliberately out of scope here. The
discipline is to keep these scripts small, deterministic, and re-runnable, not
to grow them into a controller.

## Pipeline integration

A CI pipeline should call these scripts rather than inline their bash, so a
pipeline job and a hand run do the same thing.

To debug a failing pipeline job, run the same script locally with the same
`TARGET`. Behavior matches.

## Adding a new deploy step

1. Write a new script in this directory following the pattern:
   - `set -euo pipefail`
   - Header docstring with usage, required env vars
   - Source `ssm-helpers.sh` if you need SSM reads
   - Print a clear banner before doing work
   - Dump diagnostics on failure (pods, events) before exiting non-zero
2. Add an entry to the table at the top of this README
3. Update `deploy-aws.sh` if the step belongs in the orchestrator
4. Have the corresponding pipeline template call your script via
   `bash packages/infrastructure/scripts/your-script.sh`

Keep scripts small and single-purpose. If a script grows past ~250 lines,
consider splitting it.
