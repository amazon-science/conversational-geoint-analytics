#!/usr/bin/env bash
# Refuse to continue unless the current kubectl cluster is a local k3s.
#
# Local-only make targets (`make dev`, `make clean-all`, ...) and every deploy
# script run with MODE=local mutate WHATEVER cluster the current kubeconfig
# points at. Pointed at an EKS cluster they would install k3s-only operators,
# delete PVCs and namespaces, or push secrets into it. This guard is the one
# gate in front of all of them.
#
# The decision is made from the cluster itself, never from the context name —
# context names are chosen per machine and prove nothing. All three must hold:
#
#   a. the API server is reachable and its serverVersion.gitVersion carries the
#      `+k3s` build tag (an EKS server reports `-eks-`);
#   b. the cluster has at least one node and EVERY node's spec.providerID
#      starts with `k3s://` (EKS nodes report `aws://`; an empty providerID is
#      unknown, so it is refused);
#   c. the API server URL is loopback (127.0.0.1, localhost or ::1). Opt in to
#      a k3s on another host with FANGORN_ALLOW_REMOTE_K3S=true; (a) and (b)
#      still apply.
#
# Written for bash 3.2 too (macOS): empty arrays expand as ${a[@]+"${a[@]}"}.
#
# Fails closed: any check that cannot be evaluated is a refusal. On refusal it
# prints what it detected and exits non-zero.
#
# Cost: two API round trips (kubectl version and kubectl get nodes); the context
# and server URL are read from the kubeconfig locally.
#
# Usage: require-local-k3s.sh   (no arguments; reads the current kubeconfig)

set -euo pipefail

_KUBECTL_TIMEOUT="--request-timeout=15s"

reasons=()
context=""
server=""
git_version=""
provider_ids=()

_refuse() {
    {
        echo "ERROR: refusing to run a local-only operation: the current cluster is not a local k3s."
        echo "  Detected:"
        echo "    context (information only): ${context:-<none>}"
        echo "    API server:                 ${server:-<none>}"
        echo "    serverVersion.gitVersion:   ${git_version:-<unreachable>}"
        if [[ ${#provider_ids[@]} -eq 0 ]]; then
            echo "    node providerIDs:           <none>"
        else
            local id
            for id in ${provider_ids[@]+"${provider_ids[@]}"}; do
                echo "    node providerID:            ${id:-<empty>}"
            done
        fi
        echo "  Refused because:"
        local reason
        for reason in "${reasons[@]}"; do
            echo "    - $reason"
        done
        echo "  Point KUBECONFIG at your local k3s cluster and retry. For a k3s on"
        echo "  another host, set FANGORN_ALLOW_REMOTE_K3S=true (checks a and b still apply)."
    } >&2
    exit 1
}

if ! command -v kubectl >/dev/null 2>&1; then
    reasons+=("kubectl is not on PATH")
    _refuse
fi

context="$(kubectl config current-context 2>/dev/null || true)"
server="$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}' 2>/dev/null || true)"

# (a) Server version. `kubectl version` exits non-zero when the server is
# unreachable (it still prints the client half), so only the serverVersion
# object is trusted. That object is flat, so `[^}]*` stays inside it.
version_json=""
if version_json="$(kubectl version -o json "$_KUBECTL_TIMEOUT" 2>/dev/null)"; then
    git_version="$(printf '%s' "$version_json" | tr -d '\n' |
        sed -n 's/.*"serverVersion"[^}]*"gitVersion"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p')"
fi
if [[ -z "$git_version" ]]; then
    reasons+=("the API server is unreachable (kubectl version reported no serverVersion)")
    _refuse
fi
if [[ "$git_version" == *-eks-* ]]; then
    reasons+=("serverVersion.gitVersion '$git_version' is an EKS build")
elif [[ "$git_version" != *+k3s* ]]; then
    reasons+=("serverVersion.gitVersion '$git_version' carries no +k3s build tag")
fi

# (b) Node providerIDs. The jsonpath prints exactly one line per node, so the
# trailing sentinel keeps a final empty providerID from being swallowed by
# command substitution's newline stripping.
if nodes_out="$(kubectl get nodes "$_KUBECTL_TIMEOUT" \
    -o jsonpath='{range .items[*]}{.spec.providerID}{"\n"}{end}' 2>/dev/null && printf x)"; then
    nodes_out="${nodes_out%x}"
    while IFS= read -r line; do
        provider_ids+=("$line")
    done <<<"${nodes_out%$'\n'}"
    [[ -z "$nodes_out" ]] && provider_ids=()
    if [[ ${#provider_ids[@]} -eq 0 ]]; then
        reasons+=("the cluster lists no nodes")
    fi
    for id in ${provider_ids[@]+"${provider_ids[@]}"}; do
        if [[ -z "$id" ]]; then
            reasons+=("a node has an empty providerID")
        elif [[ "$id" != k3s://* ]]; then
            reasons+=("node providerID '$id' is not k3s://")
        fi
    done
else
    reasons+=("kubectl get nodes failed")
fi

# (c) Loopback API server, unless a remote k3s is explicitly opted in.
if [[ "${FANGORN_ALLOW_REMOTE_K3S:-false}" != "true" ]]; then
    host="${server#*://}"
    host="${host%%/*}"
    if [[ "$host" == \[*\]* ]]; then
        host="${host#\[}"
        host="${host%%\]*}"
    else
        host="${host%%:*}"
    fi
    case "$host" in
        127.0.0.1 | localhost | ::1) ;;
        *)
            reasons+=("API server '${server:-<none>}' is not loopback (set FANGORN_ALLOW_REMOTE_K3S=true for a remote k3s)")
            ;;
    esac
fi

if [[ ${#reasons[@]} -gt 0 ]]; then
    _refuse
fi

echo "✓ Local k3s confirmed (${git_version}, ${#provider_ids[@]} k3s node(s), server ${server})"
