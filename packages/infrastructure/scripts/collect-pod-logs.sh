#!/usr/bin/env bash
# Save the logs of a component's pods to files, so a failed CI job leaves them
# behind as an artifact.
#
# Usage: collect-pod-logs.sh <namespace> <out_dir> <component>...
#
# Each <component> is an `app.kubernetes.io/component` label value, or a shell
# glob over them (`roots-geospatial-ogc-*`; quote it). Every pod whose label matches gets
# `<out_dir>/<label>/<pod>.log` (all containers, timestamped) and, when a
# container has restarted, `<pod>.previous.log` — the crashed run is usually
# the one that matters.
#
# Env:
#   LOG_SINCE  RFC 3339 time to start from (CI passes CI_JOB_STARTED_AT). The
#              review env is shared by every verify leg, so without it a log
#              holds the whole deploy's history. Unset → everything kubectl has.
#   LOG_TAIL   Keep at most this many lines per container (the newest), within
#              LOG_SINCE. Bounds the artifact when a chatty pod logs a lot.
#              Unset → no limit.
#
# Run by the `.review-verify` after_script when a verify leg fails. Logs show
# what the services were doing — a turn that never ended, a worker that died,
# a connector call that stalled — which the test output alone cannot. Never
# exits non-zero: it runs on the failure path, where it must not replace the
# test failure with its own.
set -uo pipefail

if [[ $# -lt 3 ]]; then
    echo "usage: collect-pod-logs.sh <namespace> <out_dir> <component>..." >&2
    exit 0
fi

namespace="$1"
out_dir="$2"
shift 2

log_args=(--all-containers --timestamps)
[[ -n "${LOG_TAIL:-}" ]] && log_args+=(--tail="$LOG_TAIL")
# The crashed run predates the job, so only the current run is time-bounded.
previous_args=("${log_args[@]}" --previous)
[[ -n "${LOG_SINCE:-}" ]] && log_args+=(--since-time="$LOG_SINCE")

# One "<component> <pod>" line per pod in the namespace.
pods=$(kubectl get pods -n "$namespace" \
    -o jsonpath='{range .items[*]}{.metadata.labels.app\.kubernetes\.io/component}{" "}{.metadata.name}{"\n"}{end}' \
    2>/dev/null) || {
    echo "collect-pod-logs: could not list pods in $namespace" >&2
    exit 0
}

for pattern in "$@"; do
    found=false
    while read -r component pod; do
        # A pod without the label leaves only its name on the line.
        [[ -z "$pod" ]] && continue
        # shellcheck disable=SC2053  # unquoted on purpose: $pattern is a glob
        [[ "$component" == $pattern ]] || continue
        found=true
        dir="$out_dir/$component"
        mkdir -p "$dir"
        kubectl logs "$pod" -n "$namespace" "${log_args[@]}" \
            > "$dir/$pod.log" 2>&1 || true
        # --previous errors when no container has restarted; keep the file
        # only when it holds a previous run.
        previous="$dir/$pod.previous.log"
        if ! kubectl logs "$pod" -n "$namespace" "${previous_args[@]}" \
            > "$previous" 2>/dev/null || [[ ! -s "$previous" ]]; then
            rm -f "$previous"
        fi
        echo "collect-pod-logs: saved $namespace/$pod"
    done <<< "$pods"
    [[ "$found" == true ]] || echo "collect-pod-logs: no $pattern pods in $namespace" >&2
done
exit 0
