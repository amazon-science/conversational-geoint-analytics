#!/usr/bin/env bash
# Dev push to ECR - run from repo root
# Usage:
#   ./packages/infrastructure/scripts/dev-push.sh <env-name> [python|ui|flink|spark|helm|gateway|observability|all]
#   ./packages/infrastructure/scripts/dev-push.sh <env-name> latest    # Push all with 'latest' tag
#   ./packages/infrastructure/scripts/dev-push.sh <env-name> release   # Push all with git SHA tag
#
# Arguments:
#   env-name     - Required: Environment name (e.g., dev-alice)
#   mode         - Optional: What to push (default: all)
#
# Environment variables:
#   AWS_PROFILE  - Optional: AWS SSO profile to use (default: env-name, only
#                  when AWS_ACCOUNT is unset; otherwise ambient credentials)
#   AWS_ACCOUNT  - Optional: AWS account ID (reads from env.yaml if not set)
#   AWS_REGION   - AWS region (required; no default)
#   TAG          - Optional: Image tag (default: latest for dev, git SHA for release)
#   PLATFORM     - Optional: Target platform (default: linux/amd64)

set -euo pipefail

PLATFORM="${PLATFORM:-linux/amd64}"

ENV_NAME="${1:-}"
if [[ -z "$ENV_NAME" ]]; then
  echo "Usage: $0 <env-name> [python|ui|flink|spark|helm|gateway|observability|all|latest|release]"
  echo "Example: $0 dev-alice all"
  exit 1
fi

AWS_REGION="${AWS_REGION:?AWS_REGION is required (no default region); set it in the environment}"

# When AWS_ACCOUNT is pre-set (bootstrap-env.sh, CI), skip profile setup — use
# ambient/vended credentials; forcing AWS_PROFILE=<env> there is ProfileNotFound.
# When running locally, default AWS_PROFILE for SSO/named profile auth.
if [[ -z "${AWS_ACCOUNT:-}" ]]; then
  export AWS_PROFILE="${AWS_PROFILE:-$ENV_NAME}"
  AWS_ACCOUNT="$(aws sts get-caller-identity --query Account --output text 2>/dev/null)" || {
    echo "Error: Could not determine AWS_ACCOUNT via sts get-caller-identity"
    echo "Either set AWS_ACCOUNT env var or configure AWS_PROFILE=$AWS_PROFILE"
    exit 1
  }
fi

# shellcheck source=_ecr-lib.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_ecr-lib.sh"
# shellcheck source=_build-sources-lib.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_build-sources-lib.sh"
ECR_DOMAIN="$(resolve_ecr_domain "$AWS_REGION")"
ECR_REGISTRY="${ECR_REGISTRY:-${AWS_ACCOUNT}.dkr.ecr.${AWS_REGION}.${ECR_DOMAIN}}"

MODE="${2:-all}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
case "$MODE" in
  latest)
    TAG="latest"
    HELM_VERSION="0.0.0-latest"
    MODE="all"
    ;;
  release)
    TAG="$("$SCRIPT_DIR/version.sh")"
    HELM_VERSION="$TAG"
    MODE="all"
    ;;
  *)
    TAG="${TAG:-latest}"
    HELM_VERSION="${TAG}"
    # Helm push requires strict semver. Coerce non-semver tags (e.g. "latest",
    # a git SHA, or anything not matching MAJOR.MINOR.PATCH) to 0.0.0-<tag>.
    if ! echo "$TAG" | grep -qE '^[0-9]+\.[0-9]+\.[0-9]+(-.+)?$'; then
      HELM_VERSION="0.0.0-${TAG}"
    fi
    ;;
esac

PYTHON_RESULT=""
UI_RESULT=""
FLINK_RESULT=""
SPARK_RESULT=""
HELM_RESULT=""
GATEWAY_RESULT=""
OBSERVABILITY_RESULT=""

echo "═══════════════════════════════════════════════════════════════════════════════"
echo "  Fangorn Dev Push"
echo "═══════════════════════════════════════════════════════════════════════════════"
echo "  Environment: $ENV_NAME"
echo "  AWS Profile: ${AWS_PROFILE:-(ambient credentials)}"
echo "  Registry:    $ECR_REGISTRY"
echo "  Image Tag:   $TAG"
echo "  Platform:    $PLATFORM"
echo "  Helm Version: $HELM_VERSION"
echo "═══════════════════════════════════════════════════════════════════════════════"
echo ""

# Read before the ECR login, so a bad build-sources.local.env fails fast.
load_source_args

echo "Logging into ECR..."
aws ecr get-login-password --region "$AWS_REGION" | \
  docker login --username AWS --password-stdin "$ECR_REGISTRY"

