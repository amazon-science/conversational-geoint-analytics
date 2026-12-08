# Configuration reference — the deployment config

Every field of the deployment config, its default, and what it does. The
authoritative source is the schema in
`packages/infrastructure/aws/lib/config/deployment-config.ts` and the annotated
`packages/infrastructure/config/deployments/template.yaml`; this page is the flat
reference. Paths below are relative to `packages/infrastructure/`.

Resolution order is **profile → environment tier → your overrides**: you set
only what differs. Sizing you omit is inherited from the tier (derived from the
environment name — `prod`/`integ` get larger defaults). A value the tooling can
discover (account, region, partition) can be omitted entirely.

## Top level

| Field | Default | Notes |
|---|---|---|
| `environment` | *(required)* | Must match the `clusters/<env>/` directory name; prefixes every AWS resource. |
| `tier` | derived | `dev`, `integ` or `prod`: sizing and durability (Multi-AZ, storage, backup and log retention, the Serverless v2 floor) and the IAM database auth default. Omitted, it comes from the name: `integ` and `prod` are their own tiers, any other name is `dev`. Set it to run an environment at another tier under its own name. |
| `profile` | `managed-aws` | `managed-aws` (AWS managed services) or `self-contained` (portable; not yet fully usable). |
| `account` | discovered | From `aws sts get-caller-identity` if omitted. |
| `region` | discovered | From `AWS_DEFAULT_REGION`/`AWS_REGION` if omitted. |
| `partition` | derived | From the region (`aws`, `aws-us-gov`, `aws-iso`, `aws-iso-b`). Override only for a partition the mapping does not know. |

## `edge`

Hostname, TLS, DNS, and where the load balancer sits — one block. `tls` is the
only decision; everything else is what that choice needs, and every other property
of the edge (the port, whether an ACM certificate is created, whether external-dns
runs) is derived from it. Full guide and the certificate rotation runbook:
[Edge TLS](edge-tls.md).

| Field | Default | Notes |
|---|---|---|
| `tls` | derived | Where TLS terminates: `none` (plain HTTP on port 3000 — local and review), `nlb` (the load balancer holds an ACM certificate and forwards HTTP; port 443), `envoy` (the load balancer passes TLS through and the proxy presents an in-cluster secret, so no private key reaches AWS; port 443). Derived: a `tlsSecretName` → `envoy`, a `certificateArn` or `hostedZoneId` → `nlb`, neither → `none`. |
| `hostname` | `""` | The host to serve. **Optional for every shape** — a TLS-terminating edge does not need a hostname. Also the source of the UI's auth callback and CORS origins. |
| `hostedZoneId` | `""` | Route 53 zone. Its presence lets a certificate be issued and DNS-validated here, and lets external-dns write records. |
| `dns` | derived | `route53` (external-dns writes records; needs `hostedZoneId` and `hostname`) or `external` (you manage DNS). Derived from whether a zone is set. |
| `certificateArn` | `""` | An ACM certificate you already have (imported, or private-CA-issued), used as-is with no ACM issuance. `nlb` only. |
| `tlsSecretName` | `""` | Name of the in-cluster `kubernetes.io/tls` secret (cert + key) the Envoy proxy presents, in the `fangorn-gateway` namespace. Required with `tls: envoy`, rejected otherwise. You create and rotate the secret; the config only names it. |
| `tlsPolicy` | `""` | Load balancer TLS policy name; empty = AWS default. `nlb` only. |
| `scheme` | `internet-facing` | Which network the load balancer faces. `internet-facing` places it in `network.publicSubnetIds` and allocates one Elastic IP per subnet. `internal` places it in `network.privateSubnetIds`, reachable only from inside the network — there is no public address to allocate. |
| `privateIps` | `[]` | Private IPv4 addresses an `internal` load balancer's interfaces take, one per private subnet, in the same order. These are the static addresses to pre-register with a firewall — the internal counterpart of the Elastic IPs. Empty = the load balancer picks its own (which works, but they change on rebuild). Rejected with `scheme: internet-facing`. Nothing reserves them, so the edge subnets must be dedicated to the load balancer; for an imported VPC preflight proves each address is still claimable before every deploy. A created VPC's subnets don't exist until deploy, so only the count-per-zone rule is checked at synth. |
| `sourceRanges` | `[]` | CIDR blocks allowed to reach the load balancer, rendered to the Service's `loadBalancerSourceRanges`. Empty = no restriction (the chart omits the field). This is the edge ACL, and it lives here rather than in a Helm values file or being inferred from the partition — neither the network you deploy into nor another environment's file decides who may reach your load balancer. An isolated-partition deployment whose own network boundary is the only gate declares nothing here (or `0.0.0.0/0`); one that wants a narrower gate lists the CIDRs. Malformed entries are refused at the config boundary. |

