#!/bin/sh
# Print the docker build args that point image builds at your package sources.
#
# Usage: build-sources-args.sh            # one --build-arg=KEY=VALUE per line
#
# Reads packages/infrastructure/docker/build-sources.local.env, or the file named
# by BUILD_SOURCES. A missing file prints nothing, so the builds keep their public
# defaults. A key this script does not know is an error rather than being ignored,
# so a typo cannot silently fall back to the public internet.
#
# The keys are the ARGs the Dockerfiles declare for their sources; the table in
# docs/deployment/build-from-source.md lists them (asserted by
# packages/infrastructure/scripts/tests/test_build_sources.py).
set -eu

KEYS="PYTHON_IMAGE NODE_IMAGE UV_IMAGE PIP_INDEX_URL PIP_TRUSTED_HOST NPM_REGISTRY APT_MIRROR APK_MIRROR"

repo_root=$(cd "$(dirname "$0")/../../.." && pwd)
file=${BUILD_SOURCES:-$repo_root/packages/infrastructure/docker/build-sources.local.env}

[ -f "$file" ] || exit 0

fail() {
    echo "build-sources-args.sh: $file: $1" >&2
    status=1
}

status=0
while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
        '' | '#'*) continue ;;
        *=*) ;;
        *) fail "not KEY=VALUE: '$line'"; continue ;;
    esac
    key=${line%%=*}
    value=${line#*=}
    case "$value" in
        \"*\" | \'*\') value=${value#?}; value=${value%?} ;;
    esac
    case " $KEYS " in
        *" $key "*) if [ -n "$value" ]; then echo "--build-arg=$key=$value"; fi ;;
        *) fail "unknown setting '$key' (known: $KEYS)" ;;
    esac
done < "$file"
exit $status
