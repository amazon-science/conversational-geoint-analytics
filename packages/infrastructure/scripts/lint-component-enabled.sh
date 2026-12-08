#!/usr/bin/env bash
# Verify the enablement helpers duplicated across the fangorn + gateway charts
# have identical bodies. Helm has no cross-chart helper sharing, so each helper
# is copied into both charts; this check prevents the copies from drifting.
#
# Checked pairs (fangorn.<name> vs gateway.<name>):
#   componentEnabled  — per-server components.yaml gate
#   componentExternal — the components.yaml `external` tag componentEnabled reads
#   featureEnabled    — top-level deployment-profile gate (features map)
#
# (mlopsEnabled is intentionally NOT checked: it AND-composes featureEnabled
# with each chart's own mlops.enabled value, so the two bodies legitimately
# reference chart-local state — only its inputs, checked above, must match.)

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
FANGORN_TPL="$REPO_ROOT/packages/infrastructure/helm/fangorn/templates/_helpers.tpl"
GATEWAY_TPL="$REPO_ROOT/packages/infrastructure/helm/gateway/templates/_helpers.tpl"

extract_body() {
    local file="$1"
    local define_name="$2"
    # Extract everything between {{- define "X" ... -}} and the matching closing
    # {{- end }}. Helm helpers contain nested if/range/with blocks, so we track
    # template-block nesting depth: any line opening if/range/with/define
    # increments depth, any standalone end decrements it. The body ends when
    # depth returns to zero.
    #
    # Normalizes the chart prefix of every helper name so the two bodies compare
    # equal despite their self-referential error strings and the chart's own
    # helpers they include.
    awk -v name="$define_name" '
        function count_opens(line,    n) {
            n = 0
            n += gsub(/\{\{-? *if[^}]*\}\}/, "&", line)
            n += gsub(/\{\{-? *range[^}]*\}\}/, "&", line)
            n += gsub(/\{\{-? *with[^}]*\}\}/, "&", line)
            return n
        }
        function count_ends(line) {
            return gsub(/\{\{-? *end *-?\}\}/, "&", line)
        }
        $0 ~ "define \"" name "\"" { capture=1; depth=1; next }
        capture {
            depth += count_opens($0)
            depth -= count_ends($0)
            if (depth <= 0) { exit }
            print
        }
    # Normalize chart-qualified helper names (in self-referential fail strings
    # and includes) to a common prefix so the two bodies compare equal.
    ' "$file" | sed -E "s/(fangorn|gateway)\./CHART./g"
}

check_pair() {
    local bare="$1"
    local fangorn_body gateway_body
    fangorn_body=$(extract_body "$FANGORN_TPL" "fangorn.${bare}")
    gateway_body=$(extract_body "$GATEWAY_TPL" "gateway.${bare}")

    if [[ -z "$fangorn_body" ]]; then
        echo "ERROR: could not extract fangorn.${bare} body from $FANGORN_TPL"
        exit 1
    fi
    if [[ -z "$gateway_body" ]]; then
        echo "ERROR: could not extract gateway.${bare} body from $GATEWAY_TPL"
        exit 1
    fi

    if [[ "$fangorn_body" != "$gateway_body" ]]; then
        echo "ERROR: fangorn.${bare} and gateway.${bare} have drifted."
        echo "These two helpers MUST have identical bodies. Update both."
        echo
        echo "--- diff (fangorn vs gateway) ---"
        diff <(echo "$fangorn_body") <(echo "$gateway_body") || true
        exit 1
    fi

    echo "OK: fangorn.${bare} == gateway.${bare}"
}

check_pair componentEnabled
check_pair componentExternal
check_pair featureEnabled
