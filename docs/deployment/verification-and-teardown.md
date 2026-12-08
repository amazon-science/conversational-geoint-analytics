# Verification, teardown, and troubleshooting

After [an AWS deploy](index.md) (or a [local one](local-development.md)), this
page is how you confirm it is healthy, hand it over, tear it down, and recover
from the failures people actually hit. An FAQ is at the bottom.

## What preflight and dry-run catch

Two commands let you find problems **before** creating anything — use them every
time, especially in a new or constrained account.

```bash
TARGET=my-region make bootstrap-env-check     # read-only checks, no changes
TARGET=my-region make bootstrap-env-dry-run   # the above + a real cdk diff, still no changes
```

**Preflight (`bootstrap-env-check`) catches, before any resource is made:**

| Check | Catches |
|---|---|
| Tools present | Missing `aws`/`kubectl`/`helm`/`jq`/`yq`/`envsubst`/`node`/`docker` |
| Credentials valid + account match | Expired creds; **authenticated against the wrong account** |
| Config resolves | An unsupported or self-inconsistent config — with the exact fix |
| Imported VPC / subnets exist | A typo'd or wrong-region `vpcId`/subnet id, or a `network.cidr` the imported VPC does not hold (CDK's import path trusts these blindly, so this would otherwise fail mid-deploy) |
| Subnets span ≥2 AZs, have free IPs | Subnets all in one AZ (the DB + LB need two) or nearly full (EKS Auto Mode can't place nodes) |
| Certificate ARN resolves | A cert ARN that doesn't exist or lives in the wrong region |
| Edge TLS coherent | An `edge:` block that resolves to an inconsistent shape — Envoy termination with no secret name, or an ACM-issued cert with no hostname |
| Edge TLS secret present | `edge.tls: envoy` naming a `kubernetes.io/tls` secret that doesn't exist yet |
| Load balancer placement | (imported VPC) A pinned `edge.privateIps` address outside the edge subnets or already held by another interface, or edge subnets wrong for the scheme — a created VPC's subnets don't exist yet, so only the count-per-zone rule is checked, at synth |
| Chart renders | A deploy-blocking chart break — an HTTPRoute with no backing Service, an image outside the private registry, a required Secret with no creator (offline `helm template`, same invariants CI asserts) |
| Bedrock model reachable | The model isn't enabled / isn't available in the region — the most common agent runtime failure (`AccessDeniedException` on invoke) |
| CDK bootstrap present | A brand-new account that hasn't been `cdk bootstrap`-ed |

**Dry-run (`bootstrap-env-dry-run`)** additionally prints every phase's exact
command and runs a **read-only `cdk diff`**, so you see the precise CloudFormation
resource delta (what will be created/changed) before committing to it.

**What they do NOT catch** — these only surface at apply time, so a green
preflight is necessary, not sufficient:

- **Missing create-time IAM permissions.** Preflight confirms your creds *work*
  and *can read*; it does not attempt every create action, so a permissions
  boundary that forbids, say, creating an RDS cluster only fails during the CDK
  phase. (Mitigation: run the CDK phase alone first — `PHASE=cdk make
  bootstrap-env-phase` — so an IAM failure is isolated and cheap to re-run.)
- **Service quotas and capacity** — EIP limits, instance-type/AZ availability,
  ElastiCache node availability. These are account/region runtime state.
- **Bedrock access nuance.** The model check reads the catalogue; access can
  still be governed by an inference-profile or enablement detail it can't fully
  see — so it *warns* rather than blocks.

The design rule: preflight **fails** on things it can verify for certain (a
missing VPC is unambiguous) and **warns** on strong-but-uncertain signals (a
Bedrock model not listed, no CDK bootstrap), so it never blocks a deploy that
would actually have worked.

## Verify the deploy is healthy

`make bootstrap-env` already waits for the platform to become ready and fails if
it does not — so a clean exit is itself the first signal. Confirm it explicitly
before handing the environment to anyone:

```bash
make status                 # pods across all namespaces — everything Running
kubectl get gateway -A      # the gateway resource and its external address
```

Find and smoke-test the URL:

```bash
# The gateway's address is what you point DNS at (or hit directly).
kubectl get gateway -n fangorn-gateway -o wide

# Health endpoints (substitute the gateway hostname/IP for localhost):
curl https://<gateway-host>/xylem/health
curl https://<gateway-host>/entmoot/health
```

All service pods `Running`, the gateway showing `PROGRAMMED: True` with an
address, and the health endpoints returning `200` means the platform is up. Log
in through the UI to confirm authentication end to end.

## Tear down an AWS environment

Teardown is the reverse of bring-up: remove the Kubernetes workloads first, then
the AWS resources CDK created.

```bash
# 1. Point kubectl at the target cluster.
aws eks update-kubeconfig --name fangorn-<env> --region <region>

# 2. Remove the platform + operators from the cluster (order-safe: custom
#    resources are deleted while their controllers still run, so finalizers
#    don't wedge namespace deletion).
TARGET=<env> ./packages/infrastructure/scripts/helm-destroy.sh

# 3. Destroy the AWS resources. Same context the deploy used.
cd packages/infrastructure/aws
npx cdk destroy --all \
  -c environment=<env> -c account=<account> -c region=<region>
```

!!! danger "Step 2 drops the application schemas — take your snapshot first"
    `helm-destroy.sh` calls `reset_review_schemas`, which despite its name runs for
    **every** target and executes
    `DROP SCHEMA IF EXISTS warden, xylem, entmoot, capabilities CASCADE` plus
    `DROP TABLE public.schema_migrations`. Its only guard is refusing to touch a
    DB named `postgres` or one it can't identify.

    So in the sequence above, whatever step 3 preserves is an **already-emptied**
    database. If you need the data, **take an RDS snapshot manually before running
    step 2.** Do not simply skip step 2: the NLB is created in-cluster by the
    gateway release's `LoadBalancer` Service, so step 2 is what removes it — skip it
    and `cdk destroy` fails on a VPC `DependencyViolation` with the EIPs still
    allocated.

    Note also what step 3 leaves behind depends on tier: `prod` is `RETAIN` (the
    instance survives, no snapshot is taken), `integ` is `SNAPSHOT` (the instance is
    deleted, a final snapshot remains), and `dev-*` is `DESTROY`.

**What survives, by design:**

- **Data volumes / snapshots.** `integ` and `prod` databases use `SNAPSHOT` /
  `RETAIN` removal policies, so `cdk destroy` leaves a final snapshot of whatever
  the instance contains at that moment — see the warning above about step 2.
  `dev-*` environments use `DESTROY` and are fully removed.
- **The S3 data bucket** may be retained depending on tier — check the
  storage stack output. Empty and delete it by hand if you truly want it gone.
- **Elastic IPs and imported resources.** A VPC you *imported*
  (`network.mode: import`) is never touched — CDK only destroys what it created.

If `cdk destroy` stalls on a stack, it is almost always a resource with a
retention policy or a dependency outside the stack (an imported VPC, a retained
bucket). The CloudFormation console names the blocking resource.

## Troubleshooting

The failures people actually hit, and the fix for each.

### Expired AWS credentials

**Symptom:** `ExpiredTokenException` / `AccessDeniedException` on Bedrock, S3, or
CDK calls; agent queries fail mid-run.

**Fix (local):** refresh the source, then rotate into the cluster:

```bash
make refresh-creds                    # pick a source; it validates before writing
make refresh-creds SOURCE=<profile>   # non-interactive
```

On an EC2 host whose instance role has Bedrock and S3 access,
`make refresh-creds SOURCE=imds` stops this recurring. For the hop limit it
needs, and the options on an EC2 host whose role lacks Bedrock, see
[AWS credentials on an EC2 host](local-development.md#aws-credentials-on-an-ec2-host).

**Fix (AWS deploy):** re-authenticate your CLI (e.g. `aws sso login`) and
re-run the failed phase — `bootstrap-env` is resumable (see below).

### A `bootstrap-env` phase failed partway

**Symptom:** one of the six phases (scaffold → CDK → mirror → push → deploy →
register) errored; you fixed the cause and want to resume, not restart.

**Fix (easiest):** resume from the phase that failed — everything before it is
skipped for you:

```bash
# Failed at the deploy phase? Re-run from there:
TARGET=<env> PHASE=deploy FROM=1 make bootstrap-env-phase
```

Or run **just** the one phase that failed, in isolation (preflight still runs
first, so you re-confirm the target before retrying):

```bash
TARGET=<env> PHASE=cdk make bootstrap-env-phase
```

Both are ergonomic front-ends for the `SKIP_*` env vars — the failure message
also prints an explicit `SKIP_… make bootstrap-env` line if you prefer to set
them by hand. Valid phases: `scaffold cdk mirror push deploy register`.

### A Helm release is stuck or failing

**Symptom:** `helm upgrade` reports a release stuck in `pending-*`, or a
selector-immutable error.

**Fix:**

```bash
helm list -A
helm status <release> -n <namespace>

# For an immutable-selector error, delete the workloads then re-run the deploy:
kubectl delete deployment,service,serviceaccount -n <namespace> \
  -l app.kubernetes.io/instance=<release>
helm uninstall <release> -n <namespace> --ignore-not-found
# then re-run helm-deploy-fangorn.sh / helm-deploy-gateway.sh (or make deploy-aws)
```

### A container lost an env var after an upgrade

**Symptom:** after `helm upgrade`, a pod starts without an environment variable
the chart renders (a Roots server fails validation on its missing
`ROOTS_<TYPE>_WARDEN_URL`).

**Cause:** the previous release listed that name twice in the container. Helm
patches the live object with a strategic merge, and a patch that takes a name
from two entries to one deletes every entry with that name.

**What the deploy does:** before its upgrade, `helm-deploy-fangorn.sh` checks
whether the deployed release (`helm get manifest`) renders a container that
lists an env name twice. Helm computes its patch from that manifest, not from
the live pod, so this holds even when the live pod already shows the name once.
If one does, it runs one upgrade without `--wait`, which drops the name, and then
the normal upgrade, which adds it back. Under the `RollingUpdate` strategy that
every EKS overlay uses, pods that never become ready don't replace the running
ones, so the servers keep serving through both.

To keep a repeat from shipping, preflight fails any render in which a container
lists an env name twice (`repeated_env_names` in `helm/render_invariants.py`),
whether the repeat comes from an overlay, a Roots server's `env` or
`global.extraEnv`. The chart also refuses a Roots server `env` entry that sets
a name it renders.

After the upgrade, the deploy compares every workload in the release with its
live object and fails if a live container lacks an env name the release
renders. The error lists each missing name as
`<kind>/<namespace>/<name> <container> <env name>`.

### The gateway never becomes `PROGRAMMED`

**Symptom:** `kubectl get gateway -A` shows `PROGRAMMED: Unknown` and no address.

**Fix:** the Envoy Gateway controller is not running or not processing the
resource:

```bash
kubectl get pods -n fangorn-gateway | grep envoy-gateway
kubectl logs -n fangorn-gateway -l app.kubernetes.io/component=proxy --tail=50
```

### NLB targets are unhealthy

**Symptom:** the load balancer exists but returns connection errors.

**Fix:**

```bash
aws elbv2 describe-load-balancers \
  --query "LoadBalancers[?contains(LoadBalancerName,'envoy')].LoadBalancerArn" --output text
aws elbv2 describe-target-health --target-group-arn "<arn>"
```

Unhealthy targets almost always mean the backing pods are not `Ready` — check
`make status` first.

### Operator install timed out

**Symptom:** an operator chart (KServe, cert-manager, Envoy Gateway) times out
during `install-operators.sh`.

**Fix:** installs are idempotent — re-run the phase.

### ECR mirror for '<env>' is not ready

**Symptom:** `install-operators.sh` stops before installing anything with
`ERROR: the ECR mirror for '<env>' (<region>) is not ready for the operator
install.`, listing each missing chart or image, and each one it could not
check (expired credentials or no `ecr:DescribeImages` permission — refresh them
and re-run rather than mirroring).

**Fix:** mirror, then re-run the deploy:
`AWS_REGION=<region> ./packages/infrastructure/scripts/mirror-charts.sh <env> all`
and `AWS_REGION=<region> ./packages/infrastructure/scripts/mirror-base-images.sh <env> all`.
In CI, run the pipeline mirror job (`mirror:operators` / `patch:mirror:operators`)
first. A repository missing outright is created by CDK: run the cdk phase before
mirroring.

## FAQ

**Which command do I actually run to deploy?**
Brand-new AWS account: `TARGET=<env> make bootstrap-env`. Redeploying to an
existing env: `TARGET=<env> make deploy-aws` — this re-runs CDK (a fast no-op
`cdk deploy` when nothing changed), mirrors any image the deploy needs that ECR
lacks, then re-applies config, operators, and the Helm releases. It builds and
pushes no first-party images.
Editing only app code and want to skip the CDK pass too? add `SKIP_CDK=true`.
Local laptop: `make dev`.

**Do I ever edit CDK, Helm, or `cdk.json` by hand?**
For the deployment topology — network, data services, TLS, identity, egress,
model — no: you edit one file, `config/deployments/<env>.yaml`, and it resolves to
CDK context + the env-var contract the deploy consumes. You never touch
`cdk.json` or CDK/Helm *source*. The one thing not yet generated from
the deployment config is platform **sizing** (replica counts, CPU/memory) — that still
lives in the `clusters/<env>/values.yaml` overlay the template ships, so an
environment with unusual sizing edits that one file too. The template's defaults
are sized for a normal deployment, so most operators leave it alone.

**How do I preview a deploy without changing anything?**
`make bootstrap-env-dry-run` previews the phases. To see exactly what your config
resolves to (no AWS calls): `npx tsx lib/outputs/values-generator.ts --env <env>
--env-contract` (or `--cdk-context`) from `packages/infrastructure/aws`.

**I already have a VPC. / I want no RDS Proxy. / My region has no Aurora
Serverless.**
Every one of those is a deployment config choice. See
[Deploying to a restricted region](restricted-region.md) for a worked config
covering imported VPC, provisioned database, no proxy, node-based cache, imported
certificate, external DNS, and no egress — all in one file.

**I selected an option and the deploy refused it with a message.**
That option is declared in the schema but not implemented yet (currently the
in-cluster Postgres and Valkey modes). The message names what
*is* supported. Use a managed alternative until the capability lands — it is
refused up front rather than silently ignored, so you never deploy something
different from what you asked for.

**Where is the URL after a deploy?**
`kubectl get gateway -n fangorn-gateway -o wide` prints the address. For an env
with a domain and DNS in Route 53, external-dns creates the record for you; with
`edge.dns: external` you point your own DNS at that address.

**Does teardown delete my data?**
Not for `integ`/`prod` — those retain a database snapshot and may retain the S3
bucket. `dev-*` environments are fully destroyed. An imported VPC is never
touched. See [Tear down an AWS environment](#tear-down-an-aws-environment).

**Credentials keep expiring mid-deploy — is there a longer-lived path?**
Run the deploy from an environment with a durable role (a CI runner or an EC2
instance with an instance profile), or refresh right before the long phases.
`make refresh-creds` validates the source is live before pushing it, so you never
push a token that is already stale.

**How long does a fresh AWS bring-up take?**
Most of the wall-clock is CDK *creating* EKS + Aurora (tens of minutes on a new
account) and mirroring images to ECR the first time. A redeploy
(`make deploy-aws`) mirrors only images ECR lacks, pushes no first-party
images, and its CDK pass is a fast no-op when nothing changed, so it is minutes —
the slow first-time work does not repeat.