build_python() {
  echo ""
  sh packages/infrastructure/scripts/fetch-build-inputs.sh --platform "$PLATFORM"
  echo "Building Python base image (deps)..."
  docker buildx build --platform "$PLATFORM" ${SOURCE_ARGS[@]+"${SOURCE_ARGS[@]}"} \
    -t fangorn-python-base:local \
    -f packages/infrastructure/docker/python/Dockerfile.base .
  echo "Building Python production image..."
  if docker buildx build --no-cache --platform "$PLATFORM" --target prod -t fangorn-python \
    ${SOURCE_ARGS[@]+"${SOURCE_ARGS[@]}"} \
    --build-arg BASE_IMAGE=fangorn-python-base:local \
    -f packages/infrastructure/docker/python/Dockerfile . && \
    docker tag fangorn-python:latest "$(fangorn_first_party_image "$ECR_REGISTRY" "$ENV_NAME" python):$TAG" && \
    docker push "$(fangorn_first_party_image "$ECR_REGISTRY" "$ENV_NAME" python):$TAG"; then
    PYTHON_RESULT="✓ $(fangorn_first_party_image "$ECR_REGISTRY" "$ENV_NAME" python):$TAG"
  else
    PYTHON_RESULT="✗ Failed"
  fi
}

build_ui() {
  echo ""
  echo "Building UI base image (deps)..."
  docker buildx build --platform "$PLATFORM" ${SOURCE_ARGS[@]+"${SOURCE_ARGS[@]}"} \
    -t fangorn-ui-base:local \
    -f packages/infrastructure/docker/ui/Dockerfile.base .
  echo "Building UI production image..."
  if docker buildx build --no-cache --platform "$PLATFORM" --target prod -t fangorn-ui \
    ${SOURCE_ARGS[@]+"${SOURCE_ARGS[@]}"} \
    --build-arg BASE_IMAGE=fangorn-ui-base:local \
    -f packages/infrastructure/docker/ui/Dockerfile . && \
    docker tag fangorn-ui:latest "$(fangorn_first_party_image "$ECR_REGISTRY" "$ENV_NAME" ui):$TAG" && \
    docker push "$(fangorn_first_party_image "$ECR_REGISTRY" "$ENV_NAME" ui):$TAG"; then
    UI_RESULT="✓ $(fangorn_first_party_image "$ECR_REGISTRY" "$ENV_NAME" ui):$TAG"
  else
    UI_RESULT="✗ Failed"
  fi
}

build_flink() {
  echo ""
  echo "Building Flink image..."
  if docker buildx build --no-cache --platform "$PLATFORM" --target prod -t fangorn-flink \
    -f packages/infrastructure/docker/flink/Dockerfile . && \
    docker tag fangorn-flink:latest "$(fangorn_first_party_image "$ECR_REGISTRY" "$ENV_NAME" flink):$TAG" && \
    docker push "$(fangorn_first_party_image "$ECR_REGISTRY" "$ENV_NAME" flink):$TAG"; then
    FLINK_RESULT="✓ $(fangorn_first_party_image "$ECR_REGISTRY" "$ENV_NAME" flink):$TAG"
  else
    FLINK_RESULT="✗ Failed"
  fi
}

build_spark() {
  echo ""
  echo "Building Spark image..."
  if docker buildx build --no-cache --platform "$PLATFORM" --target prod -t fangorn-spark \
    -f packages/infrastructure/docker/spark/Dockerfile . && \
    docker tag fangorn-spark:latest "$(fangorn_first_party_image "$ECR_REGISTRY" "$ENV_NAME" spark):$TAG" && \
    docker push "$(fangorn_first_party_image "$ECR_REGISTRY" "$ENV_NAME" spark):$TAG"; then
    SPARK_RESULT="✓ $(fangorn_first_party_image "$ECR_REGISTRY" "$ENV_NAME" spark):$TAG"
  else
    SPARK_RESULT="✗ Failed"
  fi
}

push_helm() {
  echo ""
  echo "Pushing Helm chart (fangorn)..."

  aws ecr get-login-password --region "$AWS_REGION" | \
    helm registry login --username AWS --password-stdin "$ECR_REGISTRY"

  CHART_DIR="packages/infrastructure/helm/fangorn"
  CHART_NAME=$(grep "^name:" "$CHART_DIR/Chart.yaml" | awk '{print $2}')
  HELM_REPO="$(fangorn_chart_repository "$ECR_REGISTRY" "$ENV_NAME")"

  if CHART_TGZ=$(helm package "$CHART_DIR" --version "$HELM_VERSION" --app-version "$TAG" -d /tmp | awk '{print $NF}') && \
    helm push "$CHART_TGZ" "$HELM_REPO"; then
    HELM_RESULT="✓ $HELM_REPO/$CHART_NAME:$HELM_VERSION"
    rm -f "$CHART_TGZ"
  else
    HELM_RESULT="✗ Failed"
  fi
}

