#!/usr/bin/env bash
# Run the CDK CLI with CDK_EXTRA_ARGS, then FANGORN_CDK_CONTEXT, appended as
# real, separate arguments.
#
# Usage (from the CDK app directory):
#   CDK_EXTRA_ARGS="-c 'key=value' ..." cdk-run.sh deploy --all -c environment=...
#
# FANGORN_CDK_CONTEXT carries context that identifies a real deployment and so
# is not in cdk.json, e.g. an environment's SAML federation (samlMetadataUrl /
# samlProviderName). A desktop deploy exports it; CI sets it as a variable.
#
# CDK_EXTRA_ARGS is one string of shell-quoted words. `values-generator.ts
# --cdk-context` single-quotes every `-c 'key=value'` so a value holding a space
# or a quote stays one word; plain `-c key=value` words work too. Expanding the string unquoted would split a spaced value and pass every
# quote through literally (CDK then reads the key as `'key`), so it is split
# here with xargs, which honours shell quoting and backslashes but evaluates
# nothing: no `$(...)`, no variables, no globs. A string xargs cannot parse
# (an unmatched quote, a newline inside quotes) aborts the run.

set -euo pipefail

extra=()
# append_words <name> — split the named variable's shell-quoted words onto extra.
append_words() {
    local name="$1" value words word
    value="${!name:-}"
    [[ -n "$value" ]] || return 0
    if ! words="$(printf '%s' "$value" | xargs -r printf '%s\n')"; then
        echo "ERROR: $name is not a well-quoted argument list" >&2
        exit 1
    fi
    if [[ -n "$words" ]]; then
        while IFS= read -r word; do
            extra+=("$word")
        done <<< "$words"
    fi
}
append_words CDK_EXTRA_ARGS
append_words FANGORN_CDK_CONTEXT

exec npx cdk "$@" ${extra[@]+"${extra[@]}"}
