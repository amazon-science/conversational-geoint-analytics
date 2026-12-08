#!/usr/bin/env bash
# Mirror upstream operator Helm charts to ECR
# Usage:
#   ./packages/infrastructure/scripts/mirror-charts.sh <env-name> [chart-name|all]
#
# Arguments:
#   env-name     - Required: Environment name (e.g., dev-alice)
#   chart-name   - Optional: Specific chart to mirror, or "all" (default: all)
#
# Environment variables:
#   AWS_PROFILE  - Optional: AWS SSO profile to use (default: env-name)
#   AWS_ACCOUNT  - Optional: AWS account ID (reads from env-infrastructure.yaml if not set)
#   AWS_REGION   - Required: AWS region (no default region)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSIONS_FILE="$SCRIPT_DIR/../operator-versions.env"

if [[ ! -f "$VERSIONS_FILE" ]]; then
  echo "Error: $VERSIONS_FILE not found"
  exit 1
fi

# shellcheck source=../operator-versions.env
source "$VERSIONS_FILE"

# Chart inventory + lookup helpers come from the shared manifest
# (operator-charts.manifest via _manifest-lib.sh) — single source of truth
# shared with bundle.sh and CDK's ecr-stack.ts.
# shellcheck source=_manifest-lib.sh
source "$SCRIPT_DIR/_manifest-lib.sh"

ENV_NAME="${1:-}"
if [[ -z "$ENV_NAME" ]]; then
  echo "Usage: $0 <env-name> [chart-name|all]"
  echo "Example: $0 dev-alice all"
  echo ""
  echo "Available charts: ${ALL_CHART_NAMES[*]}"
  exit 1
fi

TARGET="${2:-all}"

AWS_REGION="${AWS_REGION:?AWS_REGION is required (no default region); set it in the environment}"

# When AWS_ACCOUNT is pre-set (CI), skip profile setup — use ambient credentials.
# When running locally, set AWS_PROFILE for SSO/named profile auth.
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
ECR_HELM_REPO="oci://${ECR_REGISTRY}/$(ecr_chart_namespace "$ENV_NAME")"

echo "═══════════════════════════════════════════════════════════════════════════════"
echo "  Mirror Operator Charts to ECR"
echo "═══════════════════════════════════════════════════════════════════════════════"
echo "  Environment: $ENV_NAME"
echo "  AWS Account: $AWS_ACCOUNT"
echo "  ECR Repo:    $ECR_HELM_REPO"
echo "═══════════════════════════════════════════════════════════════════════════════"
echo ""

echo "Logging into ECR..."
aws ecr get-login-password --region "$AWS_REGION" | \
  helm registry login --username AWS --password-stdin "$ECR_REGISTRY"

TMPDIR=$(mktemp -d)
trap 'rm -rf "$TMPDIR"' EXIT

RESULT_LINES=()

# ecr_chart_ref <chart> — where helm push stores the pinned version (the ref
# verify-ecr-mirror.sh checks): helm maps the version to its OCI tag itself, so
# only the reported ref needs ecr_chart_tag.
ecr_chart_ref() {
  printf 'oci://%s/%s:%s\n' "$ECR_REGISTRY" \
    "$(ecr_chart_repo "$ENV_NAME" "$1")" "$(ecr_chart_tag "$(chart_version "$1")")"
}

# Charts are immutable per version: a released chart version is not rebuilt in
# place the way OS-based container images are (that in-place-rebuild drift is
# handled in mirror-base-images.sh). So a simple "this version already in ECR →
# skip" is correct here — chart freshness comes from bumping the version in
# operator-versions.env, which changes this check's key and forces a re-mirror.
chart_exists_in_ecr() {
  local chart_name="$1"
  local version
  version="$(chart_version "$chart_name")"
  helm show chart "${ECR_HELM_REPO}/${chart_name}" --version "$version" >/dev/null 2>&1
}

