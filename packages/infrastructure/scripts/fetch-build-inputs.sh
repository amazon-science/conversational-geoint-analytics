#!/bin/sh
# Download the image build inputs that no package mirror serves.
#
# Usage: fetch-build-inputs.sh [--platform <os>/<arch>] [--out <dir>] [--dry-run]
#
# Today that is the DuckDB extensions. heartwood's pool LOADs them from
# DUCKDB_EXTENSION_DIR with autoinstall off, so they must be in the image. This
# script is the only place they are downloaded: the Dockerfiles COPY the result,
# which lets an image build run with no internet access once it is fetched.
#
#   --platform  the image platform, default linux/<this machine's arch>. Use
#               osx/arm64 etc. for a host cache (see local-development.md).
#   --out       the extension directory to fill, default
#               docker/build-inputs/<os>_<arch>/duckdb-extensions (what the
#               Dockerfiles COPY). Only the default has other versions removed.
#   --dry-run   print each download instead of running it.
#
# The DuckDB version is the duckdb== pin in src/heartwood/pyproject.toml.
# Extensions already present are kept, so in a checkout that already carries the
# inputs this downloads nothing.
# The two lists equal fangorn.heartwood.duckdb.extensions.DEFAULT_EXTENSIONS, asserted by
# packages/infrastructure/scripts/tests/test_version_lockstep.py.
set -eu

CORE_EXTENSIONS="spatial httpfs aws iceberg avro"
COMMUNITY_EXTENSIONS="h3"

repo_root=$(cd "$(dirname "$0")/../../.." && pwd)

case "$(uname -m)" in
    x86_64 | amd64) platform=linux/amd64 ;;
    aarch64 | arm64) platform=linux/arm64 ;;
    *) platform="" ;;
esac
out=""
prune=true
dry_run=false

while [ $# -gt 0 ]; do
    case "$1" in
        --platform) platform=$2; shift ;;
        --out) out=$2; prune=false; shift ;;
        --dry-run) dry_run=true ;;
        *) echo "fetch-build-inputs.sh: unknown option $1" >&2; exit 2 ;;
    esac
    shift
done

case "$platform" in
    linux/amd64 | linux/arm64 | osx/amd64 | osx/arm64) ;;
    *) echo "fetch-build-inputs.sh: unsupported platform '$platform'" >&2; exit 2 ;;
esac
duckdb_platform=$(echo "$platform" | tr / _)

version=$(sed -n 's/.*"duckdb==\([^"]*\)".*/\1/p' "$repo_root/src/heartwood/pyproject.toml" | head -n 1)
if [ -z "$version" ]; then
    echo "fetch-build-inputs.sh: no duckdb== pin in src/heartwood/pyproject.toml" >&2
    exit 1
fi

out=${out:-$repo_root/packages/infrastructure/docker/build-inputs/$duckdb_platform/duckdb-extensions}
dir="$out/v$version/$duckdb_platform"

# Download to a file rather than piping into gunzip: sh has no pipefail, so a
# failed curl would leave gunzip writing an empty extension and a green build.
fetch() {
    target="$dir/$2.duckdb_extension"
    url="https://$1/v$version/$duckdb_platform/$2.duckdb_extension.gz"
    if [ -s "$target" ]; then
        return 0
    fi
    if $dry_run; then
        echo "$url -> $target"
        return 0
    fi
    if ! curl -fsSL "$url" -o "$target.gz"; then
        rm -f "$target.gz"
        echo "fetch-build-inputs.sh: cannot download $url" >&2
        echo "  Without internet access, copy packages/infrastructure/docker/build-inputs/" >&2
        echo "  from the source bundle of the release you checked out." >&2
        exit 1
    fi
    gunzip -f "$target.gz"
    test -s "$target"
}

if ! $dry_run; then
    mkdir -p "$dir"
fi
if $prune && ! $dry_run; then
    for stale in "$out"/v*; do
        if [ "$stale" != "$out/v$version" ] && [ -d "$stale" ]; then
            rm -rf "$stale"
        fi
    done
fi

for ext in $CORE_EXTENSIONS; do fetch extensions.duckdb.org "$ext"; done
for ext in $COMMUNITY_EXTENSIONS; do fetch community-extensions.duckdb.org "$ext"; done
