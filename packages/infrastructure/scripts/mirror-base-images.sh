#!/usr/bin/env bash
# Mirror upstream container images (Docker Hub + ECR Public Gallery) to private ECR
# Usage:
#   ./packages/infrastructure/scripts/mirror-base-images.sh <env-name> [image-name|all]
#
# Arguments:
#   env-name     - Required: Environment name (e.g., integ, review4)
#   image-name   - Optional: Specific image to mirror, or "all" (default: all)
#
# Environment variables:
#   AWS_PROFILE  - Optional: AWS SSO profile to use (default: env-name)
#   AWS_ACCOUNT  - Optional: AWS account ID (auto-detected via sts if not set)
#   AWS_REGION   - AWS region (required; no default)
#   BUILT_IMAGES_FROM, BUILT_IMAGES_TAG_SUFFIX, BUILT_IMAGES_CREDS
#                - Optional: where an image with a docker/third-party/<name>/
#                  Dockerfile was already built, as
#                  ${BUILT_IMAGES_FROM}/<name>:<ship tag>${BUILT_IMAGES_TAG_SUFFIX}
#                  (<ship tag>: image_ship_tag in _manifest-lib.sh),
#                  and the user:password to read it. CI sets them: its jobs have
#                  no docker daemon. Unset, the image is built here with docker.
#
# ECR repo naming convention:
#   fangorn-{env}/{upstream-org}/{upstream-image}:{tag}
#   e.g., fangorn-integ/envoyproxy/gateway:v1.8.0-rc.1
#
# Sources images from Docker Hub and ECR Public Gallery.
# ECR repos are managed by CDK (ecr-stack.ts).
# CI deploy jobs override Helm chart image references to point at these
# private ECR repos. This script copies the images there.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSIONS_FILE="$SCRIPT_DIR/../operator-versions.env"

if [[ ! -f "$VERSIONS_FILE" ]]; then
  echo "Error: $VERSIONS_FILE not found"
  exit 1
fi

# shellcheck source=../operator-versions.env
source "$VERSIONS_FILE"

# Image inventory + lookup helpers come from the shared manifest
# (operator-images.manifest via _manifest-lib.sh) — single source of truth
# shared with bundle.sh and CDK's ecr-stack.ts.
# shellcheck source=_manifest-lib.sh
source "$SCRIPT_DIR/_manifest-lib.sh"

ENV_NAME="${1:-}"
if [[ -z "$ENV_NAME" ]]; then
  echo "Usage: $0 <env-name> [image-name|all]"
  echo "Example: $0 integ all"
  echo ""
  echo "Available images: ${ALL_IMAGE_NAMES[*]}"
  exit 1
fi

TARGET="${2:-all}"

AWS_REGION="${AWS_REGION:?AWS_REGION is required (no default region); set it in the environment}"

if [[ -z "${AWS_ACCOUNT:-}" ]]; then
  export AWS_PROFILE="${AWS_PROFILE:-$ENV_NAME}"
  AWS_ACCOUNT="$(aws sts get-caller-identity --query Account --output text 2>/dev/null)" || {
    echo "Error: Could not determine AWS_ACCOUNT via sts get-caller-identity"
    echo "Either set AWS_ACCOUNT env var or configure AWS_PROFILE=$AWS_PROFILE"
    exit 1
  }
fi

# shellcheck source=_ecr-lib.sh
source "$SCRIPT_DIR/_ecr-lib.sh"
ECR_DOMAIN="$(resolve_ecr_domain "$AWS_REGION")"
ECR_REGISTRY="${ECR_REGISTRY:-${AWS_ACCOUNT}.dkr.ecr.${AWS_REGION}.${ECR_DOMAIN}}"

echo "═══════════════════════════════════════════════════════════════════════════════"
echo "  Mirror Operator Base Images to ECR"
echo "═══════════════════════════════════════════════════════════════════════════════"
echo "  Environment: $ENV_NAME"
echo "  AWS Account: $AWS_ACCOUNT"
echo "  ECR Registry: $ECR_REGISTRY"
echo "═══════════════════════════════════════════════════════════════════════════════"
echo ""

# Determine transport: skopeo (CI — fast, daemonless) or docker (local dev)
if command -v skopeo >/dev/null 2>&1; then
  USE_SKOPEO=true
  ECR_TOKEN=$(aws ecr get-login-password --region "$AWS_REGION")
  echo "Using skopeo for image copy (CI mode)"
