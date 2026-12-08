#!/usr/bin/env bash
# Build portable installer bundles for air-gapped deployment.
#
# Produces stage-specific tarballs that can be transferred independently to an
# air-gapped environment with EKS + ECR. Each stage can be built and shipped
# separately as needed.
#
# Usage:
#   ./packages/infrastructure/scripts/bundle.sh <stage> [options]
#
# Stages:
#   images       - First-party container images (fangorn-python, fangorn-ui, etc.)
#   operators    - Operator container images + Helm charts (Envoy, cert-manager, etc.)
#                  + plain-manifest operator files (the Keycloak Operator)
#   charts       - First-party Helm charts + cluster configs
#   dev-infra    - Local data/auth operand images (CNPG postgresql, keycloak, valkey)
#   source       - The repo as a git bundle + build inputs, to build images
#                  without us (docs/deployment/build-from-source.md); not in "all"
#   all          - Build all stages
#
# Options:
#   --env <name>       - An environment in this repository: the profile is its
#                        clusters/<name>/ files, and the charts bundle also
#                        carries its overlay and config/deployments/<name>.yaml
#                        (what deploy-aws.sh needs). Without it the bundle is
#                        for any cluster: the profile is components.yaml, and
#                        the charts bundle carries the charts, components.yaml
#                        and clusters/local.
#   --output-dir <dir> - Output directory (default: ./dist/)
#   --platform <arch>  - Target platform (default: linux/amd64)
#   --skip-build       - Skip building images (use existing local images)
#   --dev-only         - images stage: only dev targets
#   --prod-only        - images stage: only prod targets
#   --profile <p>      - lite|full. "lite" omits the MLOps + streaming
#                        artifacts (predictor/kserve/spark/flink images and
#                        charts) for a smaller bundle that deploys the core
#                        platform only. Default: the `features` map of the
#                        files the deploy reads (components.yaml, then the
#                        --env cluster's global.yaml and values.yaml), so
#                        bundle and deploy can't disagree.
#
# Environment variables:
#   VERSION_OVERRIDE   - Force a specific version instead of git-derived
#   PLATFORM           - Target platform (default: linux/amd64)
#
# Output:
#   dist/fangorn-<name>-<target>-<version>.tar.gz  (images stage — one per image,
#                                                   e.g. fangorn-python-prod-0.3.12.tar.gz)
#   dist/fangorn-operators-<version>.tar.gz    (operators stage)
#   dist/fangorn-charts-<version>.tar.gz       (charts stage; with --env,
#                                              fangorn-charts-<env>-<version>)
#   dist/fangorn-dev-infra-<version>.tar.gz    (dev-infra stage)
#   dist/fangorn-source-<version>.tar.gz       (source stage)
#
# On the air-gapped side, use install.sh to load the images, operators, charts
# and dev-infra tarballs into ECR. The source tarball is unpacked and cloned
# instead (docs/deployment/build-from-source.md).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
INFRA_DIR="$REPO_ROOT/packages/infrastructure"
VERSIONS_FILE="$INFRA_DIR/operator-versions.env"

# shellcheck source=../operator-versions.env
source "$VERSIONS_FILE"
# Image + chart inventories (IMAGES/CHARTS arrays and lookup helpers) —
# single source of truth shared with mirror-*.sh and CDK's ecr-stack.ts.
# shellcheck source=_manifest-lib.sh
source "$SCRIPT_DIR/_manifest-lib.sh"
# load_source_args: the operator's package sources as --build-args.
# shellcheck source=_build-sources-lib.sh
source "$SCRIPT_DIR/_build-sources-lib.sh"
# Deployment-profile reader (feature_enabled) — the same features map the
# charts, install-operators.sh, and the integration suite read.
# shellcheck source=_features-lib.sh
source "$SCRIPT_DIR/_features-lib.sh"

STAGE="${1:-}"
shift || true

