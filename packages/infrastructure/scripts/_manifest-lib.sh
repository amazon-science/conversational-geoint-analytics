#!/usr/bin/env bash
# Shared loader for the operator image/chart manifests.
#
# Sourcing this file (after operator-versions.env) populates:
#   IMAGES=()  from operator-images.manifest  — entries "name|source|tag|ecr_repo"
#   CHARTS=()  from operator-charts.manifest  — entries "name|type|source|version"
#   FILES=()   from operator-files.manifest   — entries "name|source"
# with all ${VAR} references resolved against the current environment.
#
# Also provides field lookup helpers used by the consuming scripts:
#   image_source/image_tag/image_ecr_repo/image_build_dir/image_ship_tag <name>
#   chart_type/chart_source/chart_version <name>
#   file_source <name>
# and the ECR names a row is mirrored under (the repos ecr-stack.ts creates):
#   ecr_chart_namespace <env>        fangorn-<env>-helm  (helm push target)
#   ecr_chart_repo <env> <name>      fangorn-<env>-helm/<name>
#   ecr_chart_tag <version>          the OCI tag helm push stores <version> as
#   ecr_image_repo <env> <ecr_repo>  fangorn-<env>/<ecr_repo>
#
# Callers must `source operator-versions.env` BEFORE sourcing this file —
# unresolved version variables fail hard (set -u style) rather than expanding
# to empty tags.

_MANIFEST_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_MANIFEST_DIR="$(cd "$_MANIFEST_LIB_DIR/.." && pwd)"
_MANIFEST_REPO_ROOT="$(cd "$_MANIFEST_DIR/../.." && pwd)"

# Read a manifest file into an array, expanding ${VAR} references.
# eval is safe here: manifest lines are repo-controlled, same trust level as
# operator-versions.env which is already `source`d.
_load_manifest() {
    local file="$1" __out="$2" line resolved
    local -a entries=()

    if [[ ! -f "$file" ]]; then
        echo "Error: manifest not found: $file" >&2
        return 1
    fi

    while IFS= read -r line; do
        [[ -z "$line" || "$line" == \#* ]] && continue
        if ! resolved=$(eval "set -u; echo \"$line\""); then
            echo "Error: unresolved variable in manifest line: $line" >&2
            echo "(did you source operator-versions.env first?)" >&2
            return 1
        fi
        entries+=("$resolved")
    done < "$file"

    # Assign to the caller-named array (bash 3.2 compatible — no namerefs)
    eval "$__out=(\"\${entries[@]}\")"
}

_load_manifest "$_MANIFEST_DIR/operator-images.manifest" IMAGES
_load_manifest "$_MANIFEST_DIR/operator-charts.manifest" CHARTS
_load_manifest "$_MANIFEST_DIR/operator-files.manifest" FILES

ALL_IMAGE_NAMES=()
for entry in "${IMAGES[@]}"; do
  ALL_IMAGE_NAMES+=("${entry%%|*}")
done

ALL_CHART_NAMES=()
for entry in "${CHARTS[@]}"; do
  ALL_CHART_NAMES+=("${entry%%|*}")
done

# Field lookup helpers — parse the pipe-delimited entries
_manifest_field() {
  local name="$1" field_idx="$2"
  shift 2
  local entry
  for entry in "$@"; do
    if [[ "${entry%%|*}" == "$name" ]]; then
      echo "$entry" | cut -d'|' -f"$field_idx"
      return 0
    fi
  done
  return 1
}

image_source()   { _manifest_field "$1" 2 "${IMAGES[@]}"; }
image_tag()      { _manifest_field "$1" 3 "${IMAGES[@]}"; }
image_ecr_repo() { _manifest_field "$1" 4 "${IMAGES[@]}"; }

# The directory of the Dockerfile Fangorn builds an image from, for an image
# with one: docker/third-party/<name>/ (see operator-images.manifest). Fails
# for an image that is mirrored as upstream publishes it.
image_build_dir() {
  local dir="$_MANIFEST_DIR/docker/third-party/$1"
  [[ -f "$dir/Dockerfile" ]] && echo "$dir"
}

# image_ship_tag <name>
# The tag an image goes out under in a registry. An image mirrored as upstream
# publishes it keeps its upstream tag. An image Fangorn rebuilds ships as
# <upstream tag>-fangorn.<hash>, the hash over everything its build reads, as
# scripts/rebuild-stamp.sh third-party/<name> defines it. The tag changes exactly when the build inputs do, so
# each tag names one build, and a deploy that sets it rolls the pods then.
image_ship_tag() {
  local name="$1" source tag
  source="$(image_source "$name")" || return 1
  tag="$(image_tag "$name")"
  if ! image_build_dir "$name" >/dev/null; then
    echo "$tag"
    return 0
  fi
  BASE_IMAGE="$source:$tag" SECURITY_PATCH_EPOCH="${SECURITY_PATCH_EPOCH:-}" \
    sh "$_MANIFEST_LIB_DIR/rebuild-stamp.sh" --ship-tag "third-party/$name" \
    "$_MANIFEST_REPO_ROOT"
}

# build_image <name> <ref> [docker build options...]
# Builds an image's docker/third-party/<name>/ Dockerfile FROM the upstream
# image its manifest row names, tagged <ref> in the local docker daemon, with
# the committed SECURITY_PATCH_EPOCH (operator-versions.env). The build context
# is the repository root, as for Fangorn's own images.
build_image() {
  local name="$1" ref="$2" dir
  shift 2
  dir="$(image_build_dir "$name")" || return 1
  docker build "$@" \
    --build-arg "BASE_IMAGE=$(image_source "$name"):$(image_tag "$name")" \
    --build-arg "SECURITY_PATCH_EPOCH=${SECURITY_PATCH_EPOCH:?SECURITY_PATCH_EPOCH is unset (source operator-versions.env)}" \
    -f "$dir/Dockerfile" -t "$ref" "$_MANIFEST_REPO_ROOT"
}

chart_type()    { _manifest_field "$1" 2 "${CHARTS[@]}"; }
chart_source()  { _manifest_field "$1" 3 "${CHARTS[@]}"; }
chart_version() { _manifest_field "$1" 4 "${CHARTS[@]}"; }

file_source() { _manifest_field "$1" 2 "${FILES[@]}"; }

# ECR names — one definition for the mirror scripts (which push there) and
# verify-ecr-mirror.sh (which checks there). install.sh ships alone in the
# air-gap bundle and spells the same names inline; test_ecr_mirror_names.py
# pins it to these.
ecr_chart_namespace() { printf 'fangorn-%s-helm\n' "$1"; }
ecr_chart_repo()      { printf '%s/%s\n' "$(ecr_chart_namespace "$1")" "$2"; }
ecr_image_repo()      { printf 'fangorn-%s/%s\n' "$1" "$2"; }

# OCI tags cannot carry `+`, so helm push stores chart version 1.2.3+abc under
# the tag 1.2.3_abc (and helm's --version maps it back on pull/show).
ecr_chart_tag() { local version="$1"; printf '%s\n' "${version//+/_}"; }
