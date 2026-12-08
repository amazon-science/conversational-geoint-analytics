#!/usr/bin/env bash
# Prove that the cluster enforces the platform's NetworkPolicies. The VPC CNI's
# controller writes a PolicyEndpoint for each NetworkPolicy it enforces, so a
# policy without one is a boundary nothing holds. Exits non-zero naming every
# such policy.
#
# Usage: verify-network-policy-enforcement.sh
#
# A cluster whose kube-system/amazon-vpc-cni does not switch the controller on
# is named in a warning and passes: render_invariants.py is what refuses an
# overlay that renders policies without declaring enforcement.
#
# Wait: FANGORN_POLICY_ENDPOINT_WAIT_SECONDS (default 120) for the controller to
# write the PolicyEndpoints before failing.
#
# Needs: kubectl. Run by helm-deploy-fangorn.sh after an AWS deploy.
set -euo pipefail

NAMESPACES=(fangorn-platform fangorn-mlops)
WAIT_SECONDS="${FANGORN_POLICY_ENDPOINT_WAIT_SECONDS:-120}"

list_in_namespaces() {
    local resource="$1" path="$2" ns
    for ns in "${NAMESPACES[@]}"; do
        kubectl get "$resource" -n "$ns" \
            -o jsonpath="{range .items[*]}{.metadata.namespace}/${path}{\"\\n\"}{end}"
    done | sort -u
}

policies="$(list_in_namespaces networkpolicies '{.metadata.name}')"
if [[ -z "$policies" ]]; then
    echo "No NetworkPolicies in ${NAMESPACES[*]}"
    exit 0
fi
count="$(wc -l <<<"$policies" | tr -d ' ')"

enabled="$(kubectl get configmap amazon-vpc-cni -n kube-system \
    -o jsonpath='{.data.enable-network-policy-controller}' 2>/dev/null || true)"
if [[ "$enabled" != "true" ]]; then
    echo "WARNING: the cluster enforces none of its ${count} NetworkPolicies;" >&2
    echo "  kube-system/amazon-vpc-cni does not set enable-network-policy-controller." >&2
    exit 0
fi

deadline=$((SECONDS + WAIT_SECONDS))
while :; do
    enforced="$(list_in_namespaces policyendpoints '{.spec.policyRef.name}' 2>/dev/null || true)"
    missing="$(comm -23 <(echo "$policies") <(echo "$enforced"))"
    [[ -z "$missing" || $SECONDS -ge $deadline ]] && break
    sleep 5
done

if [[ -n "$missing" ]]; then
    echo "ERROR: no PolicyEndpoint after ${WAIT_SECONDS}s, so the VPC CNI enforces none of:" >&2
    sed 's/^/  /' <<<"$missing" >&2
    exit 1
fi
echo "NetworkPolicy enforcement: each of ${count} policies has its PolicyEndpoint"
