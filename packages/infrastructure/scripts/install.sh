#!/usr/bin/env bash
# Load bundled artifacts into a private registry for air-gapped deployment.
#
# Runs in an air-gapped environment with no public internet. Reads bundle
# tarballs produced by bundle.sh and pushes images + charts into the
# environment's private ECR registry, or into any other OCI registry named with
# --registry.
#
# Usage:
#   ./install.sh <env-name> [stages...] [options]
#
# Arguments:
#   env-name     - Required: Target environment (must match ECR repo naming)
#   stages       - Optional: Which bundles to load (default: all found in current dir)
#                  images, operators, charts, dev-infra
#
# Options:
#   --bundle-dir <dir>  - Directory containing bundle tarballs (default: current dir)
#   --files-dir <dir>   - Where to extract the operators bundle's plain-manifest
#                         operator files (default: <bundle-dir>/operator-files);
#                         export OPERATOR_FILES_DIR=<dir> for install-operators.sh
#   --registry <host>   - Push to this registry (host[/path]) instead of the
#                         environment's ECR. A non-ECR registry gets no aws calls:
#                         log docker, helm and skopeo in to it first.
#   --k3s               - Loading into local k3s (use ctr import instead of ECR push)
#   --dry-run           - Print what would be done without executing
#
# Environment variables:
#   AWS_ACCOUNT   - AWS account ID (auto-detected if not set; ECR only)
#   AWS_REGION    - AWS region (required for ECR; unused otherwise)
#   AWS_PROFILE   - AWS SSO/named profile (not defaulted; unset uses ambient creds)
#   ECR_REGISTRY  - Registry to use when --registry is not given (default:
#                   <account>.dkr.ecr.<region>.<ECR_DOMAIN>)
#
# Prerequisites:
#   - AWS CLI configured with ECR access (ECR only)
#   - Docker (for docker load + push)
#   - Helm CLI (for chart push)
#   - skopeo (for operator image push)
#
# A registry is ECR when its host is one of ECR's registry endpoints
# (<acct>.dkr.ecr.*, .dkr.ecr-fips.*, .dkr-ecr.*, .dkr-ecr-fips.*). Any other
# registry is non-ECR: the script skips the ECR login and the ECR repository
# checks and relies on the logins already in place (docker login, helm registry
# login, skopeo login). It never takes a password. Repositories are named as in
# ECR (fangorn-<env>-<image>, fangorn-<env>/<operator image>,
# fangorn-<env>-helm/<chart>); a registry that does not create them on push needs
# them created first. The charts and install-operators.sh read that layout
# back from global.imageRegistry: <registry>/fangorn-<env>
# (docs/deployment/own-cluster.md); deploy-aws.sh deploys from the
# environment's ECR only.
#
# Examples:
#   # Load everything into prod ECR
#   ./install.sh prod
#
#   # Load just images (incremental deploy)
#   ./install.sh prod images
#
#   # Load everything into an Artifactory registry you are logged in to
#   ./install.sh prod --registry artifactory.example.com/fangorn
#
#   # Load into a developer's local k3s (runs sudo k3s ctr)
#   ./install.sh local --k3s


set -euo pipefail

ENV_NAME="${1:-}"
shift || true

STAGES=()
BUNDLE_DIR="."
FILES_DIR=""
REGISTRY=""
K3S_MODE=false
DRY_RUN=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bundle-dir)  BUNDLE_DIR="$2"; shift ;;
    --files-dir)   FILES_DIR="$2"; shift ;;
    --registry)    REGISTRY="$2"; shift ;;
    --k3s)         K3S_MODE=true ;;
    --dry-run)     DRY_RUN=true ;;
    images|operators|charts|dev-infra)
      STAGES+=("$1") ;;
    *) echo "Unknown option: $1"; exit 1 ;;
  esac
  shift
done

