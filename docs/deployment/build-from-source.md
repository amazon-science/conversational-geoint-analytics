# Building the images from source (air-gapped)

[Deploying with pre-bundled containers](air-gapped.md) ships images we built.
With this path we ship the source instead, and you build the images yourself
against your own registry and package mirrors. You can change the container
code, rebuild when you need to, and still take our updates on top of your
changes.

Only the first-party `python` and `ui` images move to your side, which is the
whole `lite` profile ([Lite or full](air-gapped.md#lite-or-full-choosing-what-goes-in-the-bundle)).
Operators, charts and dev infrastructure still come from `make bundle`, and you
deploy with the same `make bootstrap-env`.

With no package mirrors you can still change the platform's own code, as long
as its third-party dependencies stay the same, by rebuilding on top of the
images we shipped. See [Rebuilding on the shipped image](#rebuilding-on-the-shipped-image).

```
CONNECTED MACHINE (us)                   AIR-GAPPED MACHINE (you)
──────────────────────                   ────────────────────────
make bundle STAGE=source  ──┐            unpack → configure sources → make bundle STAGE=images
make bundle STAGE=operators │                 │
make bundle STAGE=charts    ├── copy ──►      ▼
make bundle STAGE=dev-infra ┘            TARGET=<env> BUNDLE_DIR=dist make bootstrap-env
```

You need Docker with Buildx, git and make, plus a mirror for each source listed
in [Point the build at your mirrors](#2-point-the-build-at-your-mirrors).

Nothing in the build needs sudo. The one thing that does need root is the
Docker daemon: a standard rootful daemon, or membership of the `docker` group,
is effectively root on the host. If your users can't have that, use
[rootless Docker](https://docs.docker.com/engine/security/rootless/) with the
Buildx plugin.

## How it works

A build reaches the network only through sources you name. Base images, OS
packages, and Python and npm packages each come from one setting in one file,
and each setting defaults to the public source we use. The one input no package
mirror serves, the DuckDB extension binaries, is downloaded on our side and
travels in the bundle.

Updates work because each file has exactly one owner:

| Files | Owner | What an update does to them |
|---|---|---|
| Everything in git: code, Dockerfiles, charts | us | git merges our changes into yours |
| Your commits on your `local` branch | you | kept; a line we both changed stops the merge as a conflict |
| `packages/infrastructure/docker/build-inputs/` | us | replaced by the new bundle's copy |
| `build-sources.local.env` and `docker/ca/` | you | never touched: git ignores them and releases never include them |

To change a container, edit its Dockerfile or code on `local` and rebuild. To
point at a different mirror, edit `build-sources.local.env`.

## What the source bundle contains

`fangorn-source-<version>.tar.gz`:

| Path | What it is |
|---|---|
| `fangorn.bundle` | the repository as a [git bundle](https://git-scm.com/docs/git-bundle), with full history and the tag `v<version>` |
| `packages/infrastructure/docker/build-inputs/` | the DuckDB extensions for the bundle's platform |
| `manifest.json` | the version, tag and platform of the bundle |

## 1. Unpack

```bash
mkdir fangorn-src && tar -xzf fangorn-source-<version>.tar.gz -C fangorn-src
git clone --no-checkout fangorn-src/fangorn.bundle fangorn
cp -R fangorn-src/packages fangorn/      # the build inputs, into the clone
cd fangorn && git switch -c local v<version>
```

`git clone` warns that the remote HEAD refers to a nonexistent ref. The bundle
holds only the release tag, which the last line checks out.

## 2. Point the build at your mirrors

Create `packages/infrastructure/docker/build-sources.local.env` and set the
sources you need to change. Any setting you leave out keeps its public default.
Image settings name a repository without a tag; the Dockerfiles add the tag, so
our version bumps reach your builds.

```bash
# packages/infrastructure/docker/build-sources.local.env
PYTHON_IMAGE=registry.internal.example/library/python
NODE_IMAGE=registry.internal.example/library/node
UV_IMAGE=registry.internal.example/astral-sh/uv
PIP_INDEX_URL=https://pypi.internal.example/simple
PIP_TRUSTED_HOST=pypi.internal.example
NPM_REGISTRY=https://npm.internal.example/
APT_MIRROR=https://apt.internal.example
APK_MIRROR=https://apk.internal.example/alpine
```

| Setting | Replaces | Used by |
|---|---|---|
| `PYTHON_IMAGE` | `public.ecr.aws/docker/library/python` | python |
| `NODE_IMAGE` | `public.ecr.aws/docker/library/node` | ui |
| `UV_IMAGE` | `ghcr.io/astral-sh/uv` | python |
| `PIP_INDEX_URL` | `https://pypi.org/simple` | python |
| `PIP_TRUSTED_HOST` | nothing: comma-separated hosts to reach without verifying TLS, like pip's `--trusted-host` | python |
| `NPM_REGISTRY` | `https://registry.npmjs.org/` | ui |
| `APT_MIRROR` | `http://deb.debian.org` | python |
| `APK_MIRROR` | `https://dl-cdn.alpinelinux.org/alpine` | ui |

`APT_MIRROR` must serve both `/debian` and `/debian-security`, as
`deb.debian.org` does. Python and npm packages are installed at the exact
versions and hashes in `uv.lock` and `package-lock.json`, so a mirror must serve
the same files as the public index.

If your mirrors use a private CA, put its PEM files in
`packages/infrastructure/docker/ca/` and the build trusts them. Trust inside the
running platform is a separate deploy setting, `trust.caBundleSecretName`
([Deploying to a restricted region](restricted-region.md)).

The deploy reads `NPM_REGISTRY` and `docker/ca/` as well. The `cdk` phase runs
`npm ci` for the CDK app against that registry and trusts those CAs, so one
mirror setting covers the image builds and the deploy.

Keep credentials out of these URLs. Build arguments are recorded in each image's
history, so a token in a mirror URL ships with every image you push. Give the
build machine read access to the mirrors some other way, such as a network
allowlist.

Check the file before a long build. This prints the build arguments it turns
into, and fails on a setting it does not know:

```bash
sh packages/infrastructure/scripts/build-sources-args.sh
```

Our CI builds the python and ui images through these same settings, with
`packages/infrastructure/docker/build-sources.ci.env` naming the public sources,
so every pipeline exercises the path your build takes.

## 3. Build

```bash
make bundle STAGE=images
```

We run the same command, so you get the same
`dist/fangorn-<name>-<target>-<version>.tar.gz` files a pre-built bundle
contains. Put the operators, charts and dev-infra tarballs we sent in `dist/`
next to them.

## 4. Deploy

Continue at [Step 3 of the air-gapped guide](air-gapped.md#step-3-prepare-the-air-gapped-machine),
with `BUNDLE_DIR=dist`.

Deploy with `make bootstrap-env`. It pushes images to your registry and needs
AWS permissions, not root on the host. `install.sh --k3s` imports a bundle into
the k3s of a developer machine for `make dev`; see
[Deploying versus developing](index.md#deploying-versus-developing).

## Taking an update

We send a new `fangorn-source-<version>.tar.gz`, plus any other stages that changed.

```bash
mkdir fangorn-src-new && tar -xzf fangorn-source-<new>.tar.gz -C fangorn-src-new
git fetch fangorn-src-new/fangorn.bundle 'refs/tags/*:refs/tags/*'
git diff HEAD...v<new>                   # optional: what the release changes
git merge v<new>                         # into your `local` branch
cp -R fangorn-src-new/packages .         # the new build inputs
make bundle STAGE=images
```

## Rebuilding on the shipped image

The full build downloads every Python and npm package, so it needs the mirrors
above. Without them you can still rebuild the `python` and `ui` images with
changes to the platform's own code, on top of the images we shipped. The
rebuild uses no network and installs no third-party package. It runs `docker buildx build`
on the docker-driver builder of your current Docker context, which sees the
images you loaded, so it needs Docker with the Buildx plugin, run by a user in
the `docker` group. To rebuild an image for another architecture than the
machine's, such as `linux/amd64` on an arm64 laptop, Docker also needs QEMU
emulation (binfmt) for that platform.

A change that a source-only rebuild can't make is refused inside the build,
before anything is installed, and the build output ends with the reason. Those
changes need the full build against your mirrors.

### On a cluster of your own

A cluster installed from [Installing on your own Kubernetes](own-cluster.md),
k3s included, pulls from your registry, so the rebuild pushes the new image
there. Run every command from `~/fangorn`. It holds the repository at the
release you installed, the `Makefile` with the `rebuild-from-bundle` target,
and your `site/` files. The machine needs `make`, and Docker with the Buildx
plugin.

Step 2 of that page loaded the images a rebuild starts from into your registry,
and left them in the machine's Docker under the same names, so there is nothing
to `docker load`. The rebuild pulls any that are missing, with that step's
`docker login`.

1. Make your change on a branch of your own and commit it, so that an upgrade
   can merge the next release into it. Leave the files the
   [rebuild stamp](#the-rebuild-stamp) covers as they are, and add any new
   file with `git add` before you commit:

    ```bash
    cd ~/fangorn
    git switch -c local    # for a later change: git switch local
    # make your change, then:
    git commit -a -m "Our change"
    ```

2. Rebuild each image you changed and push it. Use a new tag for each rebuild,
   so the nodes pull it. The python rebuild takes about a minute and the ui
   one a few:

    ```bash
    source site/env.sh
    make rebuild-from-bundle IMAGE=python \
      BASE="$REGISTRY/fangorn-$ENV_NAME-python:prod" \
      TAG="$REGISTRY/fangorn-$ENV_NAME-python:site-1" PUSH=1
    make rebuild-from-bundle IMAGE=ui \
      BASE="$REGISTRY/fangorn-$ENV_NAME-ui:prod" DEPS="$REGISTRY/fangorn-$ENV_NAME-ui:dev" \
      TAG="$REGISTRY/fangorn-$ENV_NAME-ui:site-1" PUSH=1
    ```

3. Set each new tag in `site/global.yaml`, with the line for each image you
   rebuilt. Then run [step 10 of that page](own-cluster.md#10-install-the-platform)
   again: it installs the platform chart, the only chart that reads these tags.

    ```bash
    yq -i '.global.pythonImageTag = "site-1"' site/global.yaml
    yq -i '.global.uiImageTag = "site-1"' site/global.yaml
    ```

The tags stay in `site/global.yaml`, so every later run of that page's steps
keeps them. To go back to the shipped images, run
`yq -i 'del(.global.pythonImageTag, .global.uiImageTag)' site/global.yaml` and
step 10 again.

#### Carrying a change to a new release

Once the [Upgrading](own-cluster.md#upgrading) block of that page has checked
out the new release and loaded its images, merge the release into your branch:

```bash
cd ~/fangorn
source site/env.sh
git switch local
git merge "v$VERSION"
```

Then rebuild and set the tag as in steps 2 and 3 above, with a new tag such as
`site-2`. The upgrade's run of steps 7 to 12 rolls it out.

### The sequence

For EKS, a k3s node with no registry, or any other setup:

1. Load the bundle's images into your registry with `install.sh`, as in
   [Unbundling on its own](air-gapped.md#unbundling-on-its-own). For a registry
   that isn't the environment's ECR, add `--registry <registry>`. The images a
   rebuild starts from land here:

    | Tarball | Image in your registry |
    |---|---|
    | `fangorn-python-prod-<version>.tar.gz` | `<registry>/fangorn-<env>-python:prod` |
    | `fangorn-ui-prod-<version>.tar.gz` | `<registry>/fangorn-<env>-ui:prod` |
    | `fangorn-ui-dev-<version>.tar.gz` | `<registry>/fangorn-<env>-ui:dev` |

    The UI rebuild takes its `node_modules` from the `dev` image, so load that
    tarball too, even though a deployment never runs it. `install.sh` also
    leaves each image in the machine's Docker under its registry name, so a
    rebuild on that machine has nothing to load.

2. Check out the same release as the images, as in [Unpack](#1-unpack), and make
   your change. Leave the files the [rebuild stamp](#the-rebuild-stamp) covers
   as they are.

3. From the repository root, whose `Makefile` has the `rebuild-from-bundle`
   target, rebuild each image you changed and push it:

    ```bash
    make rebuild-from-bundle IMAGE=python \
      BASE=<registry>/fangorn-<env>-python:prod \
      TAG=<registry>/fangorn-<env>-python:site-1 PUSH=1

    make rebuild-from-bundle IMAGE=ui \
      BASE=<registry>/fangorn-<env>-ui:prod DEPS=<registry>/fangorn-<env>-ui:dev \
      TAG=<registry>/fangorn-<env>-ui:site-1 PUSH=1
    ```

    `BASE` is the prod image we shipped, `DEPS` the UI's `dev` image, and `TAG`
    the image to build. Use a new tag for each rebuild, so the nodes pull it.
    Each command builds `docker/<image>/Dockerfile.overlay` with
    `docker buildx build --builder "$(docker context show)" --load --network none --progress plain`,
    for the platform of `BASE`, and pushes `TAG` with your `docker login`. For
    the environment's ECR, log in first:

        ```bash
        aws ecr get-login-password --region <region> \
          | docker login --username AWS --password-stdin <registry>
        ```

    An image named without a registry is never pulled, so load it first.
    `docker load` of the tarballs gives `fangorn-python:prod`, `fangorn-ui:prod`
    and `fangorn-ui:dev`; use those names for `BASE` and `DEPS`.

4. Roll out the new tag. Set only the tag of each image you rebuilt.

    - On a cluster you install with your own values files, k3s that pulls from
      a registry included, set `global.pythonImageTag: site-1` and
      `global.uiImageTag: site-1` there and run the platform chart's
      `helm upgrade` again. The tags live in that file, so they stay for every
      later upgrade. [On a cluster of your own](#on-a-cluster-of-your-own)
      shows this for a cluster installed from own-cluster.md.
    - On EKS, deployed with `make bootstrap-env`, the tag has to be in the
      environment's ECR repository (`fangorn-<env>-python` or
      `fangorn-<env>-ui`). Redeploy just the platform chart, with the tags used
      as given:

        ```bash
        TARGET=<env> PYTHON_IMAGE_TAG=site-1 UI_IMAGE_TAG=site-1 make deploy-aws PHASE=fangorn
        ```

        Pass the same tags on every later deploy, or the deploy goes back to
        the shipped image.

    - On a k3s node with no registry, load the tarballs with `docker load`,
      not `install.sh --k3s`: the rebuild reads its images from Docker, and
      `install.sh --k3s` puts them in k3s's containerd. Give `TAG` the
      repository your values file names, and use `IMPORT_K3S=1` in place of
      `PUSH=1`. That imports the rebuilt image into the node's containerd with
      `sudo k3s ctr images import`, so it needs root.

    A local `make dev` cluster needs no rebuild: it hot-reloads your checkout
    into the dev images, and setting `global.pythonImageTag` there silently
    breaks hot reload.

### What the Python rebuild does

The shipped `fangorn-python` image has every dependency installed, including
the setuptools that the platform's packages build with. Our build pins that
version for every wheel (`build-constraint-dependencies` in the root
`pyproject.toml`). The rebuild builds each of those packages (`fangorn-heartwood`,
`fangorn-warden`, `fangorn-entmoot`, `fangorn-xylem`, `fangorn-roots-core`, the
`fangorn-roots-<domain>` packages and `fangorn-roots-geospatial-science`) into a
wheel from your checkout, with that setuptools and no network. Then pip, set up from the
interpreter's own bundled wheel, reinstalls those wheels with no index and no
dependencies, and is removed again in the same step, so the image still has no
pip. The packaging
rules in each `pyproject.toml` decide what ships, as in a full build: a new
`SKILL.md` or prompt file that a package-data glob matches is included,
`fangorn.roots.geospatial.science._experiment` stays out, and a deleted subpackage leaves
nothing behind. Last, it runs the full build's check that every DuckDB
extension loads.

It also has guards of its own. It refuses a wheel whose project name,
dependencies, extras, supported Python versions, console scripts or entry
points differ from the installed ones; a changed `[tool.uv]` sources or
workspace table; a new or removed project under `src/`; a `build-backend`
other than `setuptools.build_meta`; and a build requirement that the image's
setuptools doesn't satisfy. Any change under `packages/roots/geospatial/science` or
`packages/roots/mlops/fangorn/roots/mlops/predictor` is refused too, with the paths that differ: the
predictor image runs that code and keeps its own tag, so a change there needs
the full build. The spark image carries `src/heartwood` as well; a heartwood
change reaches it only through a full rebuild of that image.

### What the UI rebuild does

The shipped `fangorn-ui` image holds the compiled Next.js server and none of
the `node_modules` a build needs. The `fangorn-ui:dev` image has them, with the
`package.json` and `package-lock.json` they were installed from. The rebuild
runs `npm run build` on your checkout with those `node_modules`, on the Node.js
the shipped image runs. Then it removes the shipped app and puts the new build
in its place, so no file from the previous build is left behind. The new image
is the shipped one plus a layer with the new app.

Its own guards refuse a `package.json` or `package-lock.json` that differs from
the `dev` image's, and a `package.json` under `packages/ui/` that is new, is
gone, or has a name, dependencies or `bin` other than what `package-lock.json`
records.

### The rebuild stamp

Each prod image we ship carries a `fangorn.rebuild-stamp` label, a hash over
the tracked files that a source-only rebuild can't change. Both rebuilds
compute it again from your checkout and refuse a stamp that differs, so a
checkout with an edited Dockerfile, say, can't be rebuilt this way, and neither
can an image from a release without the label. Files that git doesn't track,
such as your own CAs in `docker/ca/`, don't count. A rebuilt image keeps its
base's label, so you can rebuild it again the same way.

| Image | What the stamp covers |
|---|---|
| `python` | `uv.lock`, `packages/infrastructure/scripts/fetch-build-inputs.sh`, `packages/infrastructure/docker/python/Dockerfile`, `packages/infrastructure/docker/python/Dockerfile.base`, `packages/infrastructure/docker/build-sources.sh` |
| `ui` | `package.json`, `package-lock.json`, `packages/infrastructure/docker/ui/Dockerfile`, `packages/infrastructure/docker/ui/Dockerfile.base`, `packages/infrastructure/docker/build-sources.sh` |

`sh packages/infrastructure/scripts/rebuild-stamp.sh --inputs <image>` lists
them, and without `--inputs` prints the stamp itself.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `invalid peer certificate` (uv), `Certificate verification failed` (apt), `SELF_SIGNED_CERT_IN_CHAIN` or `UNABLE_TO_GET_ISSUER_CERT_LOCALLY` (npm) | a mirror's TLS certificate is not trusted | add its CA to `docker/ca/`; for PyPI only, `PIP_TRUSTED_HOST` also works |
| `Hash mismatch` (uv) or `EINTEGRITY` (npm) | the mirror served a different file than the lockfile names | have the mirror proxy the public index unchanged |
| `fetch-build-inputs.sh: cannot download ...` | the clone has no build inputs for this release: they were not copied, or come from another release | `cp -R fangorn-src/packages .` from the bundle of the tag you checked out |

## For maintainers: making the source bundle

```bash
make bundle STAGE=source
```

The bundle is the checked-out commit, so commit everything first. Run it from a
full clone, because a git bundle of a shallow clone cannot be cloned. If the
commit has no `v<version>` tag yet, the command creates one; push it so you can
tell later which commit a recipient has. Build inputs are downloaded for
`--platform` (default `linux/amd64`) rather than the architecture of the machine
running the command.

Any new build-time download goes in
`packages/infrastructure/scripts/fetch-build-inputs.sh`. A download inside a
Dockerfile would break builds on a machine with no internet access.
