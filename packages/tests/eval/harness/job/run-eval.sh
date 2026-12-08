#!/usr/bin/env bash
# Launch an eval harness job on the EKS cluster.
#
# Usage:
#   ./packages/tests/eval/harness/job/run-eval.sh benchmark opus-4.5 chat
#   TARGET=<env> ./packages/tests/eval/harness/job/run-eval.sh benchmark sonnet-4.6 chat
#
# Requires:
#   - kubectl configured for the target cluster
#   - Eval image pushed to ECR (same as platform python image)
#   - Workspace created (WORKSPACE_ID env or auto-detected)

set -euo pipefail

DATASET="${1:?Usage: run-eval.sh <dataset> <model> <mode>}"
MODEL="${2:?Usage: run-eval.sh <dataset> <model> <mode>}"
MODE="${3:-chat}"

TARGET="${TARGET:?TARGET is required: the environment to run the eval job in}"
WORKSPACE_ID="${WORKSPACE_ID:-ws-a91f5bcefe5c}"
IMAGE_TAG="${IMAGE_TAG:-latest}"
# Runs per scenario. Golden should run n>=3 so pass-stability (and flaky
# scenarios) are measurable rather than a single lucky/unlucky draw.
RUNS="${RUNS:-1}"
# Scenario-runs in flight at once (harness --concurrency). Keep the total across
# concurrently submitted Jobs well under the cluster's entmoot worker slots.
CONCURRENCY="${CONCURRENCY:-1}"
# Kill a wedged run after 6h (Job activeDeadlineSeconds).
ACTIVE_DEADLINE_SECONDS="${ACTIVE_DEADLINE_SECONDS:-21600}"
# Optional durable export (s3://bucket[/prefix]) and the git metadata stamped
# on it. Unset for ad-hoc runs; the scheduled sweep sets all four.
EXPORT_S3_URI="${EXPORT_S3_URI:-}"
EVAL_GIT_SHA="${EVAL_GIT_SHA:-$(git rev-parse HEAD 2>/dev/null || echo "")}"
EVAL_GIT_BRANCH="${EVAL_GIT_BRANCH:-$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo "")}"
EVAL_PIPELINE_ID="${EVAL_PIPELINE_ID:-}"
TIMESTAMP=$(date +%Y%m%d-%H%M%S)
BASELINE_NAME="${DATASET}-${MODEL}-${MODE}-${TIMESTAMP}"

# Resolve ECR registry
AWS_ACCOUNT="${AWS_ACCOUNT:-$(aws sts get-caller-identity --query Account --output text 2>/dev/null || true)}"
[[ -n "$AWS_ACCOUNT" ]] || { echo "ERROR: no AWS account: set AWS_ACCOUNT or AWS credentials" >&2; exit 1; }
AWS_REGION="${AWS_REGION:?AWS_REGION is required (no default region); set it in the environment}"
ECR_REGISTRY="${AWS_ACCOUNT}.dkr.ecr.${AWS_REGION}.amazonaws.com"

echo "╔══════════════════════════════════════════════════════════════╗"
echo "║  Fangorn Eval Job                                           ║"
echo "╠══════════════════════════════════════════════════════════════╣"
echo "║  Dataset:    ${DATASET}"
echo "║  Model:      ${MODEL}"
echo "║  Mode:       ${MODE}"
echo "║  Runs:       ${RUNS}"
echo "║  Concurrency: ${CONCURRENCY}"
echo "║  Target:     ${TARGET}"
echo "║  Workspace:  ${WORKSPACE_ID}"
echo "║  Image:      ${ECR_REGISTRY}/fangorn-${TARGET}-python:${IMAGE_TAG}"
echo "║  Baseline:   ${BASELINE_NAME}"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""