An incoherent combination is rejected at resolve time and at CDK synth, naming the
field to change — never at Helm render or mid-deploy. `TARGET=<env> make
bootstrap-env-check` re-checks it against the target and reports the effective
shape.

The pre-`edge` `domain:` and `certificate:` blocks are **refused** with the
replacement printed, rather than silently ignored: a config still carrying
`domain.name` would otherwise resolve to a no-TLS edge and serve plain HTTP on a
name you expected to be HTTPS.

## `network`

| Field | Default | Notes |
|---|---|---|
| `mode` | `create` | `create` (build a VPC) or `import` (use an existing one). |
| `vpcId` | `""` | Required when `mode: import`. |
| `privateSubnetIds` / `publicSubnetIds` | `[]` | Required when `mode: import`. Must carry LB-discovery tags and have outbound routing. |
| `cidr` | `10.0.0.0/16` | The VPC's CIDR. Created: the range the stack builds. Imported: one of the VPC's own CIDR blocks, since the database proxy and cache admit pods from it; preflight fails when the imported VPC does not hold it. |
| `azCount` | `3` | Created-VPC AZ count (min 2). |
| `natGateways` | tier default | 1 for dev/integ, 3 for prod. Override to pin. |
| `createVpcEndpoints` | `true` | The 11 interface + 2 gateway endpoints. Set `false` where the VPC already routes privately or endpoint creation is forbidden. |
| `publicApiEndpoint` | tier default | Whether the EKS API server is reachable from the internet. Defaults to `true` only for a created VPC below prod; an imported VPC or the prod tier gets a private endpoint. An explicit value always wins. |

## `deployment`

Deploy-time IAM and synthesis constraints, for accounts that restrict what CDK may
do. All optional.

| Field | Default | Notes |
|---|---|---|
| `synthesizer` | `default` | `default` uses CDK's bootstrap execution roles. `cli-credentials` deploys with the caller's own credentials and assumes no bootstrap roles — required where those roles don't exist or may not be assumed. |
| `iamNamePrefix` | `""` | Prefix applied to every IAM role, policy and instance-profile name. Empty = no prefix. |
| `iamPermissionsBoundaryArn` | `""` | Permissions boundary attached to every IAM role the deploy creates. Empty = none. |

## `database`

| Field | Default | Notes |
|---|---|---|
| `mode` | `aurora-serverless` | `aurora-serverless`, `aurora-provisioned`, or `in-cluster` (not yet implemented). |
| `proxyEnabled` | `true` | When `false`, no RDS Proxy; services connect to the cluster endpoint and TLS is enforced at the engine. |
| `iamAuth` | tier default | On for integ/review, off for dev/prod; requires `proxyEnabled`. Turning it on removes database passwords entirely: every DSN (services, the Iceberg catalog, MLflow) is passwordless and its client mints a per-connection IAM token, the proxy authenticates to Aurora with IAM too (`defaultAuthScheme: IAM_AUTH`, no secrets in its auth list), and the Postgres login roles are `rds_iam` members with no password. The master user has no password either: the cluster uses IAM master-user authentication (`MasterUserAuthenticationType=iam-db-auth`). See `packages/infrastructure/AGENTS.md` → Secrets. |
| `instanceClass` | `db.r6g.large` | Provisioned-Aurora instance class (`mode: aurora-provisioned`). |
| `minCapacity` / `maxCapacity` | tier default | Serverless v2 ACU bounds (`mode: aurora-serverless`). |

