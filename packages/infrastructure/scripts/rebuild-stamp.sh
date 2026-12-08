#!/bin/sh
# Print the rebuild stamp of a prod image, a hash over the tracked files a
# source-only rebuild on the shipped image can't change, or with --inputs those
# files.
#
# Usage: rebuild-stamp.sh [--inputs] <python|ui> [<repository root>]
#        rebuild-stamp.sh [--inputs|--ship-tag] third-party/<name> [<repository root>]
#
# See docs/deployment/build-from-source.md (Rebuilding on the shipped image).
#
# third-party/<name> stamps a third-party image Fangorn rebuilds
# (docker/third-party/<name>/Dockerfile, see operator-images.manifest): a hash
# over that Dockerfile, every repository file it COPYs or ADDs (a COPY --from=
# stage copy is not one), the BASE_IMAGE it is built FROM, and, when the
# Dockerfile declares ARG SECURITY_PATCH_EPOCH, that epoch. BASE_IMAGE and
# SECURITY_PATCH_EPOCH come from the environment, as they are passed to the
# build. --ship-tag prints the tag the rebuild ships under instead:
# <BASE_IMAGE's tag>-fangorn.<the stamp's first 12 hex digits>. Nothing here
# reads the network or the clock, so every caller computes the same tag.
set -eu

mode=stamp
case "${1:-}" in
  --inputs) mode=inputs; shift ;;
  --ship-tag) mode=ship-tag; shift ;;
esac
image=${1:-}
root=${2:-$(cd "$(dirname "$0")/../../.." && pwd)}
docker=packages/infrastructure/docker
usage() {
  echo "Usage: $0 [--inputs] <python|ui> [<repository root>]" >&2
  echo "       $0 [--inputs|--ship-tag] third-party/<name> [<repository root>]" >&2
  exit 2
}

# The repository files a Dockerfile COPYs or ADDs: every source of each such
# instruction (continuation lines joined), less its options and destination.
# A --from= copy reads another stage, not the repository.
copied_files() {
  awk '
    /\\$/ { line = line substr($0, 1, length($0) - 1) " "; next }
    {
      line = line $0
      n = split(line, w, " ")
      line = ""
      if (toupper(w[1]) != "COPY" && toupper(w[1]) != "ADD") next
      k = 0
      for (i = 2; i <= n; i++) {
        if (w[i] ~ /^--from=/) next
        if (w[i] ~ /^--/) continue
        src[++k] = w[i]
      }
      for (i = 1; i < k; i++) print src[i]
    }' "$1"
}

third_party=false
case "$image" in
  python) inputs="uv.lock packages/infrastructure/scripts/fetch-build-inputs.sh" ;;
  ui) inputs="package.json package-lock.json" ;;
  third-party/?*)
    third_party=true
    dockerfile="$docker/$image/Dockerfile"
    [ -f "$root/$dockerfile" ] || {
      echo "rebuild-stamp.sh: $root/$dockerfile is missing" >&2; exit 1; }
    inputs="$dockerfile $(copied_files "$root/$dockerfile" | sort -u | tr '\n' ' ')"
    ;;
  *) usage ;;
esac
if [ "$third_party" = false ]; then
  [ "$mode" = ship-tag ] && usage
  inputs="$inputs $docker/$image/Dockerfile $docker/$image/Dockerfile.base"
  inputs="$inputs $docker/build-sources.sh"
fi
if [ "$mode" = inputs ]; then
  # shellcheck disable=SC2086
  printf '%s\n' $inputs
  exit 0
fi

if command -v sha256sum >/dev/null 2>&1; then
  sum=sha256sum
else
  sum="shasum -a 256"
fi

cd "$root"
for input in $inputs; do
  [ -f "$input" ] || { echo "rebuild-stamp.sh: $root/$input is missing" >&2; exit 1; }
done
# shellcheck disable=SC2086
sums=$($sum $inputs)
if [ "$third_party" = true ]; then
  : "${BASE_IMAGE:?rebuild-stamp.sh: BASE_IMAGE is required for $image}"
  sums="$sums
BASE_IMAGE=$BASE_IMAGE"
  if grep -q '^ARG SECURITY_PATCH_EPOCH' "$dockerfile"; then
    : "${SECURITY_PATCH_EPOCH:?rebuild-stamp.sh: SECURITY_PATCH_EPOCH is required for $image}"
    sums="$sums
SECURITY_PATCH_EPOCH=$SECURITY_PATCH_EPOCH"
  fi
fi
stamp=$(printf '%s\n' "$sums" | $sum | cut -d' ' -f1)
if [ "$mode" = ship-tag ]; then
  printf '%s-fangorn.%s\n' "${BASE_IMAGE##*:}" "$(printf '%s' "$stamp" | cut -c1-12)"
else
  printf '%s\n' "$stamp"
fi