ENV_NAME=""
OUTPUT_DIR="$REPO_ROOT/dist"
PLATFORM="${PLATFORM:-linux/amd64}"
SKIP_BUILD=false
INCLUDE_DEV=true
INCLUDE_PROD=true
PROFILE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env)         ENV_NAME="$2"; shift ;;
    --output-dir)  OUTPUT_DIR="$2"; shift ;;
    --platform)    PLATFORM="$2"; shift ;;
    --skip-build)  SKIP_BUILD=true ;;
    --dev-only)    INCLUDE_PROD=false ;;
    --prod-only)   INCLUDE_DEV=false ;;
    --profile)     PROFILE="$2"; shift ;;
    *) echo "Unknown option: $1"; exit 1 ;;
  esac
  shift
done

if [[ -n "$PROFILE" && "$PROFILE" != "lite" && "$PROFILE" != "full" ]]; then
  echo "Error: --profile must be 'lite' or 'full' (got '$PROFILE')" >&2
  exit 1
fi

if [[ -n "$ENV_NAME" && ! -d "$INFRA_DIR/clusters/${ENV_NAME}" ]]; then
  echo "Error: no cluster overlay at clusters/${ENV_NAME}. Scaffold it with" >&2
  echo "       'TARGET=${ENV_NAME} make new-env', pass the right --env, or leave" >&2
  echo "       --env out for a bundle for any cluster." >&2
  exit 1
fi

# The profile's files: what the deploy layers for the environment, or
# components.yaml alone for a bundle for any cluster.
FEATURES_FILES=()
while IFS= read -r file; do FEATURES_FILES+=("$file"); done < <(
  if [[ -n "$ENV_NAME" ]]; then
    cluster_values_files "$INFRA_DIR" "$ENV_NAME"
  else
    echo "$INFRA_DIR/config/components.yaml"
  fi | features_values_files "$INFRA_DIR"
)

# Should this artifact (by manifest/image name) go in the bundle for the chosen
# profile? artifact_in_profile lives in _features-lib.sh so bundle.sh and its
# tests exercise the exact same classification — no duplicated logic to drift.
artifact_included() { artifact_in_profile "$1" "$PROFILE"; }

if [[ -z "$STAGE" ]]; then
  echo "Usage: $0 <stage> [options]"
  echo ""
  echo "Stages:"
  echo "  images       First-party container images (dev + prod)"
  echo "  operators    Operator images + charts"
  echo "  charts       First-party Helm charts + cluster configs"
  echo "  dev-infra    Local data/auth operand images (CNPG postgresql, keycloak, valkey)"
  echo "  dev-env      Dev environment image + setup script (for air-gapped EC2)"
  echo "  source       Repo git bundle + build inputs, to build images yourself"
  echo "  all          Build all stages"
  echo ""
  echo "Options:"
  echo "  --env <name>       An environment in this repository (default: none,"
  echo "                     a bundle for any cluster)"
  echo "  --output-dir <dir> Output directory (default: ./dist/)"
  echo "  --platform <arch>  Target platform (default: linux/amd64)"
  echo "  --skip-build       Skip building images (use pre-built)"
  echo "  --dev-only         Only dev images"
  echo "  --prod-only        Only prod images"
  echo "  --profile <p>      lite|full — lite omits mlops+streaming artifacts"
  echo "                     (default: the features the deploy reads)"
  exit 1
fi

VERSION="$("$SCRIPT_DIR/version.sh")"
mkdir -p "$OUTPUT_DIR"

# version.sh falls back to 0.0.0-g<sha>/-unknown when it can't read git tags, which
# happens on a builder without a usable .git (a source tarball, or an rsync that
# excluded it — note a git WORKTREE's .git is a pointer file, so copying it does
# not help). The bundle still builds and installs, but every tarball is stamped
# with a placeholder, so two different builds are indistinguishable and
# install.sh's "newest bundle" sort is meaningless. Say so once, loudly.
if [[ "$VERSION" == 0.0.0-* ]]; then
  echo "WARNING: no git version tags reachable — bundling as '$VERSION'." >&2
  echo "         Set VERSION_OVERRIDE=<version> to stamp a real one." >&2