## `cache`

| Field | Default | Notes |
|---|---|---|
| `mode` | `serverless` | `serverless`, `node-based`, or `in-cluster` (not yet implemented). |
| `nodeType` | `cache.t4g.medium` | Node-based instance type (`mode: node-based`). |
| `nodeCount` | `2` | Node-based replica count; >1 enables multi-AZ + failover. |

## `identity`

| Field | Default | Notes |
|---|---|---|
| `provider` | `cognito` | `cognito` creates a Cognito user pool. `keycloak` creates none, and points the platform at a Keycloak instance you run — the choice for a region without Cognito. |
| `keycloak.url` | `""` | Base URL of the Keycloak instance (e.g. `https://keycloak.example.com`). **Required when `provider: keycloak`** — a config that selects keycloak without it is refused before any resource is created. |
| `keycloak.realm` | `fangorn` | Keycloak realm. |
| `keycloak.clientId` | `fangorn-ui` | OIDC client id the UI uses. |
| `clusterAdminRoles` | `["Admin"]` | IAM role names (or full ARNs) granted EKS cluster-admin for human operators. A bare name resolves in the deploying account; an ARN is used verbatim, which also covers a cross-account principal. Add the role your deploying host actually assumes — an EC2 instance role is typically `Admin_EC2`, and a host missing from this list cannot reach the cluster it just deployed (`kubectl`: "the server has asked for the client to provide credentials"). |

The Keycloak **client secret is not configured here.** The auth stack creates a
Secrets Manager secret named `fangorn-<env>-keycloak-client-secret`; set its
value once after the first deploy, so no credential lands in a config file:

```bash
aws secretsmanager put-secret-value \
  --secret-id fangorn-<env>-keycloak-client-secret \
  --secret-string '<the client secret from Keycloak>'
```

## `ai`

| Field | Default | Notes |
|---|---|---|
| `modelId` | `us.anthropic.claude-sonnet-5-5` | A `us.`-prefixed id is a cross-region inference profile; use the unprefixed id for a single region. |
| `bedrockRegionScope` | `all-regions` | `all-regions` or `single-region` (scope the Bedrock IAM grant). |

## `connectors`

| Field | Default | Notes |
|---|---|---|
| `externalDataEnabled` | `true` | `false` drops every connector tagged `external` in `components.yaml` — the no-egress posture. |

## `storage`

