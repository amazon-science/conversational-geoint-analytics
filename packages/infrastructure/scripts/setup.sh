#!/usr/bin/env bash
# Bootstrap a Fangorn dev environment on an air-gapped EC2.
#
# Runs on an EKS/ECS-optimized EC2 instance (Docker pre-installed).
# Loads the fangorn-dev image and starts an interactive development container
# with access to AWS credentials and the EKS cluster.
#
# Usage:
#   ./setup.sh [options]
#
# Options:
#   --bundle-dir <dir>   Directory containing bundle tarballs (default: current dir)
#   --name <name>        Container name (default: fangorn-dev)
#   --detach             Start container in background (default: interactive)
#   --eks-cluster <name> EKS cluster name to configure kubeconfig
#   --region <region>    AWS region (required; no default)
#   --shell              Drop into a shell after setup (default if not --detach)
#
# Prerequisites:
#   - Docker installed (EKS/ECS AMI provides this)
#   - fangorn-dev-env-*.tar.gz bundle in --bundle-dir
#   - AWS credentials available (instance profile or env vars)
#   - Network access to ECR and EKS API (private endpoints)
#
# What this script does:
#   1. Loads the fangorn-dev Docker image from the bundle
#   2. Starts the container with AWS creds forwarded
#   3. Configures kubectl to talk to the target EKS cluster
#   4. Mounts bundle tarballs into /bundles for install.sh
#
# Once inside the container you can:
#   - Run install.sh to push images/charts to ECR
#   - Run tests, lint, build — full dev toolchain available
#   - Use claude-code, kiro-cli, opencode, or codex for AI-assisted development

set -euo pipefail

BUNDLE_DIR="."
CONTAINER_NAME="fangorn-dev"
DETACH=false
EKS_CLUSTER=""
AWS_REGION="${AWS_REGION:-}"
DROP_SHELL=true

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bundle-dir)   BUNDLE_DIR="$2"; shift ;;
    --name)         CONTAINER_NAME="$2"; shift ;;
    --detach)       DETACH=true; DROP_SHELL=false ;;
    --eks-cluster)  EKS_CLUSTER="$2"; shift ;;
    --region)       AWS_REGION="$2"; shift ;;
    --shell)        DROP_SHELL=true ;;
    -h|--help)
      sed -n '2,/^[^#]/{ /^#/s/^# \?//p }' "$0"
      exit 0
      ;;
    *) echo "Unknown option: $1"; exit 1 ;;
  esac
  shift
done

: "${AWS_REGION:?AWS_REGION is required (no default region); set it or pass --region}"

echo "═══════════════════════════════════════════════════════════════════════════════"
echo "  Fangorn Dev Environment Setup"
echo "═══════════════════════════════════════════════════════════════════════════════"
echo "  Bundle dir:  $BUNDLE_DIR"
echo "  Container:   $CONTAINER_NAME"
echo "  EKS Cluster: ${EKS_CLUSTER:-"(will configure inside container)"}"
echo "  Region:      $AWS_REGION"
echo "═══════════════════════════════════════════════════════════════════════════════"
echo ""

if docker image inspect fangorn-dev:latest &>/dev/null; then
  echo "fangorn-dev:latest already loaded."
else
  DEV_ENV_BUNDLE=$(ls "$BUNDLE_DIR"/fangorn-dev-env-*.tar.gz 2>/dev/null | sort -V | tail -1)
  if [[ -z "$DEV_ENV_BUNDLE" ]]; then
    echo "Error: No fangorn-dev-env-*.tar.gz found in $BUNDLE_DIR"
    exit 1
  fi

  echo "Extracting dev image from $(basename "$DEV_ENV_BUNDLE")..."
  EXTRACT_DIR=$(mktemp -d)
  tar -xzf "$DEV_ENV_BUNDLE" -C "$EXTRACT_DIR"

  echo "Loading fangorn-dev:latest into Docker..."
  docker load -i "$EXTRACT_DIR/fangorn-dev.tar"
  rm -rf "$EXTRACT_DIR"
fi

echo ""

if docker container inspect "$CONTAINER_NAME" &>/dev/null; then
  echo "Stopping existing container '$CONTAINER_NAME'..."
  docker rm -f "$CONTAINER_NAME" >/dev/null
fi

BUNDLE_DIR_ABS="$(cd "$BUNDLE_DIR" && pwd)"

DOCKER_ARGS=(
  --name "$CONTAINER_NAME"
  --hostname fangorn-dev
  -v "$BUNDLE_DIR_ABS:/bundles:ro"
  -w /app
  -e "AWS_REGION=$AWS_REGION"
  -e "AWS_DEFAULT_REGION=$AWS_REGION"
)