push_gateway() {
  echo ""
  echo "Pushing Helm chart (gateway)..."

  aws ecr get-login-password --region "$AWS_REGION" | \
    helm registry login --username AWS --password-stdin "$ECR_REGISTRY"

  CHART_DIR="packages/infrastructure/helm/gateway"
  CHART_NAME=$(grep "^name:" "$CHART_DIR/Chart.yaml" | awk '{print $2}')
  HELM_REPO="$(fangorn_chart_repository "$ECR_REGISTRY" "$ENV_NAME")"

  if CHART_TGZ=$(helm package "$CHART_DIR" --version "$HELM_VERSION" --app-version "$TAG" -d /tmp | awk '{print $NF}') && \
    helm push "$CHART_TGZ" "$HELM_REPO"; then
    GATEWAY_RESULT="✓ $HELM_REPO/$CHART_NAME:$HELM_VERSION"
    rm -f "$CHART_TGZ"
  else
    GATEWAY_RESULT="✗ Failed"
  fi
}

push_observability() {
  echo ""
  echo "Pushing Helm chart (observability)..."

  aws ecr get-login-password --region "$AWS_REGION" | \
    helm registry login --username AWS --password-stdin "$ECR_REGISTRY"

  CHART_DIR="packages/infrastructure/helm/observability"
  CHART_NAME=$(grep "^name:" "$CHART_DIR/Chart.yaml" | awk '{print $2}')
  HELM_REPO="$(fangorn_chart_repository "$ECR_REGISTRY" "$ENV_NAME")"

  if CHART_TGZ=$(helm package "$CHART_DIR" --version "$HELM_VERSION" --app-version "$TAG" -d /tmp | awk '{print $NF}') && \
    helm push "$CHART_TGZ" "$HELM_REPO"; then
    OBSERVABILITY_RESULT="✓ $HELM_REPO/$CHART_NAME:$HELM_VERSION"
    rm -f "$CHART_TGZ"
  else
    OBSERVABILITY_RESULT="✗ Failed"
  fi
}

print_summary() {
  echo ""
  echo "═══════════════════════════════════════════════════════════════════════════════"
  echo "                              Push Summary"
  echo "═══════════════════════════════════════════════════════════════════════════════"
  echo ""
  printf "%-10s │ %s\n" "Artifact" "Status"
  echo "───────────┼───────────────────────────────────────────────────────────────────"
  [[ -n "$PYTHON_RESULT" ]] && printf "%-10s │ %s\n" "python" "$PYTHON_RESULT"
  [[ -n "$UI_RESULT" ]] && printf "%-10s │ %s\n" "ui" "$UI_RESULT"
  [[ -n "$FLINK_RESULT" ]] && printf "%-10s │ %s\n" "flink" "$FLINK_RESULT"
  [[ -n "$SPARK_RESULT" ]] && printf "%-10s │ %s\n" "spark" "$SPARK_RESULT"
  [[ -n "$HELM_RESULT" ]] && printf "%-10s │ %s\n" "helm" "$HELM_RESULT"
  [[ -n "$GATEWAY_RESULT" ]] && printf "%-10s │ %s\n" "gateway" "$GATEWAY_RESULT"
  [[ -n "$OBSERVABILITY_RESULT" ]] && printf "%-13s │ %s\n" "observability" "$OBSERVABILITY_RESULT"
  echo ""
  echo "Image Tag:    $TAG"
  echo "Helm Version: $HELM_VERSION"
  echo ""
  echo "Next steps:"
  if [[ "$TAG" == "latest" ]]; then
    echo "  kubectl rollout restart deployment -n fangorn"
  else
    echo "  Redeploy with the new chart version: $HELM_VERSION"
    echo "  (TARGET=<env> make deploy-platform, or helm upgrade directly)"
  fi
  echo "═══════════════════════════════════════════════════════════════════════════════"
}

case "$MODE" in
  python)        build_python ;;
  ui)            build_ui ;;
  flink)         build_flink ;;
  spark)         build_spark ;;
  helm)          push_helm ;;
  gateway)       push_gateway ;;
  observability) push_observability ;;
  all)           build_python; build_ui; build_flink; build_spark; push_helm; push_gateway; push_observability ;;
  *)             echo "Usage: $0 <env-name> [python|ui|flink|spark|helm|gateway|observability|all|latest|release]"; exit 1 ;;
esac

print_summary