mirror_oci_chart() {
  local chart_name="$1"
  local source version
  source="$(chart_source "$chart_name")"
  version="$(chart_version "$chart_name")"

  echo ""
  echo "Mirroring $chart_name ($version) from $source..."

  if chart_exists_in_ecr "$chart_name"; then
    echo "  Already in ECR — skipping."
    RESULT_LINES+=("$chart_name|✓ (already present) $(ecr_chart_ref "$chart_name")")
    return 0
  fi

  if helm pull "$source" --version "$version" -d "$TMPDIR" 2>&1; then
    local tgz
    tgz=$(ls "$TMPDIR"/${chart_name}-*.tgz 2>/dev/null | head -1)
    if [[ -z "$tgz" ]]; then
      echo "  Warning: Downloaded file doesn't match expected name '$chart_name'"
      ls "$TMPDIR"/*.tgz 2>/dev/null
      RESULT_LINES+=("$chart_name|✗ Chart name mismatch")
      return 1
    fi
    if helm push "$tgz" "$ECR_HELM_REPO" 2>&1; then
      RESULT_LINES+=("$chart_name|✓ $(ecr_chart_ref "$chart_name")")
      rm -f "$tgz"
    else
      RESULT_LINES+=("$chart_name|✗ Push failed")
      return 1
    fi
  else
    RESULT_LINES+=("$chart_name|✗ Pull failed")
    return 1
  fi
}

mirror_https_chart() {
  local chart_name="$1"
  local repo_url version repo_alias
  repo_url="$(chart_source "$chart_name")"
  version="$(chart_version "$chart_name")"
  repo_alias="mirror-${chart_name}"

  echo ""
  echo "Mirroring $chart_name ($version) from $repo_url..."

  if chart_exists_in_ecr "$chart_name"; then
    echo "  Already in ECR — skipping."
    RESULT_LINES+=("$chart_name|✓ (already present) $(ecr_chart_ref "$chart_name")")
    return 0
  fi

  # Every path below falls through to the `helm repo remove`, so a failure
  # never leaves the alias in the runner's repositories.yaml.
  local rc=0 tgz
  if ! helm repo add "$repo_alias" "$repo_url" --force-update > /dev/null 2>&1 \
    || ! helm repo update "$repo_alias" > /dev/null 2>&1; then
    RESULT_LINES+=("$chart_name|✗ Repo add failed")
    rc=1
  elif helm pull "$repo_alias/$chart_name" --version "$version" -d "$TMPDIR" 2>&1; then
    tgz=$(ls "$TMPDIR"/${chart_name}-*.tgz 2>/dev/null | head -1)
    if [[ -z "$tgz" ]]; then
      RESULT_LINES+=("$chart_name|✗ Chart name mismatch")
      rc=1
    elif helm push "$tgz" "$ECR_HELM_REPO" 2>&1; then
      RESULT_LINES+=("$chart_name|✓ $(ecr_chart_ref "$chart_name")")
      rm -f "$tgz"
    else
      RESULT_LINES+=("$chart_name|✗ Push failed")
      rc=1
    fi
  else
    RESULT_LINES+=("$chart_name|✗ Pull failed")
    rc=1
  fi

  helm repo remove "$repo_alias" > /dev/null 2>&1 || true
  return "$rc"
}

mirror_url_chart() {
  local chart_name="$1"
  local tgz_url version tgz_file
  tgz_url="$(chart_source "$chart_name")"
  version="$(chart_version "$chart_name")"
  tgz_file="$TMPDIR/${chart_name}-${version}.tgz"

  echo ""
  echo "Mirroring $chart_name ($version) from $tgz_url..."

  if chart_exists_in_ecr "$chart_name"; then
    echo "  Already in ECR — skipping."
    RESULT_LINES+=("$chart_name|✓ (already present) $(ecr_chart_ref "$chart_name")")
    return 0
  fi

  if curl -fsSL -o "$tgz_file" "$tgz_url" 2>&1; then
    if helm push "$tgz_file" "$ECR_HELM_REPO" 2>&1; then
      RESULT_LINES+=("$chart_name|✓ $(ecr_chart_ref "$chart_name")")
      rm -f "$tgz_file"
    else
      RESULT_LINES+=("$chart_name|✗ Push failed")
      return 1
    fi
  else
    RESULT_LINES+=("$chart_name|✗ Download failed from $tgz_url")
    return 1
  fi
}

mirror_chart() {
  local chart_name="$1"
  local ctype
  ctype="$(chart_type "$chart_name" 2>/dev/null || true)"

  if [[ -z "$ctype" ]]; then
    echo "Error: Unknown chart '$chart_name'"
    echo "Available charts: ${ALL_CHART_NAMES[*]}"
    return 1
  fi

  case "$ctype" in
    oci)   mirror_oci_chart "$chart_name" ;;
    https) mirror_https_chart "$chart_name" ;;
    url)   mirror_url_chart "$chart_name" ;;
  esac
}

if [[ "$TARGET" == "all" ]]; then
  for chart in "${ALL_CHART_NAMES[@]}"; do
    mirror_chart "$chart" || true
  done
else
  mirror_chart "$TARGET"
fi

echo ""
echo "═══════════════════════════════════════════════════════════════════════════════"
echo "                            Mirror Summary"
echo "═══════════════════════════════════════════════════════════════════════════════"
echo ""
printf "%-20s │ %s\n" "Chart" "Status"
echo "─────────────────────┼─────────────────────────────────────────────────────────"
FAILED_COUNT=0
for line in "${RESULT_LINES[@]}"; do
  name="${line%%|*}"
  status="${line#*|}"
  printf "%-20s │ %s\n" "$name" "$status"
  [[ "$status" == ✗* ]] && FAILED_COUNT=$((FAILED_COUNT + 1))
done
echo ""
echo "═══════════════════════════════════════════════════════════════════════════════"

# Fail the job if any chart failed to mirror. Without this, a "✗ Pull failed"
# is swallowed (loop uses `|| true` so the summary always prints) and the job
# exits 0 — the missing chart then surfaces 45 minutes later as a hard failure
# in .operator-install. Fail loudly here, at the source.
if [[ "$FAILED_COUNT" -gt 0 ]]; then
  echo "ERROR: $FAILED_COUNT chart(s) failed to mirror — see ✗ rows above." >&2
  exit 1
fi