if [[ -z "$ENV_NAME" ]]; then
  echo "Usage: $0 <env-name> [stages...] [options]"
  echo ""
  echo "Load bundled artifacts into a private registry for air-gapped deployment."
  echo ""
  echo "Stages: images, operators, charts, dev-infra"
  echo ""
  echo "Options:"
  echo "  --bundle-dir <dir>  Directory with bundle tarballs (default: .)"
  echo "  --files-dir <dir>   Extract operator manifest files here"
  echo "                      (default: <bundle-dir>/operator-files)"
  echo "  --registry <host>   Push here instead of the environment's ECR; for a"
  echo "                      non-ECR registry, log docker/helm/skopeo in first"
  echo "  --k3s               Import to local k3s instead of ECR"
  echo "  --dry-run           Print actions without executing"
  echo ""
  echo "Examples:"
  echo "  $0 prod                    # Load all bundles into prod ECR"
  echo "  $0 prod images             # Load only image bundle"
  echo "  $0 prod --registry artifactory.example.com/fangorn"
  echo "  $0 local --k3s             # Import everything into local k3s"
  exit 1
fi

AWS_REGION="${AWS_REGION:-}"
FILES_DIR="${FILES_DIR:-$BUNDLE_DIR/operator-files}"
# Absolute, because the printed OPERATOR_FILES_DIR is used from another cwd.
[[ "$FILES_DIR" == /* ]] || FILES_DIR="$PWD/$FILES_DIR"
OPERATOR_FILES_EXTRACTED=false

# Copy of the naming functions in _ecr-lib.sh — install.sh ships alone inside a
# bundle, so it cannot source the lib. tests/test_standalone_ecr_scripts.py keeps
# the copies identical, and install-operators.sh reads the same layout back.
resolve_aws_partition() {
    local region="$1"

    if [[ -n "${AWS_PARTITION:-}" ]]; then
        echo "$AWS_PARTITION"
        return
    fi

    case "$region" in
        us-gov-*)  echo "aws-us-gov" ;;
        us-isob-*) echo "aws-iso-b" ;;
        us-iso-*)  echo "aws-iso" ;;
        *)         echo "aws" ;;
    esac
}

resolve_ecr_domain() {
    local region="$1"

    if [[ -n "${ECR_DOMAIN:-}" ]]; then
        echo "$ECR_DOMAIN"
        return
    fi

    # aws and aws-us-gov share amazonaws.com; the ISO partitions differ.
    case "$(resolve_aws_partition "$region")" in
        aws-iso)   echo "c2s.ic.gov" ;;
        aws-iso-b) echo "sc2s.sgov.gov" ;;
        *)         echo "amazonaws.com" ;;
    esac
}

fangorn_image_prefix() {
    echo "$1/fangorn-$2"
}

fangorn_third_party_repo() {
    echo "fangorn-$1/$2"
}

fangorn_first_party_image() {
    echo "$1/fangorn-$2-$3"
}

fangorn_chart_repo() {
    echo "fangorn-$1-helm"
}

fangorn_chart_repository() {
    echo "oci://$1/$(fangorn_chart_repo "$2")"
}

fangorn_chart_repository_for_prefix() {
    echo "oci://$1-helm"
}

is_ecr_registry() {
  case "${1%%/*}" in
    *.dkr.ecr.*|*.dkr.ecr-fips.*|*.dkr-ecr.*|*.dkr-ecr-fips.*) return 0 ;;
  esac
  return 1
}

find_bundle() {
  local pattern="$1"
  local found
  found=$(ls "$BUNDLE_DIR"/fangorn-${pattern}-*.tar.gz 2>/dev/null | sort -V | tail -1)
  echo "$found"
}

find_image_bundles() {
  local bundle
  for bundle in "$BUNDLE_DIR"/fangorn-*-{dev,prod}-*.tar.gz; do
    if [[ -e "$bundle" && "$(basename "$bundle")" != fangorn-charts-* ]]; then
      echo "$bundle"
    fi
  done | sort
}

if [[ ${#STAGES[@]} -eq 0 ]]; then
  # Auto-discover: load whatever bundles are present
  [[ -n "$(find_image_bundles)" ]] && STAGES+=(images)
  [[ -n "$(find_bundle operators)" ]] && STAGES+=(operators)
  [[ -n "$(find_bundle charts)" ]] && STAGES+=(charts)
  [[ -n "$(find_bundle dev-infra)" ]] && STAGES+=(dev-infra)

  if [[ ${#STAGES[@]} -eq 0 ]]; then
    echo "Error: No bundle tarballs found in $BUNDLE_DIR"
    echo "Expected files matching: fangorn-{<name>-dev,<name>-prod,operators,charts-*,dev-infra}-*.tar.gz"
    exit 1
  fi
fi

REGISTRY="${REGISTRY:-${ECR_REGISTRY:-}}"
HELM_REPO=""
IS_ECR=false

if [[ "$K3S_MODE" == "false" ]]; then
  if [[ -z "$REGISTRY" ]] || is_ecr_registry "$REGISTRY"; then
    IS_ECR=true
  fi

  # Fail here rather than build <acct>.dkr.ecr..<domain> and die obscurely at
  # the first login or push.
  if [[ "$IS_ECR" == "true" && -z "$AWS_REGION" ]]; then
    echo "Error: AWS_REGION is required to push to ECR (no default region); use --registry for another registry, or --k3s" >&2
    exit 1
  fi

  if [[ -z "$REGISTRY" ]]; then
    # AWS_PROFILE is intentionally NOT defaulted to $ENV_NAME — an air-gapped host
    # (or CI) authenticates via vended credentials / an instance role and has no
    # per-env profile, so forcing one makes every aws call fail. See
    # _deploy-common.sh for the full contract.
    if [[ -z "${AWS_ACCOUNT:-}" ]]; then
      AWS_ACCOUNT="$(aws sts get-caller-identity --query Account --output text 2>/dev/null)" || {
        echo "Error: Could not determine AWS_ACCOUNT"
        echo "Set AWS_ACCOUNT env var, set AWS_PROFILE to a configured profile, or vend credentials."
        exit 1
      }
    fi
    REGISTRY="${AWS_ACCOUNT}.dkr.ecr.${AWS_REGION}.$(resolve_ecr_domain "$AWS_REGION")"
  fi

  # The names below (fangorn-<env>-helm/<chart>, fangorn-<env>/<ecr_repo>) are
  # _manifest-lib.sh's ecr_* helpers, spelled inline: this script ships alone in
  # the bundle. tests/test_ecr_mirror_names.py keeps them in step.
  HELM_REPO="oci://${REGISTRY}/fangorn-${ENV_NAME}-helm"

  if [[ "$IS_ECR" == "false" ]]; then
    echo "Pushing to $REGISTRY with the existing docker, helm and skopeo logins (not ECR, so no aws calls)."
  elif [[ "$DRY_RUN" == "false" ]]; then
    echo "Authenticating with ECR ($REGISTRY)..."
    aws ecr get-login-password --region "$AWS_REGION" | \
      docker login --username AWS --password-stdin "$REGISTRY"
    aws ecr get-login-password --region "$AWS_REGION" | \
      helm registry login --username AWS --password-stdin "$REGISTRY"
  fi
fi

echo ""
echo "═══════════════════════════════════════════════════════════════════════════════"
echo "  Fangorn Air-Gap Install"
echo "═══════════════════════════════════════════════════════════════════════════════"
echo "  Environment: $ENV_NAME"
echo "  Mode:        $(if [[ "$K3S_MODE" == "true" ]]; then echo "k3s (local import)"; elif [[ "$IS_ECR" == "true" ]]; then echo "ECR push ($REGISTRY)"; else echo "registry push ($REGISTRY)"; fi)"
echo "  Stages:      ${STAGES[*]}"
echo "  Bundle dir:  $BUNDLE_DIR"
if [[ "$DRY_RUN" == "true" ]]; then
  echo "  DRY RUN:     yes"
fi
echo "═══════════════════════════════════════════════════════════════════════════════"
echo ""

# Every extracted bundle dir is removed on ANY exit — the `exit 1` on missing
# ECR repos and any `set -e` failure in tar/skopeo/helm included. An operators
# bundle extracts to GBs of images, so a leak per retry fills /tmp.
EXTRACT_DIRS=()
cleanup_extract_dirs() {
  local dir
  for dir in ${EXTRACT_DIRS[@]+"${EXTRACT_DIRS[@]}"}; do
    rm -rf "$dir"
  done
}
trap cleanup_extract_dirs EXIT

# Sets EXTRACT_DIR to a fresh temp dir registered for cleanup. Not a $(...)
# helper: the registration must happen in this shell, not a subshell.
new_extract_dir() {
  EXTRACT_DIR=$(mktemp -d)
  EXTRACT_DIRS+=("$EXTRACT_DIR")
}

run() {
  if [[ "$DRY_RUN" == "true" ]]; then
    echo "  [dry-run] $*"
  else
    "$@"
  fi
}

load_images() {
  local -a image_tarballs
  mapfile -t image_tarballs < <(find_image_bundles)

  if [[ ${#image_tarballs[@]} -eq 0 ]]; then
    echo "Warning: No image bundles found, skipping."
    return
  fi

  echo "── Loading first-party images (${#image_tarballs[@]} bundles) ──────────────────────"

  for tarball in "${image_tarballs[@]}"; do
    local basename_gz
    basename_gz=$(basename "$tarball")

    # Parse filename: fangorn-<name>-<target>-<version>.tar.gz
    # e.g., fangorn-python-prod-0.3.12.tar.gz → name=python, target=prod
    #
    # Split on the TARGET token (`-dev-` / `-prod-`), not on the last hyphen: a
    # version may itself contain hyphens (version.sh emits `0.0.0-unknown` when
    # it can't reach git tags — e.g. a builder that has no .git). Splitting on
    # the last hyphen then yielded name="python-prod", target="0.0.0" and pushed
    # to a repo that doesn't exist, so the deploy failed later in
    # ImagePullBackOff instead of here.
    local without_prefix="${basename_gz#fangorn-}"       # python-prod-0.3.12.tar.gz
    local without_ext="${without_prefix%.tar.gz}"        # python-prod-0.3.12
    local name="" target=""
    for candidate in prod dev; do
      if [[ "$without_ext" == *"-${candidate}-"* ]]; then
        name="${without_ext%%-${candidate}-*}"
        target="$candidate"
        break
      fi
    done
    if [[ -z "$name" || -z "$target" ]]; then
      echo "    Error: cannot parse '<name>-<dev|prod>-<version>' from $basename_gz — skipping" >&2
      continue
    fi

    local version="${without_ext#"${name}-${target}-"}"
    local image_tag="fangorn-${name}:${target}"
    echo "  $basename_gz → $image_tag"

    if [[ "$K3S_MODE" == "true" ]]; then
      run sh -c "gunzip -c '$tarball' | sudo k3s ctr images import -"
    else
      run sh -c "gunzip -c '$tarball' | docker load"

      local ecr_image
      ecr_image="$(fangorn_first_party_image "$REGISTRY" "$ENV_NAME" "$name"):${target}"
      run docker tag "$image_tag" "$ecr_image"
      run docker push "$ecr_image"
      echo "    → $ecr_image"

      # Also publish the prod image as :latest, because that is the tag the
      # deploy resolves by default (deploy-aws.sh defaults CONTENT_HASH_* to
      # "latest", and helm-deploy-fangorn.sh passes "latest" through as-is while
      # prefixing any other value with "ctx-"). Without this the air-gapped
      # sequence bundle -> install -> deploy pushes :prod, then looks for
      # :latest, and every pod lands in ImagePullBackOff. The :$target tag is
      # kept as the provenance record of which build this came from.
      #
      # And as :$version, the bundle's release version. bundle.sh packages the
      # charts with --app-version set to it, so a chart from this bundle pulls
      # exactly this image with no tag set.
      if [[ "$target" == "prod" ]]; then
        local ecr_latest
        ecr_latest="$(fangorn_first_party_image "$REGISTRY" "$ENV_NAME" "$name"):latest"
        run docker tag "$image_tag" "$ecr_latest"
        run docker push "$ecr_latest"
        echo "    → $ecr_latest (what the deploy resolves by default)"
        local ecr_release
        ecr_release="$(fangorn_first_party_image "$REGISTRY" "$ENV_NAME" "$name"):${version}"
        run docker tag "$image_tag" "$ecr_release"
        run docker push "$ecr_release"
        echo "    → $ecr_release (the chart's appVersion)"
      fi
    fi
  done

  echo ""
}

load_operators() {
  local tarball
  tarball="$(find_bundle operators)"
  if [[ -z "$tarball" ]]; then
    echo "Warning: No operators bundle found, skipping."
    return
  fi

  echo "── Loading operator artifacts from $(basename "$tarball") ──────────────────"

  new_extract_dir
  local extract_dir="$EXTRACT_DIR"
  tar -xzf "$tarball" -C "$extract_dir"

  if [[ -d "$extract_dir/images" ]]; then
    echo "  Pushing operator images..."

    # The name → ECR repo mapping ships inside the bundle's manifest.json
    # (written by bundle.sh from operator-images.manifest), so the bundle is
    # self-describing — no in-repo list to keep in sync on the air-gapped side.
    local bundle_manifest="$extract_dir/manifest.json"
    if [[ ! -f "$bundle_manifest" ]] || ! jq -e '.images' "$bundle_manifest" >/dev/null 2>&1; then
      echo "    Error: bundle manifest.json missing an 'images' map." >&2
      echo "    This bundle predates the manifest-driven format — rebuild it with bundle.sh." >&2
      rm -rf "$extract_dir"
      return 1
    fi

    local ecr_token=""
    if [[ "$IS_ECR" == "true" && "$DRY_RUN" == "false" ]]; then
      ecr_token=$(aws ecr get-login-password --region "$AWS_REGION")
    fi

    local -a missing_repos=()
    for img_dir in "$extract_dir"/images/*/; do
      [[ -d "$img_dir" ]] || continue
      local name
      name=$(basename "$img_dir")
      local ecr_repo
      ecr_repo=$(jq -r --arg name "$name" '.images[$name].ecr_repo // empty' "$bundle_manifest")

      if [[ -z "$ecr_repo" ]]; then
        echo "    Warning: No ECR mapping for $name in bundle manifest, skipping."
        continue
      fi

      local tag
      tag=$(jq -r '.manifests[0].annotations["org.opencontainers.image.ref.name"]' "$img_dir/index.json" 2>/dev/null || echo "latest")

      local dst
      dst="$(fangorn_image_prefix "$REGISTRY" "$ENV_NAME")/${ecr_repo}"
      echo "    $name → $dst:$tag"

      if [[ "$K3S_MODE" == "true" ]]; then
        # For k3s, convert OCI layout to docker archive then import
        run skopeo copy "oci:${img_dir}:${tag}" "docker-daemon:${name}:${tag}"
        run sudo k3s ctr images import <(docker save "${name}:${tag}")
      elif [[ "$IS_ECR" == "false" ]]; then
        run skopeo copy --all "oci:${img_dir}:${tag}" "docker://${dst}:${tag}"
      else
        # ECR does not auto-create on push, and the repos come from CDK. A bundle
        # newer than the last CDK run therefore carries images with nowhere to go
        # (exactly what happens after adding an operator). Name the missing repo
        # and the fix, instead of leaving a raw skopeo 'name unknown' to decode.
        if [[ "$DRY_RUN" == "false" ]] && \
           ! aws ecr describe-repositories --region "$AWS_REGION" \
               --repository-names "$(fangorn_third_party_repo "$ENV_NAME" "$ecr_repo")" >/dev/null 2>&1; then
          missing_repos+=("$(fangorn_third_party_repo "$ENV_NAME" "$ecr_repo")")
          echo "    Warning: ECR repo '$(fangorn_third_party_repo "$ENV_NAME" "$ecr_repo")' does not exist — skipping $name"
          continue
        fi
        run skopeo copy --all \
          --dest-creds "AWS:${ecr_token}" \
          "oci:${img_dir}:${tag}" \
          "docker://${dst}:${tag}"
      fi
    done

    if [[ ${#missing_repos[@]} -gt 0 ]]; then
      echo "" >&2
      echo "ERROR: ${#missing_repos[@]} operator image(s) could not be pushed — their ECR" >&2
      echo "       repositories do not exist:" >&2
      printf '         %s\n' "${missing_repos[@]}" >&2
      echo "       The repos are created by CDK from operator-images.manifest, so this" >&2
      echo "       bundle is newer than the last CDK run. Re-run the cdk phase, then" >&2
      echo "       load again:" >&2
      echo "         TARGET=${ENV_NAME} PHASE=cdk make bootstrap-env-phase" >&2
      exit 1
    fi
  fi

  if [[ -d "$extract_dir/charts" ]]; then
    echo ""
    echo "  Pushing operator Helm charts..."

    if [[ "$K3S_MODE" == "false" ]]; then
      for tgz in "$extract_dir"/charts/*.tgz; do
        [[ -f "$tgz" ]] || continue
        echo "    $(basename "$tgz")"
        run helm push "$tgz" "$HELM_REPO"
      done
    else
      echo "    (k3s mode: charts stored locally, not pushed to registry)"
      mkdir -p /var/lib/rancher/k3s/server/static/charts 2>/dev/null || true
      for tgz in "$extract_dir"/charts/*.tgz; do
        [[ -f "$tgz" ]] || continue
        run cp "$tgz" /var/lib/rancher/k3s/server/static/charts/
      done
    fi
  fi

  # Operators installed from plain manifests (the Keycloak Operator) are not
  # pushed anywhere: install-operators.sh applies them from disk. Keep them
  # outside the throwaway extract dir and say where.
  if [[ -d "$extract_dir/files" ]]; then
    echo ""
    echo "  Extracting operator manifest files → $FILES_DIR"
    run mkdir -p "$FILES_DIR"
    run cp -R "$extract_dir/files/." "$FILES_DIR/"
    OPERATOR_FILES_EXTRACTED=true
  fi

  rm -rf "$extract_dir"
  echo ""
}

load_charts() {
  local tarball
  # This environment's charts bundle, else the one built for any cluster.
  tarball="$(find_bundle "charts-${ENV_NAME}")"
  if [[ -z "$tarball" ]]; then
    tarball="$(find_bundle charts)"
  fi
  if [[ -z "$tarball" ]]; then
    echo "Warning: No charts bundle found, skipping."
    return
  fi

  echo "── Loading Helm charts from $(basename "$tarball") ─────────────────────────"

  new_extract_dir
  local extract_dir="$EXTRACT_DIR"
  tar -xzf "$tarball" -C "$extract_dir"

  local -a missing_chart_repos=()

  if [[ -d "$extract_dir/charts" ]]; then
    if [[ "$K3S_MODE" == "false" ]]; then
      for tgz in "$extract_dir"/charts/*.tgz; do
        [[ -f "$tgz" ]] || continue
        echo "  $(basename "$tgz")"
        # Same ECR constraint as the operator images above: no auto-create on
        # push, repos come from CDK. Collect every missing repo so one load
        # reports them all, rather than dying on the first.
        local chart_repo
        chart_repo="$(fangorn_chart_repo "$ENV_NAME")/$(helm show chart "$tgz" 2>/dev/null | awk '$1=="name:"{print $2; exit}')"
        if [[ "$IS_ECR" == "true" && "$DRY_RUN" == "false" ]] && \
           ! aws ecr describe-repositories --region "$AWS_REGION" \
               --repository-names "$chart_repo" >/dev/null 2>&1; then
          missing_chart_repos+=("$chart_repo")
          echo "    Warning: ECR repo '$chart_repo' does not exist — skipping"
          continue
        fi
        run helm push "$tgz" "$HELM_REPO"
      done
    else
      echo "  (k3s mode: using helm install directly)"
    fi
  fi

  rm -rf "$extract_dir"

  if [[ ${#missing_chart_repos[@]} -gt 0 ]]; then
    echo "" >&2
    echo "ERROR: ${#missing_chart_repos[@]} chart(s) could not be pushed — their ECR" >&2
    echo "       repositories do not exist:" >&2
    printf '         %s\n' "${missing_chart_repos[@]}" >&2
    echo "       These repos are created by CDK, so this bundle is newer than the" >&2
    echo "       last CDK run. Re-run the cdk phase, then load again:" >&2
    echo "         TARGET=${ENV_NAME} PHASE=cdk make bootstrap-env-phase" >&2
    exit 1
  fi

  echo ""
}

load_dev_infra() {
  local tarball
  tarball="$(find_bundle dev-infra)"
  if [[ -z "$tarball" ]]; then
    echo "Warning: No dev-infra bundle found, skipping."
    return
  fi

  echo "── Loading dev infrastructure images from $(basename "$tarball") ────────────"

  new_extract_dir
  local extract_dir="$EXTRACT_DIR"
  tar -xzf "$tarball" -C "$extract_dir"

  # bundle.sh records each image's source, tag and ECR repo (rows of
  # operator-images.manifest) in manifest.json, so no repo checkout is needed.
  for img_tar in "$extract_dir"/images/*.tar; do
    [[ -f "$img_tar" ]] || continue
    local name src_image tag ecr_repo
    name=$(basename "$img_tar" .tar)
    src_image=$(jq -r --arg n "$name" '.images[$n].source // empty' "$extract_dir/manifest.json")
    tag=$(jq -r --arg n "$name" '.images[$n].tag // empty' "$extract_dir/manifest.json")
    ecr_repo=$(jq -r --arg n "$name" '.images[$n].ecr_repo // empty' "$extract_dir/manifest.json")
    if [[ -z "$src_image" || -z "$tag" ]]; then
      echo "ERROR: $(basename "$img_tar") is not described in the dev-infra manifest.json" >&2
      exit 1
    fi

    echo "  Loading $name..."

    if [[ "$K3S_MODE" == "true" ]]; then
      run sudo k3s ctr images import "$img_tar"
    else
      run docker load -i "$img_tar"
      if [[ -n "$ecr_repo" ]]; then
        # docker load restores the tar's original image name, so retag from that.
        local dst_image="${REGISTRY}/fangorn-${ENV_NAME}/${ecr_repo}:${tag}"
        run docker tag "${src_image}:${tag}" "$dst_image"
        run docker push "$dst_image"
        echo "    → $dst_image"
      fi
    fi
  done

  rm -rf "$extract_dir"
  echo ""
}

for stage in "${STAGES[@]}"; do
  case "$stage" in
    images)    load_images ;;
    operators) load_operators ;;
    charts)    load_charts ;;
    dev-infra) load_dev_infra ;;
  esac
done

echo "═══════════════════════════════════════════════════════════════════════════════"
echo "  Install Complete"
echo "═══════════════════════════════════════════════════════════════════════════════"
echo ""
echo "  Loaded stages: ${STAGES[*]}"
if [[ "$K3S_MODE" == "true" ]]; then
  echo "  Target: local k3s"
  echo ""
  echo "  Next steps:"
  if [[ "$OPERATOR_FILES_EXTRACTED" == "true" ]]; then
    echo "    export OPERATOR_FILES_DIR=$FILES_DIR"
  fi
  echo "    make dev  # Start the cluster with imported images"
elif [[ "$IS_ECR" == "false" ]]; then
  echo "  Target: $REGISTRY"
  echo ""
  echo "  Next steps — with global.imageRegistry: $(fangorn_image_prefix "$REGISTRY" "$ENV_NAME")"
  echo "  in your values, install the operators, then the Fangorn charts with helm"
  echo "  (docs/deployment/own-cluster.md):"
  echo "    MODE=local bash packages/infrastructure/scripts/install-operators.sh \\"
  echo "      --values <each values file>"
else
  echo "  Target: $REGISTRY"
  echo ""
  echo "  Next steps — install operators, then deploy the platform:"
  if [[ "$OPERATOR_FILES_EXTRACTED" == "true" ]]; then
    echo "    export OPERATOR_FILES_DIR=$FILES_DIR"
  fi
  echo "    TARGET=${ENV_NAME} bash packages/infrastructure/scripts/install-operators.sh"
  echo "    TARGET=${ENV_NAME} bash packages/infrastructure/scripts/deploy-aws.sh"
  echo "    kubectl get pods -n fangorn-platform"
fi
echo ""
echo "═══════════════════════════════════════════════════════════════════════════════"