# k8s object names must be RFC 1123: lowercase alphanumerics + '-'. Dataset
# names use underscores (context_regression) and models carry dots (sonnet-4.6),
# so normalize both to hyphens/lowercase before building the Job name.
JOB_NAME="eval-${DATASET}-${MODEL}-$(echo $TIMESTAMP | tail -c 7)"
JOB_NAME=$(echo "$JOB_NAME" | tr '[:upper:]' '[:lower:]' | tr '_.' '--')
EVAL_IMAGE="${ECR_REGISTRY}/fangorn-${TARGET}-eval:${IMAGE_TAG}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../../../.." && pwd)"

# Cognito client the pod authenticates as. Defaults to the machine client
# (ID from helm values or SSM, secret from fangorn-auth-secrets); a caller can
# supply another client by setting all three COGNITO_CLIENT_ID /
# COGNITO_SECRET_NAME / COGNITO_SECRET_KEY.
COGNITO_DOMAIN="${COGNITO_DOMAIN:-https://fangorn-${TARGET}-auth.auth.${AWS_REGION}.amazoncognito.com}"
if [[ -z "${COGNITO_CLIENT_ID:-}" ]]; then
    COGNITO_CLIENT_ID="${COGNITO_MACHINE_CLIENT_ID:-$(helm get values fangorn -n fangorn-platform 2>/dev/null | grep machineClientId | awk '{print $2}')}"
    if [[ -z "$COGNITO_CLIENT_ID" ]]; then
        COGNITO_CLIENT_ID=$(aws ssm get-parameter --name "/fangorn/${TARGET}/cognito/machine-client-id" --region "$AWS_REGION" --query "Parameter.Value" --output text 2>/dev/null || echo "")
    fi
fi
COGNITO_SECRET_NAME="${COGNITO_SECRET_NAME:-fangorn-auth-secrets}"
COGNITO_SECRET_KEY="${COGNITO_SECRET_KEY:-COGNITO_MACHINE_CLIENT_SECRET}"

# Build and push eval image if --build flag passed
if [[ "${BUILD:-false}" == "true" ]] || [[ "${4:-}" == "--build" ]]; then
    echo "Building eval image..."
    aws ecr get-login-password --region "$AWS_REGION" | docker login --username AWS --password-stdin "$ECR_REGISTRY" 2>/dev/null

    # Create ECR repo if it doesn't exist
    aws ecr create-repository --repository-name "fangorn-${TARGET}-eval" --region "$AWS_REGION" 2>/dev/null || true

    BASE_IMAGE="${ECR_REGISTRY}/fangorn-${TARGET}-python:${IMAGE_TAG}"
    docker buildx build --platform linux/amd64 --provenance=false \
        --build-arg BASE_IMAGE="$BASE_IMAGE" \
        -t "$EVAL_IMAGE" \
        -f "$SCRIPT_DIR/Dockerfile" \
        --push "$REPO_ROOT"
    echo "✓ Eval image pushed: $EVAL_IMAGE"
    echo ""
fi

# Generate job manifest from template
export DATASET MODEL MODE TARGET WORKSPACE_ID IMAGE_TAG ECR_REGISTRY BASELINE_NAME TIMESTAMP JOB_NAME RUNS CONCURRENCY \
    ACTIVE_DEADLINE_SECONDS COGNITO_DOMAIN COGNITO_CLIENT_ID COGNITO_SECRET_NAME COGNITO_SECRET_KEY \
    EXPORT_S3_URI EVAL_GIT_SHA EVAL_GIT_BRANCH EVAL_PIPELINE_ID

envsubst < "$SCRIPT_DIR/eval-job.yaml" | kubectl apply -f -
# Callers that wait on the Job (the scheduled sweep) read its name from here.
if [[ -n "${JOB_NAME_FILE:-}" ]]; then
    echo "$JOB_NAME" >> "$JOB_NAME_FILE"
fi

echo ""
echo "Job submitted: ${JOB_NAME}"
echo ""
echo "Track progress:"
echo "  kubectl logs -f job/${JOB_NAME} -n fangorn-platform"
echo ""
echo "Check status:"
echo "  kubectl get job ${JOB_NAME} -n fangorn-platform"
echo ""
echo "Results will appear in MLflow at:"
echo "  http://localhost:5000 (port-forward needed for browser access)"