fi

# Abort with a diagnostic message.
die() {
  echo "Error: $*" >&2
  exit 1
}

# Download what no package mirror serves, for the target platform. A no-op when
# the inputs are already present (an unpacked source bundle).
fetch_build_inputs() {
  sh "$SCRIPT_DIR/fetch-build-inputs.sh" --platform "$PLATFORM"
}


check_prereqs() {
  local required=("$@")
  local missing=()
  for cmd in "${required[@]}"; do
    if ! command -v "$cmd" &>/dev/null; then
      missing+=("$cmd")
    fi
  done
  if [[ ${#missing[@]} -gt 0 ]]; then
    echo "Error: Missing required tools: ${missing[*]}"
    exit 1
  fi
}

# Remove a staging dir best-effort. skopeo runs rootful on some hosts and writes
# root-owned OCI blobs, so a plain `rm -rf` fails with EPERM. Fall back to sudo
# when available. Cleanup must never fail the build — the artifact is already
# written by the time the RETURN trap fires, so swallow any residual error.
cleanup_staging() {
  local dir="$1"
  [[ -z "$dir" || ! -d "$dir" ]] && return 0
  rm -rf "$dir" 2>/dev/null && return 0
  sudo -n rm -rf "$dir" 2>/dev/null || true
  return 0
}

header() {
  echo ""
  echo "═══════════════════════════════════════════════════════════════════════════════"
  echo "  $1"
  echo "═══════════════════════════════════════════════════════════════════════════════"
  echo "  Version:  $VERSION"
  echo "  Platform: $PLATFORM"
  echo "═══════════════════════════════════════════════════════════════════════════════"
  echo ""
}

# The images a site rebuilds offline on (rebuild-from-bundle.sh), which carry the
# fangorn.rebuild-stamp label: the python and ui prod images, and the ui dev
# image whose node_modules the UI rebuild uses.
rebuild_stamped() {
  case "$1:$2" in
    python:prod|ui:prod|ui:dev) return 0 ;;
  esac
  return 1
}

stage_images() {
  check_prereqs docker
  header "Bundle: First-Party Images (per-image tarballs)"

  local images_env="$INFRA_DIR/first-party-images.env"
  if [[ ! -f "$images_env" ]]; then
    die "Missing $images_env — cannot determine image inventory"
  fi

  # Define images: name:target:dockerfile
  local -a images=()
  while IFS='=' read -r key value; do
    [[ -z "$key" || "$key" == \#* ]] && continue
    if [[ "$key" == *_DOCKERFILE ]]; then
      local img_name="${key#IMAGE_}"
      img_name="${img_name%_DOCKERFILE}"
      img_name="$(echo "$img_name" | tr '[:upper:]' '[:lower:]')"
      # Skip images whose subsystem is off in this profile (predictor→mlops,
      # spark/flink→streaming). python/ui are core and always included.
      if ! artifact_included "$img_name"; then
        echo "Skipping fangorn-${img_name} ($(artifact_feature "$img_name") disabled)"
        continue
      fi
      local dockerfile="$REPO_ROOT/$value"
      local targets_key="IMAGE_$(echo "$img_name" | tr '[:lower:]' '[:upper:]')_TARGETS"
      local targets
      targets=$(grep "^${targets_key}=" "$images_env" | cut -d= -f2)

      if [[ "$INCLUDE_DEV" == "true" && "$targets" == *dev* ]]; then
        images+=("${img_name}:dev:${dockerfile}")
      fi
      if [[ "$INCLUDE_PROD" == "true" && "$targets" == *prod* ]]; then
        images+=("${img_name}:prod:${dockerfile}")
      fi
    fi
  done < "$images_env"

  if [[ "$SKIP_BUILD" == "false" ]]; then
    fetch_build_inputs
    load_source_args
    local built_bases=""
    for entry in "${images[@]}"; do
      IFS=: read -r name target dockerfile <<< "$entry"
      # Build the deps base first if this image layers on one. The Makefile
      # encodes this as a target dependency (build-python-dev: build-python-base);
      # here it is derived from the Dockerfile.base sibling, so a new image with a
      # split base needs no extra wiring. Without it a machine that has never run
      # `make dev` fails on `FROM fangorn-<name>-base:local` with docker's
      # "pull access denied" — which reads as a registry auth problem, not a
      # missing local build.
      local base_df="${dockerfile}.base"
      if [[ -f "$base_df" && "$built_bases" != *" ${name} "* ]]; then
        echo "Building fangorn-${name}-base:local (deps — slow first time, cached after)..."
        docker buildx build --platform "$PLATFORM" ${SOURCE_ARGS[@]+"${SOURCE_ARGS[@]}"} \
          -t "fangorn-${name}-base:local" -f "$base_df" "$REPO_ROOT" --load
        built_bases+=" ${name} "
      fi
      local -a stamp_args=()
      if rebuild_stamped "$name" "$target"; then
        stamp_args=(--build-arg "REBUILD_STAMP=$(sh "$SCRIPT_DIR/rebuild-stamp.sh" "$name")")
      fi
      echo "Building fangorn-${name}:${target}..."
      docker buildx build --platform "$PLATFORM" --target "$target" ${SOURCE_ARGS[@]+"${SOURCE_ARGS[@]}"} \
        ${stamp_args[@]+"${stamp_args[@]}"} \
        -t "fangorn-${name}:${target}" -f "$dockerfile" "$REPO_ROOT" --load
    done
  fi

  echo ""
  for entry in "${images[@]}"; do
    IFS=: read -r name target _ <<< "$entry"
    local image_tag="fangorn-${name}:${target}"
    if rebuild_stamped "$name" "$target"; then
      local label expected
      label="$(docker image inspect "$image_tag" --format '{{index .Config.Labels "fangorn.rebuild-stamp"}}')"
      expected="$(sh "$SCRIPT_DIR/rebuild-stamp.sh" "$name")"
      if [[ "$label" != "$expected" ]]; then
        die "$image_tag carries rebuild stamp '${label}', not this checkout's '${expected}',
       so a site couldn't rebuild it offline. Build it from this checkout (no --skip-build)."
      fi
    fi
    local output="$OUTPUT_DIR/fangorn-${name}-${target}-${VERSION}.tar.gz"
    echo "Saving $image_tag → $(basename "$output")..."
    docker save "$image_tag" | gzip > "$output"
    echo "  $(du -sh "$output" | cut -f1)"
  done

  echo ""
  echo "Image bundles:"
  # `|| true`: the dev glob matches nothing under --prod-only, and set -e would
  # otherwise fail the stage after the tarballs are already written.
  ls -lh "$OUTPUT_DIR"/fangorn-*-{dev,prod}-*.tar.gz 2>/dev/null || true
}

# operator_image_to <skopeo destination> <name>
# Copies an operator-images.manifest image for PLATFORM from its registry. An
# image with a docker/third-party/<name>/ Dockerfile is built from it instead,
# on a fresh pull of the upstream image, so its OS packages are current.
operator_image_to() {
  local dest="$1" name="$2" tag
  tag="$(image_tag "$name")"
  if image_build_dir "$name" >/dev/null; then
    local ref
    ref="fangorn-third-party/${name}:$(image_ship_tag "$name")" || return 1
    build_image "$name" "$ref" --platform "$PLATFORM" --pull --no-cache 2>&1 \
      && skopeo copy "docker-daemon:${ref}" "$dest" 2>&1
  else
    # Both overrides are required: without --override-os, skopeo resolves the
    # *host* OS and every pull fails on a macOS/Windows workstation.
    skopeo copy --override-os "${PLATFORM%%/*}" --override-arch "${PLATFORM##*/}" \
      "docker://$(image_source "$name"):${tag}" "$dest" 2>&1
  fi
}

stage_operators() {
  check_prereqs helm skopeo docker
  header "Bundle: Operator Images + Charts"

  local staging
  staging=$(mktemp -d)
  trap 'cleanup_staging "$staging"' RETURN
  mkdir -p "$staging"/{images,charts,files}

  # Operator images via skopeo → OCI layout. Inventory comes from
  # operator-images.manifest (IMAGES array via _manifest-lib.sh).
  # The name → ECR repo mapping is embedded in manifest.json so install.sh
  # can push without needing a repo checkout on the air-gapped side.
  echo "Pulling operator images..."
  local -a failed_images=()
  local images_json="{}"
  local entry name src tag ecr_repo
  for entry in "${IMAGES[@]}"; do
    IFS='|' read -r name src tag ecr_repo <<< "$entry"
    if ! artifact_included "$name"; then
      echo "  skip $name ($(artifact_feature "$name") disabled)"
      continue
    fi
    # A rebuilt image goes out under its ship tag, which install.sh pushes and
    # install-operators.sh and the charts' defaults reference.
    tag="$(image_ship_tag "$name")" || die "Cannot compute the ship tag of $name"
    echo "  $name ($src → $tag)..."
    mkdir -p "$staging/images/$name"
    if operator_image_to "oci:${staging}/images/${name}:${tag}" "$name"; then
      images_json=$(echo "$images_json" | jq \
        --arg name "$name" --arg tag "$tag" --arg repo "$ecr_repo" \
        '. + {($name): {tag: $tag, ecr_repo: $repo}}')
    else
      echo "    Warning: Failed to pull $name"
      failed_images+=("$name")
    fi
  done

  # A bundle missing operator images cannot install air-gapped — fail loudly
  # rather than shipping a charts-only tarball that looks successful.
  if [[ ${#failed_images[@]} -gt 0 ]]; then
    die "Failed to pull ${#failed_images[@]} operator image(s): ${failed_images[*]}"
  fi

  # Operator Helm charts. Inventory comes from operator-charts.manifest
  # (CHARTS array via _manifest-lib.sh).
  echo ""
  echo "Pulling operator Helm charts..."

  local chart_name ctype csrc cver pulled
  local -a failed_charts=()
  for entry in "${CHARTS[@]}"; do
    IFS='|' read -r chart_name ctype csrc cver <<< "$entry"
    if ! artifact_included "$chart_name"; then
      echo "  skip $chart_name ($(artifact_feature "$chart_name") disabled)"
      continue
    fi
    echo "  $chart_name ($cver)..."

    pulled=false
    case "$ctype" in
      oci)
        helm pull "$csrc" --version "$cver" -d "$staging/charts" 2>&1 && pulled=true
        ;;
      https)
        local alias="bundle-${chart_name}"
        if helm repo add "$alias" "$csrc" --force-update >/dev/null 2>&1 \
          && helm repo update "$alias" >/dev/null 2>&1 \
          && helm pull "$alias/$chart_name" --version "$cver" -d "$staging/charts" 2>&1; then
          pulled=true
        fi
        helm repo remove "$alias" >/dev/null 2>&1 || true
        ;;
      url)
        local dest="$staging/charts/${chart_name}-${cver}.tgz"
        if curl -fsSL -o "$dest" "$csrc" 2>&1; then
          pulled=true
        else
          rm -f "$dest"
        fi
        ;;
      *)
        echo "    Error: unknown chart type '$ctype'"
        ;;
    esac
    if [[ "$pulled" != true ]]; then
      echo "    Warning: Failed to pull $chart_name"
      failed_charts+=("$chart_name")
    fi
  done

  # Same rule as the images: a bundle missing an operator chart cannot install
  # air-gapped, and the gap would only surface on the disconnected host.
  if [[ ${#failed_charts[@]} -gt 0 ]]; then
    die "Failed to pull ${#failed_charts[@]} operator chart(s): ${failed_charts[*]}"
  fi

  # Operators that ship as plain manifests rather than a chart (the Keycloak
  # Operator's CRDs and kubernetes.yml). Inventory from operator-files.manifest
  # (FILES array); stored under files/<name>, the layout keycloak-operator.sh
  # reads through OPERATOR_FILES_DIR once install.sh has extracted it.
  echo ""
  echo "Pulling operator manifest files..."
  local file_name fsrc
  local -a failed_files=()
  for entry in "${FILES[@]}"; do
    IFS='|' read -r file_name fsrc <<< "$entry"
    echo "  $file_name"
    mkdir -p "$staging/files/$(dirname "$file_name")"
    if ! curl -fsSL --retry 3 -o "$staging/files/$file_name" "$fsrc"; then
      failed_files+=("$file_name")
    fi
  done
  # Same rule as the images: an operator without its manifests cannot install.
  if [[ ${#failed_files[@]} -gt 0 ]]; then
    die "Failed to download ${#failed_files[@]} operator file(s): ${failed_files[*]}"
  fi

  # Manifest — `images` carries the name→{tag, ecr_repo} map install.sh
  # uses to push; only successfully pulled images are listed.
  jq -n \
    --arg version "$VERSION" \
    --arg platform "$PLATFORM" \
    --arg created "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    --argjson images "$images_json" \
    '{stage: "operators", version: $version, platform: $platform, created: $created, images: $images}' \
    > "$staging/manifest.json"

  local output="$OUTPUT_DIR/fangorn-operators-${VERSION}.tar.gz"
  echo ""
  echo "Creating $output..."
  tar -czf "$output" -C "$staging" .
  echo "Done: $output ($(du -sh "$output" | cut -f1))"
}

stage_charts() {
  check_prereqs helm
  header "Bundle: First-Party Charts + Cluster Config"

  local staging
  staging=$(mktemp -d)
  trap 'cleanup_staging "$staging"' RETURN
  mkdir -p "$staging"/{charts,clusters}

  local helm_dir="$INFRA_DIR/helm"

  echo "Packaging Helm charts..."
  for chart in fangorn gateway observability auth fangorn-data; do
    if [[ -d "$helm_dir/$chart" ]]; then
      echo "  $chart..."
      helm package "$helm_dir/$chart" --version "$VERSION" --app-version "$VERSION" -d "$staging/charts" >/dev/null
    fi
  done

  echo ""
  echo "Copying cluster configs..."
  if [[ -n "$ENV_NAME" ]]; then
    cp -r "$INFRA_DIR/clusters/${ENV_NAME}" "$staging/clusters/${ENV_NAME}"
    echo "  clusters/${ENV_NAME}/"
    # The deployment config lives outside clusters/ (it is not a cluster
    # manifest), so it needs its own copy: deploy-aws.sh resolves the
    # environment from it.
    mkdir -p "$staging/config/deployments"
    if [[ ! -f "$INFRA_DIR/config/deployments/${ENV_NAME}.yaml" ]]; then
      die "no deployment config at config/deployments/${ENV_NAME}.yaml — the
       air-gapped side has nothing to resolve the env from. Scaffold it with
       'TARGET=${ENV_NAME} make new-env', or pass the right --env."
    fi
    cp "$INFRA_DIR/config/deployments/${ENV_NAME}.yaml" \
      "$staging/config/deployments/${ENV_NAME}.yaml"
    echo "  config/deployments/${ENV_NAME}.yaml"
  fi
  if [[ -d "$INFRA_DIR/clusters/local" && "$ENV_NAME" != "local" ]]; then
    cp -r "$INFRA_DIR/clusters/local" "$staging/clusters/local"
    echo "  clusters/local/"
  fi
  mkdir -p "$staging/config"

  # components.yaml carries the features map (the deployment profile), which the
  # charts and install-operators.sh both read — a bundle without it would deploy
  # the full platform regardless of what was bundled.
  if [[ ! -f "$INFRA_DIR/config/components.yaml" ]]; then
    die "missing config/components.yaml — it carries the feature profile the
       deploy side needs to match this bundle."
  fi
  cp "$INFRA_DIR/config/components.yaml" "$staging/config/components.yaml"
  echo "  config/components.yaml"

  cp "$VERSIONS_FILE" "$staging/"

  cat > "$staging/manifest.json" <<EOF
{
  "stage": "charts",
  "version": "$VERSION",
  "environment": "${ENV_NAME:-}",
  "created": "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
}
EOF

  local output="$OUTPUT_DIR/fangorn-charts-${ENV_NAME:+${ENV_NAME}-}${VERSION}.tar.gz"
  echo ""
  echo "Creating $output..."
  tar -czf "$output" -C "$staging" .
  echo "Done: $output ($(du -sh "$output" | cut -f1))"
}

# The images the local data and auth services run on k3s: the CloudNativePG
# Cluster operand (fangorn-data's Postgres and fangorn-auth's), Keycloak, and the
# ValkeyCluster's server. Rows of operator-images.manifest, so the source, tag
# and ECR repo cannot drift from the operators stage. The operators that run
# them ship in that stage.
DEV_INFRA_IMAGES=(cnpg-postgresql keycloak valkey)

stage_dev_infra() {
  check_prereqs docker skopeo jq
  header "Bundle: Dev Infrastructure Images"

  local staging
  staging=$(mktemp -d)
  trap 'cleanup_staging "$staging"' RETURN
  mkdir -p "$staging/images"

  # Saved under their upstream names, which install.sh retags from after
  # `docker load`; an image with a docker/third-party/ Dockerfile is the patched
  # build (operator_image_to).
  local images_json="{}"
  local name src tag ecr_repo
  for name in "${DEV_INFRA_IMAGES[@]}"; do
    src="$(image_source "$name" || true)"
    tag="$(image_tag "$name" || true)"
    ecr_repo="$(image_ecr_repo "$name" || true)"
    [[ -n "$src" && -n "$tag" ]] || die "$name is not in operator-images.manifest"
    echo "Saving $name ($src:$tag)..."
    operator_image_to "docker-archive:${staging}/images/${name}.tar:${src}:${tag}" "$name"
    images_json=$(echo "$images_json" | jq \
      --arg name "$name" --arg src "$src" --arg tag "$tag" --arg repo "$ecr_repo" \
      '. + {($name): {source: $src, tag: $tag, ecr_repo: $repo}}')
  done

  jq -n \
    --arg version "$VERSION" \
    --arg platform "$PLATFORM" \
    --arg created "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    --argjson images "$images_json" \
    '{stage: "dev-infra", version: $version, platform: $platform, created: $created, images: $images}' \
    > "$staging/manifest.json"

  local output="$OUTPUT_DIR/fangorn-dev-infra-${VERSION}.tar.gz"
  echo ""
  echo "Creating $output..."
  tar -czf "$output" -C "$staging" .
  echo "Done: $output ($(du -sh "$output" | cut -f1))"
}

stage_dev_env() {
  check_prereqs docker
  header "Bundle: Dev Environment"

  local staging
  staging=$(mktemp -d)
  trap 'cleanup_staging "$staging"' RETURN
  mkdir -p "$staging"

  local dockerfile_dev="$INFRA_DIR/docker/dev/Dockerfile"

  if [[ "$SKIP_BUILD" == "false" ]]; then
    fetch_build_inputs
    echo "Building fangorn-dev:latest..."
    docker buildx build --platform "$PLATFORM" \
      -t fangorn-dev:latest -f "$dockerfile_dev" "$REPO_ROOT" --load
  fi

  echo "Saving fangorn-dev:latest..."
  docker save fangorn-dev:latest -o "$staging/fangorn-dev.tar"

  cp "$SCRIPT_DIR/setup.sh" "$staging/setup.sh"
  chmod +x "$staging/setup.sh"

  # Include install.sh so it's available inside the container
  cp "$SCRIPT_DIR/install.sh" "$staging/install.sh"
  chmod +x "$staging/install.sh"

  cat > "$staging/manifest.json" <<EOF
{
  "stage": "dev-env",
  "version": "$VERSION",
  "platform": "$PLATFORM",
  "created": "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
}
EOF

  local output="$OUTPUT_DIR/fangorn-dev-env-${VERSION}.tar.gz"
  echo ""
  echo "Creating $output..."
  tar -czf "$output" -C "$staging" .
  echo "Done: $output ($(du -sh "$output" | cut -f1))"
}

# The checked-out commit as a git bundle tagged v<version>, plus the build inputs,
# so a recipient can build the images against their own mirrors and merge our
# later releases into their own changes (docs/deployment/build-from-source.md).
stage_source() {
  check_prereqs git
  header "Bundle: Source (git bundle + build inputs)"

  if [[ "$VERSION" == 0.0.0-* ]]; then
    die "no real version to tag the source bundle with (got '$VERSION'); set VERSION_OVERRIDE"
  fi
  if [[ "$(git -C "$REPO_ROOT" rev-parse --is-shallow-repository)" == "true" ]]; then
    die "shallow clone — a git bundle of it cannot be cloned; run 'git fetch --unshallow' first"
  fi
  if [[ -n "$(git -C "$REPO_ROOT" status --porcelain --untracked-files=no)" ]]; then
    die "uncommitted changes — the source bundle is the checked-out commit; commit first"
  fi
  local tag="v${VERSION}"
  if git -C "$REPO_ROOT" rev-parse -q --verify "refs/tags/${tag}" >/dev/null \
    && [[ "$(git -C "$REPO_ROOT" rev-parse "${tag}^{commit}")" != "$(git -C "$REPO_ROOT" rev-parse HEAD)" ]]; then
    die "tag ${tag} exists on another commit"
  fi

  fetch_build_inputs

  if ! git -C "$REPO_ROOT" rev-parse -q --verify "refs/tags/${tag}" >/dev/null; then
    git -C "$REPO_ROOT" tag "$tag"
    echo "Tagged HEAD ${tag}. Push it to record what was shipped: git push origin ${tag}"
  fi

  local staging
  staging=$(mktemp -d)
  trap 'cleanup_staging "$staging"' RETURN

  git -C "$REPO_ROOT" bundle create "$staging/fangorn.bundle" "$tag"
  local inputs="packages/infrastructure/docker/build-inputs/${PLATFORM/\//_}"
  mkdir -p "$staging/$(dirname "$inputs")"
  cp -R "$REPO_ROOT/$inputs" "$staging/$inputs"

  cat > "$staging/manifest.json" <<EOF
{
  "stage": "source",
  "version": "$VERSION",
  "tag": "$tag",
  "platform": "$PLATFORM",
  "created": "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
}
EOF

  local output="$OUTPUT_DIR/fangorn-source-${VERSION}.tar.gz"
  echo ""
  echo "Creating $output..."
  # COPYFILE_DISABLE: macOS tar would otherwise add a ._<name> AppleDouble file
  # beside every input, and those would be copied into the images.
  COPYFILE_DISABLE=1 tar -czf "$output" -C "$staging" .
  echo "Done: $output ($(du -sh "$output" | cut -f1))"
}

case "$STAGE" in
  images)    stage_images ;;
  operators) stage_operators ;;
  charts)    stage_charts ;;
  dev-infra) stage_dev_infra ;;
  dev-env)   stage_dev_env ;;
  source)    stage_source ;;
  all)
    stage_images
    stage_operators
    stage_charts
    stage_dev_infra
    stage_dev_env
    echo ""
    echo "═══════════════════════════════════════════════════════════════════════════════"
    echo "  All bundles complete. Contents of $OUTPUT_DIR:"
    echo "═══════════════════════════════════════════════════════════════════════════════"
    ls -lh "$OUTPUT_DIR"/fangorn-*.tar.gz 2>/dev/null
    echo "═══════════════════════════════════════════════════════════════════════════════"
    ;;
  *)
    echo "Unknown stage: $STAGE"
    echo "Valid stages: images, operators, charts, dev-infra, dev-env, source, all"
    exit 1
    ;;
esac
