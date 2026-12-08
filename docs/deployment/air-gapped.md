# Deploying with pre-bundled containers (air-gapped)

For an environment with **no public internet**. A normal deploy pulls upstream
Helm charts and base images from public registries and builds the first-party
images locally — all of which need egress. Instead you build everything once on a
connected machine, carry it across, and load it into the target account's own ECR.

The shape is two commands:

```
CONNECTED MACHINE                        AIR-GAPPED MACHINE
─────────────────                        ──────────────────
make bundle STAGE=all ENV_NAME=<env>     TARGET=<env> BUNDLE_DIR=<dir> \
        │                                  make bootstrap-env
        ▼                                          ▲
   dist/fangorn-*.tar.gz  ──── copy ───────────────┘
```

The air-gapped side runs the **same** `bootstrap-env` as a connected deploy, in
the same order, with the same preflight and the same resumability. `BUNDLE_DIR` is
the only difference: it swaps the two phases that need egress (mirror upstream,
build+push images) for a single load of your bundle.

An air-gapped deployment never uses `make dev` or runs the `-dev-` images; see
[Deploying versus developing](index.md#deploying-versus-developing).
`fangorn-ui-dev` is the exception as a build input: the offline UI rebuild
takes its `node_modules`
([Rebuilding on the shipped image](build-from-source.md#rebuilding-on-the-shipped-image)).

To build the first-party images yourself instead, from source and against your
own registry and package mirrors, see
[Building the images from source](build-from-source.md). It replaces only the
`images` stage; everything else on this page stays the same.

---

## Step 1 — build the bundles (connected machine)

Needs Docker, Helm, **skopeo**, and the repo. `ENV_NAME` must be the environment
you are deploying to, because the cluster config for that environment is bundled
with it.

> **Build on Linux/x86_64 if you can.** The bundle targets `linux/amd64`, so on an
> arm64 machine (Apple Silicon) every image is built under emulation — slow, and a
> known source of subtle breakage in compiled wheels. A Linux builder also avoids
> needing a newer bash than macOS ships.

> **The builder needs git tags, or an explicit version.** The tarball names carry a
> version derived from `git describe`. If the builder has no usable `.git` — a
> source tarball, an rsync that excluded it, or a **git worktree** (whose `.git` is
> just a pointer file into the main checkout) — every tarball is stamped
> `0.0.0-g<sha>`, builds become indistinguishable from one another, and
> "newest bundle wins" stops meaning anything. `bundle.sh` warns when this happens.
> Pass a real version instead:
>
> ```bash
> VERSION_OVERRIDE=0.4.74 make bundle STAGE=all ENV_NAME=my-region
> ```

```bash
make bundle STAGE=all ENV_NAME=my-region
```

That writes a set of tarballs to `dist/`:

| Tarball | Contents |
|---|---|
| `fangorn-<name>-<target>-<version>.tar.gz` | one per first-party image — `fangorn-python-prod-…`, `fangorn-ui-prod-…`, plus predictor/flink/spark unless `PROFILE=lite` |
| `fangorn-operators-<version>.tar.gz` | operator images **and** their Helm charts (Envoy Gateway, cert-manager, ESO, external-dns, metrics-server, CloudNativePG, the Keycloak Operator's manifests, valkey-operator, OpenTelemetry Operator with the core and ADOT collector images, Grafana Operator, Fluent Operator with the Fluent Bit image, KServe…) |
| `fangorn-charts-<env>-<version>.tar.gz` | the Fangorn Helm charts + this environment's cluster config and deployment config |
| `fangorn-dev-infra-<version>.tar.gz` | the operand images the local data and auth services run: the CloudNativePG `postgresql` image, Keycloak, Valkey |

The per-image split is deliberate: it lets you re-transfer just the one image that
changed instead of the whole set.

`STAGE=all` also writes `-dev-` image tarballs (for example
`fangorn-python-dev-…`) for `make dev` and CI. A deployment runs only the
`-prod-` images. `install.sh` loads and pushes every image tarball in the bundle
directory, so leave the `-dev-` tarballs behind to skip transferring and pushing
them. Keep `fangorn-ui-dev-…` if you may rebuild the UI without an npm mirror:
the rebuild takes its `node_modules`
([Rebuilding on the shipped image](build-from-source.md#rebuilding-on-the-shipped-image)). The
`fangorn-dev-env-…` tarball is optional as well. It holds the `fangorn-dev`
toolbox image and `setup.sh`, which give you the deploy tools in a container
when the air-gapped machine doesn't have them installed.

Build a single stage instead of `all` when you only need to refresh part of it —
`make bundle STAGE=images` after a code change, for example:

```bash
make bundle STAGE=images ENV_NAME=my-region     # first-party images only
make bundle STAGE=operators                     # operators + their charts
make bundle STAGE=charts ENV_NAME=my-region     # charts + cluster config
```

### Lite or full: choosing what goes in the bundle

Most of the bundle's bulk is machine learning and stream processing. **A new
environment gets the lean set by default** — you opt in to the heavy subsystems.

| Profile | Size | Contains |
|---|---|---|
| **lite** (default) | ~2.9 GB | The core platform: chat, the data connectors, Iceberg tables, the UI |
| **full** | ~16 GB | Everything, plus the two subsystems below |

What `full` adds, and `lite` leaves out:

| Extra artifact | What it is for |
|---|---|
| `fangorn-predictor`, `kserve-*` and `kube-rbac-proxy` images, cert-manager images, and the KServe and cert-manager charts | Model training and capability serving |
| `fangorn-spark` / `fangorn-flink` images, spark + flink operator images/charts | Iceberg compaction, streaming ingest |

Nothing else changes. Chat and the rest of the platform work the same on lite —
the agent simply has no ML tools to reach for, and it says so rather than failing.

#### One switch controls both the bundle and the deploy

This is the part to get right. If the bundle omits an image the deploy still
expects, you get pods stuck on `ImagePullBackOff` in the target account — the
worst place to discover it. So both sides read the **same** file, the `features`
map in `packages/infrastructure/config/components.yaml`:

```yaml
features:
  mlops: {enabled: false}       # MLflow, KServe, the predictor image — model training and serving
  streaming: {enabled: false}   # Spark compaction, Flink ingest
  observability: {enabled: true}
```

Those are the committed defaults, so **doing nothing gives you lite** on both
sides — bundle and deploy already agree. To include the heavy subsystems, set the
ones you want to `enabled: true` before you bundle, and leave the file that way
for the deploy.

Per environment, a `features` block in `clusters/<env>/global.yaml` or
`clusters/<env>/values.yaml` overrides the global default. The bundle and the
deploy read the same files in the same order: `components.yaml`, then the
environment's `global.yaml` and `values.yaml`, the last one winning. So
`make bundle ENV_NAME=my-region` ships what a deploy of `my-region` runs. That
is how `integ`, `review` and `local` keep MLOps on while everything else stays
lean.

To build one bundle a different way without editing any file, pass the profile
explicitly — it overrides the map for that build only:

```bash
make bundle STAGE=all ENV_NAME=my-region PROFILE=lite   # force lean
make bundle STAGE=all ENV_NAME=my-region PROFILE=full   # force everything
```

Use `PROFILE=full` to stage images that the environment's files turn off, for
example to turn MLOps on later without building another bundle.

Choosing lite also makes the deploy faster: it skips installing KServe, which
otherwise costs a cert-manager wait plus two 15-minute Helm waits for a subsystem
nothing will use.

## Step 2 — carry the bundles across

Copy everything in `dist/` to the air-gapped machine by whatever transfer path
your environment allows. Keep them together in one directory; that directory is
your `BUNDLE_DIR`.

The tarballs are the only artifacts that cross. Nothing in them is
environment-secret: no credentials, no certificates, no CA keys.

## Step 3 — prepare the air-gapped machine

It needs:

- `aws` CLI with credentials for the target account (ECR push + EKS admin)
- `docker`, `helm`, `kubectl`, `jq`, `yq`, `envsubst`, `skopeo`, `node`, `npm`
- this repo (copied across the same way)
- an npm registry mirror, because the `cdk` phase runs `npm ci` for the CDK
  app and fetches every package in the lockfile from it. Set `NPM_REGISTRY` in
  `packages/infrastructure/docker/build-sources.local.env`, the file the image
  builds read ([Building the images from source](build-from-source.md#2-point-the-build-at-your-mirrors)),
  or use npm's own `npm_config_registry` or `.npmrc`. If the mirror's
  certificate comes from a private CA, put the CA's PEM file in
  `packages/infrastructure/docker/ca/`
- the deployment config for your environment at
  `packages/infrastructure/config/deployments/<env>.yaml` — bundled in the
  `charts` stage, or scaffold it with `TARGET=<env> make new-env` and edit it

`install.sh` loads and pushes the images with Docker; see
[Deploying versus developing](index.md#deploying-versus-developing) for what
the deploy machine needs.

Confirm the account before anything else, since everything else keys off it:

```bash
aws sts get-caller-identity
```

## Step 4 — check, then deploy

Preflight first. It is read-only, and nothing is created until it passes. The
bundle directory is validated even earlier — before preflight — so a wrong path or
an empty directory fails immediately rather than half way through a deploy:

```bash
TARGET=my-region BUNDLE_DIR=/media/transfer make bootstrap-env-check
```

Preview the whole run without changing anything:

```bash
TARGET=my-region BUNDLE_DIR=/media/transfer make bootstrap-env-dry-run
```

The banner should say **AIR-GAPPED**, and phase 3 should read `load bundle`:

```
  Bootstrap AWS environment — bootstrap (dry run) — AIR-GAPPED
  BUNDLE_DIR         = /media/transfer

  Phases:
    1. scaffold
    2. cdk
    3. load bundle
    4. push          (in bundle)
    5. deploy
    6. register
```

If it says `mirror` instead, `BUNDLE_DIR` did not reach the script and the deploy
would try to reach the internet. Then run it:

```bash
TARGET=my-region BUNDLE_DIR=/media/transfer make bootstrap-env
```

In order, that:

1. **scaffold** — writes the cluster overlay + deployment config if absent (no-op if present)
2. **cdk** — creates the AWS resources, *including the ECR repositories* the next
   step pushes into. This is why CDK runs before the load, and why the load cannot
   be run first on a brand-new account.
3. **load bundle** — `install.sh` unpacks each tarball, pushes the images to the
   per-environment ECR, and pushes the Helm charts to the ECR chart registry
4. **push** — nothing to do; the images came from the bundle
5. **deploy** — operators, then the platform, then the gateway, all pulled from
   *your* ECR. No public registry is contacted.
6. **register** — MCP servers, plus any datasets in `DATASETS_FILE`

Every phase is resumable. If step 5 fails, fix it and continue without redoing
the transfer or the CDK pass:

```bash
TARGET=my-region BUNDLE_DIR=/media/transfer \
  bash packages/infrastructure/scripts/bootstrap-env.sh --from deploy
```

### Unbundling on its own

Phase 3 above is one script, and you can run it directly — useful for loading a
refreshed image into an environment that already exists, or for checking a
transfer arrived intact before committing to a deploy:

```bash
cd packages/infrastructure/scripts

# See exactly what would be loaded and where. Changes nothing.
AWS_REGION=<region> ./install.sh my-region --bundle-dir /media/transfer --dry-run

# Load everything found in the directory.
AWS_REGION=<region> ./install.sh my-region --bundle-dir /media/transfer

# Or just one stage.
AWS_REGION=<region> ./install.sh my-region images --bundle-dir /media/transfer
```

The dry run is the fast way to confirm a bundle is what you think it is: it lists
every image and chart with its destination ECR URI, so a missing tarball or a
wrong profile is obvious before anything is pushed.

Three things that trip people up here:

- **The ECR repositories must already exist.** ECR does not create them on push,
  CDK does. On a brand-new account that means `cdk` (phase 2) has to run first;
  `install.sh` names any missing repository and tells you to deploy the ECR stack.
- **`AWS_REGION` is required for ECR.** Unless `--k3s` is given or
  `--registry` names a registry that is not ECR, `install.sh` stops at once if
  `AWS_REGION` is unset, dry run included. It builds the ECR URIs from it.
- **Credentials, not a profile.** `install.sh` uses whatever credentials are in
  the environment. Set `AWS_PROFILE` if you use named profiles, or leave it unset
  on a host with an instance role — but do not set it to an empty string, which
  breaks account resolution.

To load into a registry that is not ECR, such as Artifactory, name it with
`--registry`:

```bash
docker login artifactory.example.com
helm registry login artifactory.example.com
skopeo login artifactory.example.com
./install.sh my-region --bundle-dir /media/transfer --registry artifactory.example.com/fangorn
```

Any registry that is not one of ECR's registry endpoints
(`<account>.dkr.ecr.<region>...`, or its `dkr.ecr-fips`, `dkr-ecr` and
`dkr-ecr-fips` forms) gets no AWS calls from `install.sh`. It skips the ECR
login and the repository checks, pushes with the logins you already made, and
never asks for a password. Images and charts keep the ECR repository names
(`fangorn-<env>-python`, `fangorn-<env>/<operator image>`,
`fangorn-<env>-helm/<chart>`), so create those first if your registry does not
create repositories on push.

`deploy-aws.sh` deploys from the environment's ECR only. To install on a
cluster of your own from that registry, follow
[Installing on your own Kubernetes](own-cluster.md).

## Step 5 — verify

```bash
make status                 # pods across all namespaces
kubectl get gateway -A      # the address to reach the platform on
```

See [Verification and teardown](verification-and-teardown.md) for the full
health check and the failures people actually hit.

---

## Updating an already-deployed air-gapped environment

Only the images usually change. Rebuild that stage, carry it across, and load it
without touching CDK or the operators:

```bash
# connected machine
make bundle STAGE=images ENV_NAME=my-region

# air-gapped machine, after transferring
TARGET=my-region BUNDLE_DIR=/media/transfer \
  bash packages/infrastructure/scripts/bootstrap-env.sh --from mirror
```

`--from mirror` loads the bundle and then redeploys; it skips scaffold and CDK.

## Adding a connector after the bundle

The bundled OpenAPI and OpenSearch connectors need no image build. Add the
server to the chart's server list (its registry entry must set
`tool_group: data-layers` to surface in `data.sources`), redeploy, and register
it in-cluster. The register Job runs Fangorn's build of `alpine/kubectl`, which
adds the bash and jq the script needs. On an ECR-only or air-gapped cluster,
point it at the copy the operators bundle pushed:

```bash
make register-servers-job \
  REGISTER_JOB_IMAGE=<acct>.dkr.ecr.<region>.<domain>/fangorn-<env>/alpine/kubectl:<ship tag>
```

`make print-ship-tag IMAGE=kubectl` prints the ship tag.

Built-in agent skills need no step: Entmoot seeds them when it starts. A skill
written for the new connector can be added in **Admin → Skills**, which needs no
deploy.

A *custom* connector package (one that is neither OpenAPI- nor
OpenSearch-shaped) needs an image rebuild. When you
[build the images from source](build-from-source.md), it is a change on your own
branch like any other.

## Deploying from your own registry

Installing from a registry you loaded with `install.sh --registry`, onto a
cluster you run yourself (k3s included), has its own page:
[Installing on your own Kubernetes](own-cluster.md).

## Notes and gotchas

- **`install.sh --k3s` is for `make dev`.** It imports a bundle into the k3s on
  a developer's machine; see
  [Local development](local-development.md#from-a-bundle-instead).
- **CDK must run before the load.** The ECR repositories are CDK-created, so a
  brand-new account has nowhere to push until phase 2 completes. `bootstrap-env`
  already orders this correctly — it only matters if you run the scripts by hand.
  The same applies after *adding* an image or chart: the bundle then carries an
  artifact with no repo to push to, so re-run the cdk phase. `install.sh` names
  the missing repos rather than failing on the first push.
- **The deploying host needs cluster-admin on EKS.** The access entry is granted
  to the roles in `identity.clusterAdminRoles` (default `Admin`). If you deploy
  from a host that assumes something else — an EC2 instance role is
  typically `Admin_EC2` — list it there, or `kubectl` fails with "the server has
  asked for the client to provide credentials" against the cluster you just built.
- **A pre-set `KUBECONFIG` will point you at the wrong cluster.** Some hosts
  export one for a local k3s. `aws eks update-kubeconfig` writes
  `~/.kube/config`, so export that explicitly for the deploy if anything else is
  already set.
- **Image tags.** `install.sh` pushes each prod image under three tags: its build
  target (`:prod`), `:latest`, which the scripted deploy resolves by default, and
  the bundle's release version, which a chart from the same bundle pulls when you
  install it with `helm` directly. You do not need to pass `CONTENT_HASH_*` for an
  air-gapped deploy.
- **Bundle and target must agree on the environment.** The `charts` stage carries
  `config/deployments/<env>.yaml`, so a bundle built with `ENV_NAME=a` does not
  describe environment `b`.
- **The operator versions are pinned** in `packages/infrastructure/operator-versions.env`
  and baked into the bundle, so a connected rebuild months later reproduces the
  same operator set rather than silently moving to newer upstream charts.
- **The third-party images Fangorn rebuilds carry their own tags.** An image with a
  `packages/infrastructure/docker/third-party/<name>/Dockerfile` (metrics-server,
  PostgreSQL, Keycloak, kubectl, …) is built into the `operators` stage and pushed
  as `<upstream tag>-fangorn.<hash>`, not the upstream tag; the hash covers
  everything its build reads, so a bundle from the same commit always carries the
  same tag. `install-operators.sh` and the charts' defaults reference those tags, so
  install the operators and charts from the same checkout or bundle as the images.
  `make print-ship-tag IMAGE=<name>` prints one.
- **Adding an operator? Bundling its chart is not enough.** A Helm chart carries
  only *references* to its images; the chart pulls them from the upstream registry
  at install time, which fails with no egress. Every operator therefore needs
  **both**: a row in `operator-images.manifest` (so the image ships and CDK creates
  the ECR repo) **and** an `--set <chart's image key>=${IMAGE_PREFIX}/...` in
  `install-operators.sh` (so the install resolves to your registry), and its
  `install_operator` call needs `--pull-secret-key <chart's pull-secret key>`. Verify with
  `helm template <chart> | grep image:` — every result must point at your registry.
- **The collector needs the OpenTelemetry Operator.** The observability chart's
  collector is an `opentelemetry.io/v1beta1` OpenTelemetryCollector, so deploy
  the operators (which install the OpenTelemetry Operator from the bundle) before
  the observability chart; it refuses to render without that API. The operator
  chart's busybox `helm test` pods are never run, so busybox is not in the bundle.
- **Grafana needs the Grafana Operator** for the same reason (a
  `grafana.integreatly.org/v1beta1` Grafana CR). The operator never downloads a
  Grafana plugin: no datasource CR lists one.
- **Fluent Bit needs the Fluent Operator** too (a `fluentbit.fluent.io/v1alpha2`
  FluentBit CR). Its chart's `crds/` are applied from the bundled chart before the
  install; the chart's own Fluent Bit pipeline is off, so the only Fluent Bit image
  is the one the FluentBit CR names, which ships in the bundle.
- **No egress at runtime either?** Also set `connectors.externalDataEnabled: false`
  in the deployment config so the platform never tries to reach public data
  sources. See [Deploying to a restricted region](restricted-region.md).
- **The map needs a tile source you can reach.** The basemap *style* ships inside
  the UI image, so it loads with no egress — but the tiles, sprites and glyphs it
  names come from a public CDN, and no server-side signal fires when they cannot
  be fetched. The map is simply empty. Point the UI at a self-hosted tile server
  with one line under `ui.env` in `clusters/<env>/values.yaml`:

  ```yaml
  ui:
    env:
      NEXT_PUBLIC_TILE_BASE_URL: https://tiles.internal.example
  ```

  `ui.env` is rendered into the UI container, so any non-secret UI environment
  variable can be set there (a key whose name matches an `envFromSecrets` entry
  is supplied from the secret instead). The basemap keys and their defaults are
  in `helm/fangorn/values.yaml.tpl`; other UI variables are described in
  `packages/ui/app/.env.example`. The chart derives the UI's
  Content-Security-Policy allowlist (`BASEMAP_TILE_ORIGIN`) from the same value,
  so the origin is stated once; override it only if the CSP origin differs from
  the tile base, such as a wildcard covering shard hostnames. To replace the
  style JSON outright rather than mirror its tiles, set
  `NEXT_PUBLIC_BASEMAP_STYLE` (and `…_DARK`) instead. The UI logs a one-time
  browser-console warning when a bundled style is served with no tile source.