# Forward AWS credentials from instance metadata or environment
if [[ -n "${AWS_ACCESS_KEY_ID:-}" ]]; then
  DOCKER_ARGS+=(
    -e "AWS_ACCESS_KEY_ID=$AWS_ACCESS_KEY_ID"
    -e "AWS_SECRET_ACCESS_KEY=$AWS_SECRET_ACCESS_KEY"
  )
  [[ -n "${AWS_SESSION_TOKEN:-}" ]] && DOCKER_ARGS+=(-e "AWS_SESSION_TOKEN=$AWS_SESSION_TOKEN")
elif [[ -f "${AWS_SHARED_CREDENTIALS_FILE:-$HOME/.aws/credentials}" ]]; then
  CREDENTIALS_FILE="${AWS_SHARED_CREDENTIALS_FILE:-$HOME/.aws/credentials}"
  CONTAINER_HOME=$(docker image inspect -f '{{range .Config.Env}}{{println .}}{{end}}' \
    fangorn-dev:latest | sed -n 's/^HOME=//p')
  if [[ -z "$CONTAINER_HOME" ]]; then
    echo "Error: fangorn-dev:latest declares no HOME, so there is nowhere to mount AWS credentials." >&2
    exit 1
  fi
  CREDENTIAL_MOUNTS=(-v "$CREDENTIALS_FILE:${CONTAINER_HOME}/.aws/credentials:ro")
  [[ -f "${AWS_CONFIG_FILE:-$HOME/.aws/config}" ]] && \
    CREDENTIAL_MOUNTS+=(-v "${AWS_CONFIG_FILE:-$HOME/.aws/config}:${CONTAINER_HOME}/.aws/config:ro")
  if ! CONTAINER_UID=$(docker run --rm "${CREDENTIAL_MOUNTS[@]}" --entrypoint sh fangorn-dev:latest \
      -c 'test -r "$1" || { id -u; exit 1; }' sh "${CONTAINER_HOME}/.aws/credentials"); then
    echo "Error: the dev container runs as uid ${CONTAINER_UID:-?} and cannot read $CREDENTIALS_FILE." >&2
    echo "  Run setup.sh as that uid, make the file readable to it, or export" >&2
    echo "  AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY and AWS_SESSION_TOKEN before running setup.sh." >&2
    exit 1
  fi
  DOCKER_ARGS+=("${CREDENTIAL_MOUNTS[@]}")
else
  # Use instance profile via IMDSv2 — container needs host networking
  DOCKER_ARGS+=(--network host)
fi

[[ -n "$EKS_CLUSTER" ]] && DOCKER_ARGS+=(-e "EKS_CLUSTER=$EKS_CLUSTER")

if [[ "$DETACH" == "true" ]]; then
  echo "Starting dev container (detached)..."
  docker run -d "${DOCKER_ARGS[@]}" fangorn-dev:latest sleep infinity
  echo ""
  echo "Container '$CONTAINER_NAME' is running."
  echo ""
  echo "  Attach:   docker exec -it $CONTAINER_NAME bash"
  echo "  Logs:     docker logs $CONTAINER_NAME"
  echo "  Stop:     docker stop $CONTAINER_NAME"
  echo ""

  if [[ -n "$EKS_CLUSTER" ]]; then
    echo "Configuring kubectl for EKS cluster '$EKS_CLUSTER'..."
    docker exec "$CONTAINER_NAME" \
      aws eks update-kubeconfig --name "$EKS_CLUSTER" --region "$AWS_REGION" 2>/dev/null || \
      echo "  Warning: Could not configure kubeconfig. Run manually inside container."
  fi
else
  echo "Starting dev container (interactive)..."
  echo ""

  INIT_SCRIPT='#!/bin/bash
echo ""
echo "═══════════════════════════════════════════════════════════════════"
echo "  Fangorn Dev Environment"
echo "═══════════════════════════════════════════════════════════════════"
echo ""
echo "  Bundles available at: /bundles/"
ls /bundles/fangorn-*.tar.gz 2>/dev/null | while read -r f; do echo "    $(basename "$f")"; done
echo ""

# Configure EKS kubeconfig if cluster specified
if [[ -n "${EKS_CLUSTER:-}" ]]; then
  echo "  Configuring kubectl for EKS: $EKS_CLUSTER..."
  aws eks update-kubeconfig --name "$EKS_CLUSTER" --region "$AWS_REGION" 2>/dev/null && \
    echo "  kubectl configured." || echo "  Warning: kubeconfig setup failed."
  echo ""
fi

echo "  Quick start:"
echo "    packages/infrastructure/scripts/install.sh <env> --bundle-dir /bundles   # Push to ECR"
echo "    TARGET=<env> BUNDLE_DIR=/bundles make bootstrap-env                      # Push + deploy"
echo ""
echo "═══════════════════════════════════════════════════════════════════"
echo ""
exec bash'

  docker run -it --rm "${DOCKER_ARGS[@]}" fangorn-dev:latest bash -c "$INIT_SCRIPT"
fi
