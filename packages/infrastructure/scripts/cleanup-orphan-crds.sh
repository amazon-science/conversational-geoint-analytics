#!/usr/bin/env bash
# Sweeps orphan operator CRDs AND orphaned aggregated APIServices from a review
# environment, then force-finalizes any namespace a wedged teardown left stuck.
#
# Why this exists: helm-destroy.sh deletes CRDs by API group at the end of a
# normal teardown, but if the job times out before that step (or if a previous
# manual cleanup left CRDs behind), they accumulate across deploys. Eventually
# the operator helm install just reconciles "CRD already exists" and the cluster
# carries that schema forever — including any leftover CR instances with
# finalizers nobody is processing.
#
# It ALSO sweeps orphaned aggregated APIServices (e.g. v1beta1.metrics.k8s.io
# from metrics-server). A dangling aggregated APIService makes the
# namespace controller's discovery fail, wedging every terminating namespace in
# NamespaceDeletionDiscoveryFailure — which is exactly how a teardown times out
# in the first place. Sweeping it here (then force-finalizing the stragglers)
# guarantees the on_failure path leaves the env deletable for the next deploy.
#
# Wired as the on_failure job after destroy:helm. Always safe to run: only
# touches CRDs in the operator API groups Fangorn installs, only APIServices
# backed by a fangorn namespace, and only deletes CRDs if no controller is
# currently using them (helm releases gone).
#
# Usage:
#   TARGET=review2 ./cleanup-orphan-crds.sh

set -euo pipefail

: "${TARGET:?TARGET required (e.g. review2)}"

# Namespaces this platform owns — the scope guard for the APIService sweep and
# the force-finalize backstop. Keep in sync with helm-destroy.sh.
NAMESPACES=(fangorn-platform fangorn-mlops fangorn-observability fangorn-infrastructure fangorn-gateway fangorn-auth)

# CRD API groups owned by operators we install. Keep in sync with the CRD_GROUPS
# list in helm-destroy.sh — a discrepancy here means a CRD will accumulate.
CRD_GROUPS=(
    external-secrets.io
    generators.external-secrets.io
    cert-manager.io
    acme.cert-manager.io
    serving.kserve.io
    flink.apache.org
    sparkoperator.k8s.io
    gateway.envoyproxy.io
    gateway.networking.k8s.io
    gateway.networking.x-k8s.io
    opentelemetry.io
    grafana.integreatly.org
    fluentbit.fluent.io
    fluentd.fluent.io
    postgresql.cnpg.io
    k8s.keycloak.org
)

# Pre-mint ONE EKS token into a static-token kubeconfig so every kubectl/helm
# call skips the per-process `aws eks get-token` exec plugin (~2.5s cold start
# each). See helm-destroy.sh cache_eks_token for the full rationale. Best-effort.
TEARDOWN_TMP_KUBECONFIG=""
cleanup_tmp_kubeconfig() { [[ -n "$TEARDOWN_TMP_KUBECONFIG" ]] && rm -f "$TEARDOWN_TMP_KUBECONFIG"; }
trap cleanup_tmp_kubeconfig EXIT