else
  USE_SKOPEO=false
  echo "Logging into ECR (docker mode)..."
  aws ecr get-login-password --region "$AWS_REGION" | \
    docker login --username AWS --password-stdin "$ECR_REGISTRY"
fi

RESULT_LINES=()
DOCKER_LOGGED_IN=true
if [[ "$USE_SKOPEO" == "true" ]]; then
  DOCKER_LOGGED_IN=false
fi

# An image with a docker/third-party/<name>/ Dockerfile: copied from where it
# was built when BUILT_IMAGES_FROM says, else built here and pushed. Its tag is
# the ship tag (image_ship_tag), which names one set of build inputs, so a tag
# already in ECR is that build and is left alone: never overwritten, and not
# rebuilt.
mirror_built_image() {
  local image_name="$1" tag="$2" dst="$3"
  # Any error (missing image or repository, or an unreadable ECR) reads as
  # absent: the copy or push below then succeeds or reports why not.
  if aws ecr describe-images --region "$AWS_REGION" --registry-id "$AWS_ACCOUNT" \
      --repository-name "$(fangorn_third_party_repo "$ENV_NAME" "$(image_ecr_repo "$image_name")")" \
      --image-ids "imageTag=${tag}" >/dev/null 2>&1; then
    echo "  $image_name: ${dst} is already in ECR — skipping."
    RESULT_LINES+=("$image_name|✓ (built, up-to-date) ${dst}")
    return 0
  fi

  if [[ -n "${BUILT_IMAGES_FROM:-}" ]]; then
    local built="${BUILT_IMAGES_FROM}/${image_name}:${tag}${BUILT_IMAGES_TAG_SUFFIX:-}"
    echo "Copying $image_name from its build ($built)..."
    local -a creds=()
    if [[ -n "${BUILT_IMAGES_CREDS:-}" ]]; then
      creds=(--src-creds "$BUILT_IMAGES_CREDS")
    fi
    if skopeo copy --override-arch amd64 --override-os linux ${creds[@]+"${creds[@]}"} \
      --dest-creds "AWS:$(aws ecr get-login-password --region "$AWS_REGION")" \
      "docker://${built}" "docker://${dst}" 2>&1; then
      RESULT_LINES+=("$image_name|✓ (built) ${dst}")
      return 0
    fi
    RESULT_LINES+=("$image_name|✗ Copy of the build failed")
    return 1
  fi

  echo "Building $image_name from $(image_build_dir "$image_name")..."
  if ! command -v docker >/dev/null 2>&1; then
    RESULT_LINES+=("$image_name|✗ Needs docker to build, or BUILT_IMAGES_FROM")
    return 1
  fi
  if [[ "$DOCKER_LOGGED_IN" != "true" ]]; then
    aws ecr get-login-password --region "$AWS_REGION" | \
      docker login --username AWS --password-stdin "$ECR_REGISTRY"
    DOCKER_LOGGED_IN=true
  fi
  if build_image "$image_name" "$dst" --platform linux/amd64 --pull 2>&1 \
    && docker push "$dst" 2>&1; then
    RESULT_LINES+=("$image_name|✓ (built) ${dst}")
  else
    RESULT_LINES+=("$image_name|✗ Build or push failed")
    return 1
  fi
}