| Field | Default | Notes |
|---|---|---|
| `scopedCredentials` | `false` | Read workspace data on the `workspace-reader` role (assumed per workspace with session tags, S3 read on that workspace's keys only) instead of the platform role. Passed to xylem and the roots servers as `FANGORN_STORAGE_SCOPED_CREDENTIALS`. With `true`, every read of workspace data (DuckDB queries, Parquet and document GETs, Iceberg scans) signs with the workspace's session, and a service fails to start if the role ARN is missing. Raw SQL in `RunSQLQuery` can still recover the pod role until DuckDB moves to its own credential-free worker. |

## `trust`

| Field | Default | Notes |
|---|---|---|
| `caBundleSecretName` | `""` | Name of a k8s secret (key `ca.pem`) holding the region's private CA. When set, the CA is mounted into every pod and `SSL_CERT_FILE`/`REQUESTS_CA_BUNDLE`/`AWS_CA_BUNDLE`/`NODE_EXTRA_CA_CERTS` point at it. For a private-CA / isolated-partition region; empty = the image's default trust store. Declare it in the certs manifest (`config/deployments/<spec>-certs.yaml`, materialized immutably each deploy) rather than a hand-made `kubectl create secret` — see [bring-your-own-connector.md](bring-your-own-connector.md). |

## Chart values with no deployment-config field

The settings below are Helm values, not deployment-config fields.

### Pod settings for every workload

Four values apply to every pod Fangorn deploys. Each takes the plain
Kubernetes shape and is passed through unchanged.

| Value | Shape | Applied to |
|---|---|---|
| `global.imagePullSecrets` | list of `{name: <secret>}` | every pod |
| `global.extraEnv` | list of `EnvVar` | every container, after the chart's own variables |
| `global.extraVolumes` | list of `Volume` | every pod |
| `global.extraVolumeMounts` | list of `VolumeMount` | every container |

Every chart reads them from the same `global:` block, so put them in one file
and pass it with `-f` to each chart you install: the `global:` block every
chart shares. The deploy scripts read it from `clusters/<env>/global.yaml`,
which is optional: every `helm-deploy-*.sh` script, `helm-deploy-data.sh`
(`make dev-infra`, the local `fangorn-data` chart) included, passes it when it
exists.

The file can also hold what every chart and the operator install must agree on,
such as `features` and `connectors`. Everything that reads those reads it in
Helm's order, after `config/components.yaml` and before the chart's own values:
the charts, `install-operators.sh`, `bundle.sh --env` and the integration
suite (`cluster_values_files` in `scripts/_features-lib.sh`).

The same file can carry the registry values in
[own-cluster.md](own-cluster.md), but those are
for a direct `helm` install: the EKS deploy scripts `--set` their own registry
and repositories over them.

In the `fangorn` chart, "every" covers the Deployments, the db-init hook Job, the CronJobs, the Roots servers and the init containers.
The Spark compaction driver and executor get all four through a Spark pod
template, because the Spark operator runs without its webhook and would ignore
the CRD's own env and volume fields. Spark adds its own variables after the
template's, so in those two containers the extra env comes first. The
chart-owned ServiceAccounts carry the pull secrets too. All four default to
`[]`, and an empty list adds nothing to any pod.

Most of the `auth`, `observability` and `fangorn-data` workloads are run by
operators, so the four values go on each custom resource's own pod fields,
which the operator copies onto the pods it creates:

| Workload (CR) | Pull secrets | Extra env | Extra volumes and mounts |
|---|---|---|---|
| Keycloak (`Keycloak`) | `spec.imagePullSecrets` | `spec.env` (`name`/`value` only, no `valueFrom`) | `spec.unsupported.podTemplate`, on the `keycloak` container |
| Keycloak's and the local platform PostgreSQL (CloudNativePG `Cluster`) | `spec.imagePullSecrets` | `spec.env` (auth only) | not applied: the `Cluster` has no field for arbitrary volumes |
| Local Valkey (`ValkeyCluster`) | `spec.imagePullSecrets` | not applied | not applied: no pod volumes field |
| Grafana (`Grafana`) | `spec.deployment` pod template | the `grafana` container | the pod template |
| Fluent Bit (`FluentBit`) | `spec.imagePullSecrets` | `spec.envVars` | `spec.volumes` / `spec.volumesMounts` |
| OTel / ADOT collector (`OpenTelemetryCollector`) | `spec.imagePullSecrets` | `spec.env` (local track only) | `spec.volumes` / `spec.volumeMounts` (local track only) |

Tempo and the canary are plain Deployments and CronJobs and take all four. The
operators' own Deployments are not covered here (see the operator install).
Four places take less:

- db-init's `db-iam-bootstrap` container takes no extra env or mounts. Under
  IAM database auth it mints the master user's RDS token with the db-init
  role, and a site's AWS config would replace that identity. Its pod still
  takes the pull secrets and volumes.
- On the AWS track, the ADOT collector (the `otel` CR) takes only the pull secrets. Its
  image is built `FROM scratch`, with no shell to run a credential helper, so
  it keeps its Pod Identity role.
- CloudNativePG and Valkey pods take no extra volumes or mounts, and Valkey
  no extra env (table above).
- The `gateway` chart sets only the pull secrets, on the Envoy proxy pod,
  through the `EnvoyProxy` resource Envoy Gateway builds that pod from. The
  Envoy image is distroless, with no shell and no AWS calls, so the other three
  would do nothing there.

Use the extra env to add variables, not to change the chart's. The `fangorn`
chart refuses an entry that names a variable its own helpers render (the AWS
region, endpoint and key variables and the CA bundle ones), and names the chart
value to set instead, such as `objectStorage.region`. Preflight fails any render
in which a container lists a name twice (see
[verification-and-teardown.md](verification-and-teardown.md#a-container-lost-an-env-var-after-an-upgrade)).

A pull secret, and a ConfigMap or Secret that a volume names, has to exist in
every namespace with pods that use it: `fangorn-platform`, `fangorn-mlops`
(`mlops.namespace`, where the chart runs the MLOps workloads), `fangorn-auth`,
`fangorn-observability`, and `fangorn-gateway` for pull secrets. Preflight does
not check that they exist, so create them before you deploy. A pod whose pull
secret is missing is created, then pulls anonymously, which a private registry
refuses, and sits in `ImagePullBackOff`.

roots-mlops-training creates training Jobs and InferenceServices at runtime, so their
pod specs never pass through the chart. They carry no pull secrets of their
own, and Kubernetes adds the ones on the ServiceAccount they run under:
`fangorn-platform` or `fangorn-predictor`, both in `fangorn-mlops`. The chart
creates three accounts with `global.imagePullSecrets` on them, on EKS as on
k3s: `fangorn-platform` in the release namespace, and `fangorn-platform` and
`fangorn-predictor` in `fangorn-mlops`. The extra env and volumes don't reach
these runtime pods.

The operators that `scripts/install-operators.sh` installs are the upstream
charts listed in `packages/infrastructure/operator-charts.manifest`.
`install-operators.sh` puts the `global.imagePullSecrets` of the values files it
reads on every operator chart's pods; see
[Installing on your own Kubernetes](own-cluster.md).

### Using `credential_process` for AWS credentials

A site that issues AWS credentials through a helper program can mount an AWS
config file that names it, using the values above.

It does not reach everything yet:

- Training Jobs and model endpoints that roots-mlops-training creates at runtime don't
  get the extra env or volumes. Until they do, give them credentials through
  the static `aws-credentials` Secret (roots-mlops-training' `training_aws_secret`) or
  a pod-identity mechanism on their ServiceAccounts (`fangorn-platform` and
  `fangorn-predictor` in `fangorn-mlops`), such as Pod Identity or an IRSA
  role annotation.
- db-init's `db-iam-bootstrap` and the AWS-track ADOT collector keep their own
  identity, as described above.

First create the config and the helper in every namespace whose pods mount
it. Keycloak and the observability pods mount the ConfigMap too when you pass
them the same values, and wait for it if it is missing. In `fangorn-platform`
the pre-upgrade db-init hook waits for it too, so `helm upgrade` stalls until
the ConfigMap exists. The Envoy proxy takes only the pull secrets, so
`fangorn-gateway` needs no copy. Leave out a namespace you don't run
(`fangorn-mlops` with MLOps off, `fangorn-auth` without the in-cluster
Keycloak):

```bash
cat > config <<'EOF'
[profile fangorn]
credential_process = /etc/fangorn/aws/credentials.sh
region = us-gov-west-1
EOF
for ns in fangorn-platform fangorn-mlops fangorn-auth fangorn-observability; do
  kubectl create configmap aws-credential-process -n "$ns" \
    --from-file=config --from-file=credentials.sh
done
```

Use a Secret instead of a ConfigMap if the helper or its config holds anything
sensitive. The volume below then takes `secret.secretName` in place of
`configMap.name`. Then point every container at it:

```yaml
global:
  extraVolumes:
    - name: aws-config
      configMap:
        name: aws-credential-process
        defaultMode: 0755
  extraVolumeMounts:
    - name: aws-config
      mountPath: /etc/fangorn/aws
      readOnly: true
  extraEnv:
    - name: AWS_CONFIG_FILE
      value: /etc/fangorn/aws/config
    - name: AWS_PROFILE
      value: fangorn
objectStorage:
  region: us-gov-west-1
```

The `global:` block goes in the shared values file, and `objectStorage.region`
in the `fangorn` chart's own. The services take their region from the
environment, which the profile's `region` does not set, and the chart renders
it from `objectStorage.region`: without it Entmoot, roots-mlops-training,
roots-text-documents and roots-geospatial-location start with no region.

`defaultMode: 0755` makes the helper executable by any user, so the pods need
no particular `runAsUser` to run it and the chart's own security contexts stay
as they are. The helper prints the
[credential_process JSON](https://docs.aws.amazon.com/sdkref/latest/guide/feature-process-credentials.html):
`Version: 1`, `AccessKeyId` and `SecretAccessKey`, and for temporary
credentials `SessionToken` and `Expiration`. The expiry is what makes the SDK
call the helper again before the credentials run out.

Leave `objectStorage.useAwsCredentialsSecret` and every
`awsCredentials.enabled` (on the services and on the Roots servers) set to
`false`. Those put `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` into the
container, and two facts about the SDK's order decide what happens:

- Keys in the environment come before `credential_process`, so static keys win
  over the config file.
- `credential_process` comes before the container provider (EKS Pod Identity)
  and instance metadata, so on EKS the helper takes over from Pod Identity once
  this profile is in place.

The full order is in the
[boto3 credentials guide](https://boto3.amazonaws.com/v1/documentation/api/latest/guide/credentials.html#configuring-credentials).
Setting `AWS_PROFILE` does not turn the environment provider off. Xylem's
DuckDB reads S3 through the same chain: its `credential_chain` provider uses
the AWS C++ SDK, which runs `credential_process` too.
`packages/tests/integration/components/infrastructure/test_credential_process.py`
runs this recipe in the platform image and checks both. Spark compaction's S3
clients use the default chain of the AWS SDK for Java, which runs
`credential_process` as well. `sparkCompaction.s3aCredentialsProvider` can name
another provider for S3A.

The helper runs inside whichever container makes the AWS call, so it can rely
only on what that image provides. The Python services' image has `/bin/sh` and
`python3`, no `curl`. To confirm a service resolved its credentials through the
helper:

```bash
kubectl exec -n fangorn-platform deploy/fangorn-xylem -- \
  python -c "import boto3; print(boto3.Session().get_credentials().method)"
```

It prints `custom-process`.

### The deployed commit (`global.release`)

`global.release` names the commit a deploy came from. Every container that
runs Fangorn's own code gets it as `FANGORN_RELEASE`: the services, the Roots
servers, the UI and the script scheduler. Third-party containers and the
db-init and reaper Jobs don't. `global.extraEnv` can't set the variable; the
chart refuses it and names `global.release`.

`helm-deploy-fangorn.sh` sets the value, for CI and `make dev` alike:

- A `FANGORN_RELEASE` in the environment wins. CI's deploy jobs set it to
  `CI_COMMIT_SHA`; locally, `.env` can set it.
- Otherwise the script uses the repository root's `git rev-parse HEAD`, with
  `-dirty` appended when a tracked file has uncommitted changes. A root that
  is not itself a git checkout, such as a copy synced without `.git`, sets
  nothing.

Unset, the chart renders no `FANGORN_RELEASE` anywhere.

What reads it:

- Tracing: every span a service exports carries it as `service.version`.
- roots-mlops-training stamps it on what it creates at runtime. Training Jobs and
  InferenceServices get the `fangorn.dev/release` annotation and
  `FANGORN_RELEASE`. Each MLflow run a training Job starts gets the
  `fangorn.release` tag, through `MLFLOW_RUN_CONTEXT`.
- roots-mlops-capabilities records it on every candidate version it registers, and
  PublishCapabilityVersion refuses a version without one: a deploy that sets no
  release cannot publish capabilities.

The value changes with every commit, so each deploy restarts every pod that
carries it, including pods whose image did not change. Under hot reload it is
the commit at deploy time: code edited after the deploy reloads without
changing it.

## How "not yet implemented" behaves

An option the stacks cannot honour yet is refused at resolve time with a
plain-language reason and the list of what *is* supported — never silently
ignored. All such violations are reported in a single run, so you see the whole
gap at once. As each capability lands, its entry becomes supported and the
schema stops refusing it.
