#!/usr/bin/env bash
# Failed-deploy diagnostics shared by the helm-deploy-*.sh scripts and
# install-operators.sh.
#
# Provides:
#   not_ready_pods <namespace>                  — names of pods whose READY count
#                                                 is short (Completed pods excluded)
#   describe_not_ready_pods <namespace> [lines] — `kubectl describe` tail of each
#
# Selecting by READY is the point. A STATUS-column filter (`$3 != "Running"`)
# misses Running-but-not-Ready pods, and a phase filter
# (`status.phase!=Running`) also misses CrashLoopBackOff, whose phase is
# Running — exactly the pods that broke the deploy.

# At most this many pods are described, so a namespace-wide failure stays
# readable in a CI log.
_DIAGNOSE_MAX_PODS=12

# Never fails: these run on the error path of `set -euo pipefail` scripts, where
# a kubectl error must not abort the script before it reports the deploy
# failure. The cap lives in awk rather than `head` so no SIGPIPE trips pipefail.
not_ready_pods() {
    { kubectl get pods -n "$1" --no-headers 2>/dev/null || true; } \
        | awk -v max="$_DIAGNOSE_MAX_PODS" \
            '{split($2, r, "/")} $3 != "Completed" && r[1] != r[2] && n++ < max {print $1}'
}

describe_not_ready_pods() {
    local namespace="$1" lines="${2:-30}" pod
    not_ready_pods "$namespace" | while read -r pod; do
        [[ -z "$pod" ]] && continue
        echo "--- describe ${namespace}/${pod} ---" >&2
        kubectl describe pod "$pod" -n "$namespace" 2>/dev/null | tail -"$lines" || true
    done
}
