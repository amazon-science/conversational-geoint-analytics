#!/usr/bin/env bash
# Rebuild a prod image with changed source, offline, on the image we shipped.
#
# Usage: rebuild-from-bundle.sh --image python --base <image> --tag <image>
#                               [--push] [--import-k3s]
#        rebuild-from-bundle.sh --image ui --base <image> --deps <image>
#                               --tag <image> [--push] [--import-k3s]
#
#   --base <image>   the shipped prod image (pulled if it isn't loaded)
#   --deps <image>   ui only: the shipped fangorn-ui:dev, whose node_modules
#                    the build uses
#   --tag <image>    the image to build
#   --push           push --tag with your docker login
#   --import-k3s     import --tag into this node's k3s (sudo k3s ctr images import)
#
# See docs/deployment/build-from-source.md (Rebuilding on the shipped image).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"

IMAGE=""
BASE=""
DEPS=""
TAG=""
PUSH=false
IMPORT_K3S=false

usage() {
  sed -n '2,/^[^#]/{ /^#/s/^# \{0,1\}//p; }' "$0"
  exit "${1:-1}"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --image) IMAGE="${2:-}"; shift ;;
    --base) BASE="${2:-}"; shift ;;
    --deps) DEPS="${2:-}"; shift ;;
    --tag) TAG="${2:-}"; shift ;;
    --push) PUSH=true ;;
    --import-k3s) IMPORT_K3S=true ;;
    -h|--help) usage 0 ;;
    *) echo "Unknown argument: $1" >&2; usage ;;
  esac
  shift
done

if [[ -z "$IMAGE" || -z "$BASE" || -z "$TAG" ]]; then
  echo "Error: --image, --base and --tag are required." >&2
  usage
fi
case "$IMAGE:${DEPS:+deps}" in
  python:|ui:deps) ;;
  python:deps) echo "Error: --deps is for --image ui only." >&2; exit 1 ;;
  ui:) echo "Error: --image ui needs --deps, the shipped fangorn-ui:dev." >&2; exit 1 ;;
  *) echo "Error: --image must be python or ui (got '$IMAGE')." >&2; exit 1 ;;
esac

# A name with no registry host (fangorn-python:prod, as docker load leaves it)
# is local only: pulling it would go to docker.io.
pull_if_missing() {
  if docker image inspect "$1" >/dev/null 2>&1; then
    return
  fi
  case "${1%%/*}" in
    *.*|*:*|localhost)
      if [[ "$1" == */* ]]; then
        echo "Pulling $1"
        docker pull "$1"
        return
      fi ;;
  esac
  echo "Error: $1 isn't loaded and names no registry; docker load its bundle tarball first." >&2
  exit 1
}

platform_of() {
  docker image inspect "$1" --format '{{.Os}}/{{.Architecture}}'
}

stamp_of() {
  docker image inspect "$1" --format '{{index .Config.Labels "fangorn.rebuild-stamp"}}'
}

pull_if_missing "$BASE"
PLATFORM="$(platform_of "$BASE")"
STAMP="$(stamp_of "$BASE")"
# The refusal the build would give, before an image from a release without the
# stamp fails the build some less readable way.
if [[ -z "$STAMP" ]]; then
  cat >&2 <<EOF
Can't rebuild on top of the shipped image:
  - the shipped image has no fangorn.rebuild-stamp label
These changes need the full image build, against your package mirrors. See docs/deployment/build-from-source.md.
EOF
  exit 1
fi
BUILD_ARGS=(--build-arg "BASE_IMAGE=$BASE" --build-arg "SHIPPED_STAMP=$STAMP")
if [[ -n "$DEPS" ]]; then
  pull_if_missing "$DEPS"
  if [[ "$(platform_of "$DEPS")" != "$PLATFORM" ]]; then
    echo "Error: --deps is $(platform_of "$DEPS") but --base is $PLATFORM." >&2
    exit 1
  fi
  if [[ "$(stamp_of "$DEPS")" != "$STAMP" ]]; then
    echo "Error: --deps and --base come from different releases: their fangorn.rebuild-stamp labels differ." >&2
    exit 1
  fi
  BUILD_ARGS+=(--build-arg "DEPS_IMAGE=$DEPS")
fi

# The docker-driver builder, named after the context, sees the local image
# store; another builder would try to pull a loaded BASE.
echo "Building $TAG on $BASE ($PLATFORM), no network"
docker buildx build --builder "$(docker context show)" --load \
  --network none --progress plain --platform "$PLATFORM" \
  -f "$REPO_ROOT/packages/infrastructure/docker/$IMAGE/Dockerfile.overlay" \
  "${BUILD_ARGS[@]}" -t "$TAG" "$REPO_ROOT"

if [[ "$PUSH" == true ]]; then
  docker push "$TAG"
fi
if [[ "$IMPORT_K3S" == true ]]; then
  docker save "$TAG" | sudo k3s ctr images import -
fi

echo "Built $TAG."