mirror_image() {
  local image_name="$1"
  local source tag dst
  source="$(image_source "$image_name")"
  tag="$(image_ship_tag "$image_name")" || return 1
  ecr_repo="$(ecr_image_repo "$ENV_NAME" "$(image_ecr_repo "$image_name")")"
  dst="${ECR_REGISTRY}/${ecr_repo}:${tag}"

  if image_build_dir "$image_name" >/dev/null; then
    mirror_built_image "$image_name" "$tag" "$dst"
    return
  fi

  echo "Mirroring $image_name ($source:$tag)..."

  if [[ "$USE_SKOPEO" == "true" ]]; then
    # CI path: skopeo (fast, no daemon, single-arch copy).
    #
    # Re-mirror when the UPSTREAM digest has drifted from what's in ECR — NOT
    # just when the tag is absent. Upstream projects (notably KServe) rebuild a
    # released tag in place with fresh OS security patches under the SAME tag;
    # a plain "tag exists → skip" freezes our mirror at the first-seen digest
    # forever, which is exactly how the KServe v0.16.0 serving images drifted
    # ~9 months stale and tripped Inspector's "OS updates required". Compare
    # digests (amd64, matching the copy below) and only skip on an exact match.
    local src_digest dst_digest
    src_digest="$(skopeo inspect --override-arch amd64 --override-os linux \
      --format '{{.Digest}}' "docker://${source}:${tag}" 2>/dev/null || echo "")"
    dst_digest="$(skopeo inspect --override-arch amd64 --override-os linux \
      --creds "AWS:${ECR_TOKEN}" --format '{{.Digest}}' "docker://${dst}" 2>/dev/null || echo "")"
    if [[ -n "$dst_digest" && "$src_digest" == "$dst_digest" ]]; then
      echo "  Already in ECR at current upstream digest (${dst_digest}) — skipping."
      RESULT_LINES+=("$image_name|✓ (up-to-date) ${dst}")
      return 0
    fi
    if [[ -z "$src_digest" && -n "$dst_digest" ]]; then
      # Not verified against upstream — report as a hold, never as ✓.
      echo "  Upstream unreadable — holding existing ECR mirror (${dst_digest})."
      RESULT_LINES+=("$image_name|⚠ held (upstream unreadable, not verified) ${dst}")
      HOLDS=$((HOLDS + 1))
      return 0
    fi
    if [[ -n "$dst_digest" ]]; then
      echo "  Upstream digest drifted (ECR ${dst_digest:-none} → upstream ${src_digest:-unknown}) — re-mirroring."
    fi
    if skopeo copy \
      --override-arch amd64 --override-os linux \
      --dest-creds "AWS:${ECR_TOKEN}" \
      "docker://${source}:${tag}" \
      "docker://${dst}" 2>&1; then
      RESULT_LINES+=("$image_name|✓ ${dst}")
    else
      RESULT_LINES+=("$image_name|✗ Copy failed")
      return 1
    fi
  else
    # Local dev path: docker pull/tag/push.
    # Always pull upstream and push — do NOT skip when the tag already exists in
    # ECR. Upstream rebuilds a released tag in place with fresh OS patches under
    # the same tag; a "tag exists → skip" freezes our mirror at the first-seen
    # digest (the KServe v0.16.0 staleness root cause). ECR content-addresses
    # layers, so re-pushing an unchanged image only re-uploads the tiny manifest.
    if ! docker pull --platform linux/amd64 "${source}:${tag}" 2>&1; then
      RESULT_LINES+=("$image_name|✗ Pull failed")
      return 1
    fi
    docker tag "${source}:${tag}" "$dst"
    if docker push "$dst" 2>&1; then
      RESULT_LINES+=("$image_name|✓ ${dst}")
    else
      RESULT_LINES+=("$image_name|✗ Push failed")
      return 1
    fi
  fi
}

FAILURES=0
HOLDS=0

if [[ "$TARGET" == "all" ]]; then
  for image in "${ALL_IMAGE_NAMES[@]}"; do
    mirror_image "$image" || ((FAILURES++))
  done
else
  if ! image_source "$TARGET" >/dev/null 2>&1; then
    echo "Error: Unknown image '$TARGET'"
    echo "Available images: ${ALL_IMAGE_NAMES[*]}"
    exit 1
  fi
  mirror_image "$TARGET"
fi

echo ""
echo "═══════════════════════════════════════════════════════════════════════════════"
echo "                            Mirror Summary"
echo "═══════════════════════════════════════════════════════════════════════════════"
echo ""
printf "%-20s │ %s\n" "Image" "Status"
echo "─────────────────────┼─────────────────────────────────────────────────────────"
for line in "${RESULT_LINES[@]}"; do
  name="${line%%|*}"
  status="${line#*|}"
  printf "%-20s │ %s\n" "$name" "$status"
done
echo ""
echo "═══════════════════════════════════════════════════════════════════════════════"

if [[ "$HOLDS" -gt 0 ]]; then
  echo "WARNING: $HOLDS image(s) held at their existing ECR digest — upstream unreadable, not verified" >&2
fi
if [[ "$FAILURES" -gt 0 ]]; then
  echo "ERROR: $FAILURES image(s) failed to mirror" >&2
  exit 1
fi
