#!/usr/bin/env bash
# Make freshly built Docker images available to the local k3s node.
#
# `make build` runs this after every image build. What "available" takes depends
# on the node's container runtime, read from the cluster
# (status.nodeInfo.containerRuntimeVersion):
#
#   docker://      k3s runs with --docker and uses Docker's own image store, so
#                  the build already made the image visible. There is no
#                  containerd socket to import into; skip, and say so.
#   containerd://  pipe `docker save` into `k3s ctr images import`. A failure of
#                  either side exits non-zero: the node would otherwise keep
#                  running the stale image while the build reports success.
#
# Anything else (no nodes, an unreachable cluster, an unknown or mixed runtime)
# cannot be decided, so it fails closed and names the override.
#
# IMPORT_TO_K3S gates the whole step: anything but "true" skips it without
# touching the cluster. The Makefile sets it from the kubectl context (loopback
# API server = local cluster).
#
# Usage: IMPORT_TO_K3S=true import-k3s-image.sh IMAGE [IMAGE...]

set -euo pipefail

if [[ $# -eq 0 ]]; then
    echo "Usage: IMPORT_TO_K3S=true $0 IMAGE [IMAGE...]" >&2
    exit 2
fi

if [[ "${IMPORT_TO_K3S:-}" != "true" ]]; then
    for image in "$@"; do
        echo "Skipping k3s import for $image (IMPORT_TO_K3S=${IMPORT_TO_K3S:-false})"
    done
    exit 0
fi

_cannot_decide() {
    {
        echo "ERROR: cannot import $* into k3s: $_reason."
        echo "  Point kubectl at the local k3s cluster and retry, or skip the import"
        echo "  with IMPORT_TO_K3S=false."
    } >&2
    exit 1
}

if ! runtimes_out="$(kubectl get nodes --request-timeout=15s \
    -o jsonpath='{range .items[*]}{.status.nodeInfo.containerRuntimeVersion}{"\n"}{end}' \
    2>/dev/null)"; then
    _reason="kubectl get nodes failed"
    _cannot_decide "$@"
fi

runtime_kinds=()
for runtime in $runtimes_out; do
    kind="${runtime%%://*}"
    case " ${runtime_kinds[*]-} " in
        *" $kind "*) ;;
        *) runtime_kinds+=("$kind") ;;
    esac
done

if [[ ${#runtime_kinds[@]} -eq 0 ]]; then
    _reason="the cluster lists no nodes with a container runtime"
    _cannot_decide "$@"
fi
if [[ ${#runtime_kinds[@]} -gt 1 ]]; then
    _reason="the nodes run mixed container runtimes (${runtime_kinds[*]})"
    _cannot_decide "$@"
fi

case "${runtime_kinds[0]}" in
    docker)
        for image in "$@"; do
            echo "Skipping k3s import for $image: the node uses the Docker runtime," \
                "which runs images straight from Docker's image store"
        done
        ;;
    containerd)
        if ! k3s_bin="$(command -v k3s)"; then
            _reason="the node runs containerd but k3s is not on PATH"
            _cannot_decide "$@"
        fi
        for image in "$@"; do
            echo "Importing $image to k3s..."
            if ! docker save "$image" | sudo "$k3s_bin" ctr images import -; then
                echo "ERROR: failed to import $image into k3s containerd;" \
                    "the node would keep running the previous image." >&2
                exit 1
            fi
            echo "✓ $image imported to k3s"
        done
        ;;
    *)
        _reason="unsupported container runtime '${runtime_kinds[0]}'"
        _cannot_decide "$@"
        ;;
esac
