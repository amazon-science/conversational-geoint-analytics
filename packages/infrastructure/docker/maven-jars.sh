#!/bin/sh
# Download Maven jars into a directory, each checked against its published SHA-1.
#
# Usage: maven-jars.sh <target-dir> <group:artifact:version[:classifier]>...
#
# Runs in the `jars` stage of the Spark and Flink images. That stage takes
# nothing but the jar versions, so the image build's layer cache serves it until
# a version changes, and Maven Central is asked for a jar once per version
# rather than on every build.
#
# Environment:
#   MAVEN_REPOSITORY  the Maven repository to read from
#   MAVEN_RETRIES     curl retries per file; curl backs off and honours a 429's
#                     Retry-After
set -eu

target=$1
shift
mkdir -p "$target"

fetch() {
    curl -fsSL --retry "$MAVEN_RETRIES" -o "$2" "$1"
}

for coordinate in "$@"; do
    group=${coordinate%%:*}
    rest=${coordinate#*:}
    artifact=${rest%%:*}
    version=${rest#*:}
    classifier=
    case $version in
        *:*) classifier=-${version#*:}; version=${version%%:*} ;;
    esac
    file="${artifact}-${version}${classifier}.jar"
    url="${MAVEN_REPOSITORY}/$(echo "$group" | tr . /)/${artifact}/${version}/${file}"
    fetch "$url" "${target}/${file}"
    fetch "${url}.sha1" "${target}/${file}.sha1"
    echo "$(cut -c1-40 "${target}/${file}.sha1")  ${target}/${file}" | sha1sum -c -
    rm "${target}/${file}.sha1"
done
