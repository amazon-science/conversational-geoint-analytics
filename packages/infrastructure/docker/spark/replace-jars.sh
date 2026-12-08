#!/bin/sh
# Replace jars in the Spark distribution with newer releases of the same
# artifacts.
#
# Usage: replace-jars.sh <spark-jars-dir> <updates-dir>
#
# Each update is <artifact>-<version>[-<classifier>].jar, as maven-jars.sh names
# it, with no '-' in <version>. It replaces the one jar in <spark-jars-dir> that
# has the same artifact and classifier, whatever its version. The script fails
# if there is no such jar or more than one, so a typo or an artifact the
# distribution no longer ships can't add a stray jar to the classpath.
set -eu

jars=$1
updates=$2

for update in "$updates"/*.jar; do
    name=$(basename "$update" .jar)
    artifact=$(printf '%s\n' "$name" | sed 's/-[0-9].*//')
    tail=${name#"$artifact"-}
    classifier=
    case $tail in
        *-*) classifier=-${tail#*-} ;;
    esac
    matches=
    for jar in "$jars/$artifact"-[0-9]*"$classifier".jar; do
        [ -e "$jar" ] || continue
        rest=$(basename "$jar" .jar)
        rest=${rest#"$artifact"-}
        case $rest in
            *-*) [ "-${rest#*-}" = "$classifier" ] || continue ;;
            *) [ -z "$classifier" ] || continue ;;
        esac
        matches="$matches $jar"
    done
    # shellcheck disable=SC2086
    set -- $matches
    if [ "$#" -ne 1 ]; then
        echo "replace-jars.sh: $(basename "$update") matches $# jars in $jars" >&2
        exit 1
    fi
    rm "$1"
    cp "$update" "$jars/"
done
