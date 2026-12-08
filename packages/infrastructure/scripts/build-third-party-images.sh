#!/usr/bin/env bash
# Build the third-party images Fangorn patches (docker/third-party/<name>/, see
# operator-images.manifest) into the local docker daemon, tagged with the
# upstream reference each replaces, and print those references.
#
# A cluster with no registry pulls each image by its upstream reference, so a
# local k3s that imports these runs the patched images instead. That is why
# these keep the upstream tag rather than the ship tag (image_ship_tag) a
# registry gets: the local deploys (MODE=local, make dev-infra) set the
# upstream tags, so a local k3s that never ran this still pulls upstream. Only
# this daemon and the k3s it is imported into ever see them; nothing is pushed.
#
# Usage: build-third-party-images.sh [name...]   (default: every one)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../operator-versions.env
source "$SCRIPT_DIR/../operator-versions.env"
# shellcheck source=_manifest-lib.sh
source "$SCRIPT_DIR/_manifest-lib.sh"

names=("$@")
if [[ ${#names[@]} -eq 0 ]]; then
  for name in "${ALL_IMAGE_NAMES[@]}"; do
    if image_build_dir "$name" >/dev/null; then
      names+=("$name")
    fi
  done
fi

for name in "${names[@]}"; do
  if ! image_build_dir "$name" >/dev/null; then
    echo "Error: $name has no docker/third-party/$name/Dockerfile" >&2
    exit 1
  fi
  ref="$(image_source "$name"):$(image_tag "$name")"
  echo "Building $name as $ref..." >&2
  build_image "$name" "$ref" --pull >&2
  echo "$ref"
done