cache_eks_token() {
    command -v jq >/dev/null 2>&1 || return 0
    local raw cmd token cred
    raw="$(kubectl config view --minify --raw -o json 2>/dev/null)" || return 0
    jq -e '.users[0].user.exec' >/dev/null 2>&1 <<<"$raw" || return 0
    cmd="$(jq -r '.users[0].user.exec.command' <<<"$raw")"
    local args=() envs=()
    while IFS= read -r a; do args+=("$a"); done \
        < <(jq -r '.users[0].user.exec.args[]?' <<<"$raw")
    while IFS= read -r e; do envs+=("$e"); done \
        < <(jq -r '.users[0].user.exec.env[]? | "\(.name)=\(.value)"' <<<"$raw")
    if ((${#envs[@]})); then
        cred="$(env "${envs[@]}" "$cmd" "${args[@]}" 2>/dev/null)" || return 0
    else
        cred="$("$cmd" "${args[@]}" 2>/dev/null)" || return 0
    fi
    token="$(jq -r '.status.token // empty' <<<"$cred")"
    [[ -z "$token" ]] && return 0
    TEARDOWN_TMP_KUBECONFIG="$(mktemp)"
    jq --arg tok "$token" '.users[0].user = {"token": $tok}' <<<"$raw" > "$TEARDOWN_TMP_KUBECONFIG"
    export KUBECONFIG="$TEARDOWN_TMP_KUBECONFIG"
    echo "  pre-minted one EKS token; kubectl/helm now skip the per-call exec plugin."
}

echo "=== Cleanup orphan CRDs on fangorn-${TARGET} ==="
cache_eks_token
kubectl config current-context

# Refuse to run if any platform Helm release is still installed — those releases
# legitimately own these CRDs. The cleanup is meant to follow a teardown.
LIVE="$(helm ls -A -q 2>/dev/null | grep -E '^(fangorn|external-secrets|cert-manager|kserve|envoy-gateway|flink-kubernetes-operator|spark-operator|external-dns|opentelemetry-operator|grafana-operator|fluent-operator|cloudnative-pg)' || true)"
if [[ -n "$LIVE" ]]; then
    echo "ERROR: platform Helm releases still installed — refusing to delete CRDs:"
    echo "$LIVE"
    exit 1
fi
# The Keycloak Operator is no Helm release (keycloak-operator.sh applies its
# manifests), so the release check above cannot see it.
if kubectl get deployment -A -l app.kubernetes.io/name=keycloak-operator -o name 2>/dev/null | grep -q .; then
    echo "ERROR: the Keycloak Operator is still installed — refusing to delete CRDs."
    exit 1
fi

DELETED=0
for grp in "${CRD_GROUPS[@]}"; do
    crds="$(kubectl get crd -o name 2>/dev/null | grep "\.${grp}$" || true)"
    [[ -z "$crds" ]] && continue
    echo "--- $grp ---"
    echo "$crds"
    # Strip CR finalizers across all namespaces before deleting the CRD itself,
    # so cascade GC of CR instances can't wedge the CRD delete. Enumerate
    # namespace+name together via JSON — `kubectl get <kind> -A -o name`
    # yields just `<kind>/<name>` (no namespace), and a follow-up `kubectl get`
    # on that bare name re-lists all instances rather than fetching the one,
    # so the finalizer strip silently no-ops. This is precisely the failure
    # mode this script exists to prevent.
    while IFS= read -r crd; do
        kind="${crd##*/}"
        kubectl get "$kind" -A -o json 2>/dev/null | jq -r '
            .items[]
            | select(.metadata.finalizers != null and (.metadata.finalizers | length > 0))
            | "\(.metadata.namespace)/\(.metadata.name)"
        ' | while IFS='/' read -r ns name; do
            [[ -z "$ns" || -z "$name" ]] && continue
            kubectl patch "$kind/$name" -n "$ns" --type=merge \
                -p '{"metadata":{"finalizers":null}}' 2>/dev/null || true
        done
    done <<<"$crds"
    # shellcheck disable=SC2086
    kubectl delete --timeout=60s $crds 2>/dev/null || true
    DELETED=$((DELETED + $(echo "$crds" | wc -l)))
done

echo
echo "=== Done — swept ${DELETED} CRDs ==="
echo "Remaining operator CRDs (should be empty):"
kubectl get crd 2>/dev/null | grep -iE "external-secret|kserve|cert-manager|envoy|flink|spark|gateway|opentelemetry|grafana\.integreatly|fluent\.io|cnpg\.io|keycloak\.org" || echo "(none)"

# Orphaned aggregated APIServices. Delete any APIService whose backing Service
# lives in a fangorn namespace — that backend is gone once the helm releases
# are (checked above), so the APIService is dangling and breaks namespace
# discovery. Scoped by backing-service namespace so core/EKS APIServices
# (e.g. v1.metrics.eks.amazonaws.com in kube-system) are never touched.
echo
echo "=== Sweeping orphaned aggregated APIServices ==="
if command -v jq >/dev/null 2>&1; then
    ns_json="$(printf '%s\n' "${NAMESPACES[@]}" | jq -R . | jq -s .)"
    kubectl get apiservices -o json 2>/dev/null | jq -r --argjson ns "$ns_json" '
        .items[]
        | select(.spec.service != null)
        | select(.spec.service.namespace as $n | $ns | index($n))
        | .metadata.name
    ' | while IFS= read -r name; do
        [[ -z "$name" ]] && continue
        echo "  deleting APIService/$name"
        kubectl delete apiservice "$name" --ignore-not-found --timeout=30s 2>/dev/null || true
    done
else
    kubectl delete apiservice v1beta1.metrics.k8s.io --ignore-not-found --timeout=30s 2>/dev/null || true
fi

# Force-finalize any namespace still Terminating. With the dangling APIService
# gone, discovery succeeds and most will clear on the controller's next resync;
# force the rest out via the /finalize subresource so the env is fully clean.
echo
echo "=== Force-finalizing stuck namespaces ==="
for ns in "${NAMESPACES[@]}"; do
    phase="$(kubectl get ns "$ns" -o jsonpath='{.status.phase}' 2>/dev/null || true)"
    [[ "$phase" != "Terminating" ]] && continue
    echo "  $ns still Terminating — stripping finalizers + force-finalizing"
    while IFS= read -r line; do
        [[ -z "$line" ]] && continue
        kind="${line%%/*}"; name="${line##*/}"
        kubectl patch "$kind" "$name" -n "$ns" --type=merge \
            -p '{"metadata":{"finalizers":null}}' 2>/dev/null || true
    done < <(kubectl api-resources --verbs=list --namespaced -o name 2>/dev/null \
        | xargs -I {} kubectl get {} -n "$ns" --ignore-not-found -o name 2>/dev/null)
    kubectl get ns "$ns" -o json 2>/dev/null | jq '.spec.finalizers = []' 2>/dev/null \
        | kubectl replace --raw "/api/v1/namespaces/${ns}/finalize" -f - 2>/dev/null || true
done
echo
echo "Namespaces remaining:"
kubectl get ns 2>/dev/null | grep -E "fangorn-(platform|mlops|observability|infrastructure|gateway|auth)" || echo "(none — clean)"
