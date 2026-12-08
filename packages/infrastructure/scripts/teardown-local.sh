#!/usr/bin/env bash
# Tear a local k3s down to bare cluster: the data `make clean` keeps, every
# operator `make dev` installed and its CRDs, the PVCs and the namespaces.
# `make clean-all` runs it after `make clean` (the Helm releases).
#
# Order, per operator: its custom resources while it still runs (so their
# finalizers clear and what it made goes with them), then the operator, then
# its CRDs (most charts keep them). `make clean` has already uninstalled the
# releases whose CRs die with them (fangorn-observability, fangorn-auth); the
# CNPG Clusters and the ValkeyCluster are helm.sh/resource-policy: keep, so they
# are deleted here.
#
# Best-effort like the recipe it replaced: a step that fails is reported and the
# teardown goes on, so one stuck operator never leaves the rest installed.
#
# Usage: ./teardown-local.sh   (no arguments; the current kubeconfig must be a
# local k3s — require-local-k3s.sh refuses anything else)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Deletes PVCs and namespaces on whatever the kubeconfig points at.
bash "$SCRIPT_DIR/require-local-k3s.sh" || exit 1

# shellcheck source=_keycloak-operator-lib.sh
source "$SCRIPT_DIR/_keycloak-operator-lib.sh"

NS_PLATFORM="fangorn-platform"
NS_MLOPS="fangorn-mlops"
NS_AUTH="fangorn-auth"
NS_INFRASTRUCTURE="fangorn-infrastructure"
NS_OBSERVABILITY="fangorn-observability"
NS_GATEWAY="fangorn-gateway"

# Quiet, best-effort helm uninstall.
hu() { helm uninstall "$@" 2>/dev/null || true; }

# has_crd <name> — whether the CRD is installed (so its CRs can be listed).
has_crd() { kubectl get crd "$1" >/dev/null 2>&1; }

# delete_crds <extended-regex> — every CRD whose name matches.
delete_crds() {
    kubectl get crd -o name 2>/dev/null | grep -E "$1" \
        | xargs -r kubectl delete --wait 2>/dev/null || true
}

# The CNPG Clusters `make clean` keeps — the platform's fangorn-pg and
# Keycloak's fangorn-auth-pg — in every namespace, while the operator runs, so
# the instance PVCs go with them. The operator and its CRDs go further down,
# after the Keycloak Operator (whose Keycloak uses fangorn-auth-pg).
echo "Removing CloudNativePG Clusters..."
if has_crd clusters.postgresql.cnpg.io; then
    kubectl delete clusters.postgresql.cnpg.io --all -A --wait --timeout=180s || true
fi

# The ValkeyCluster, kept the same way: it while the operator runs, then its
# PVCs (the operator's StatefulSets retain them), the operator, the CRDs.
echo "Removing ValkeyClusters..."
if has_crd valkeyclusters.valkey.io; then
    kubectl delete valkeyclusters.valkey.io --all -A --wait --timeout=180s || true
fi
kubectl delete pvc -A -l valkey.io/cluster --wait=false 2>/dev/null || true
echo "Removing Valkey Operator..."
hu valkey-operator -n "$NS_INFRASTRUCTURE"
delete_crds '\.valkey\.io$'

# `make clean` uninstalled fangorn-auth, and with it the Keycloak and
# KeycloakRealmImport CRs, while the operator ran; this deletes any left over,
# the operator by label and its CRDs — the same path helm-destroy.sh takes.
echo "Removing Keycloak Operator..."
keycloak_operator_teardown || echo "WARNING: Keycloak Operator teardown incomplete —" \
    "check 'kubectl get crd | grep keycloak.org' and 'kubectl get clusterrole | grep keycloak'"

echo "Removing CloudNativePG operator..."
hu cloudnative-pg -n "$NS_INFRASTRUCTURE"
delete_crds '\.cnpg\.io$'

# `make clean` uninstalled fangorn-observability, and with it the `otel`
# OpenTelemetryCollector, while the operator still ran. Now the operator, then
# its CRDs — the chart keeps them (helm.sh/resource-policy: keep).
echo "Removing OpenTelemetry Operator..."
hu opentelemetry-operator -n "$NS_INFRASTRUCTURE"
delete_crds '\.opentelemetry\.io$'

# Same for the Grafana Operator: `make clean` removed the Grafana and
# GrafanaDatasource CRs while it ran (it clears their finalizers). Then the
# operator, then the grafana.integreatly.org CRDs its chart keeps.
echo "Removing Grafana Operator..."
hu grafana-operator -n "$NS_INFRASTRUCTURE"
delete_crds '\.grafana\.integreatly\.org$'

# `make clean` uninstalled fangorn-observability, and with it the FluentBit and
# Cluster* CRs, while the Fluent Operator ran. Delete any left over while it
# still runs (the FluentBit finalizer removes its ServiceAccount and RBAC), then
# the operator, then the fluentbit.fluent.io and fluentd.fluent.io CRDs: its
# chart installs them from crds/, which no uninstall removes.
echo "Removing Fluent Operator..."
if has_crd fluentbits.fluentbit.fluent.io; then
    kubectl delete fluentbits.fluentbit.fluent.io --all -A --wait --timeout=120s || true
    kubectl delete clusterfluentbitconfigs.fluentbit.fluent.io,clusterinputs.fluentbit.fluent.io,clusterfilters.fluentbit.fluent.io,clusterparsers.fluentbit.fluent.io,clusteroutputs.fluentbit.fluent.io \
        --all --wait --timeout=120s || true
fi
hu fluent-operator -n "$NS_INFRASTRUCTURE"
delete_crds '\.fluent(bit|d)\.fluent\.io$'
# The operator creates the Fluent Bit DaemonSet's ClusterRole and binding
# (fluent-operator-fluent-bit[-<CR>]) and its finalizer never deletes them.
kubectl get clusterrolebinding,clusterrole -o name 2>/dev/null \
    | grep '/fluent-operator-fluent-bit' | xargs -r kubectl delete 2>/dev/null || true

echo "Removing Flink Operator..."
hu flink-kubernetes-operator -n "$NS_INFRASTRUCTURE"
echo "Removing Spark Operator..."
hu spark-operator -n "$NS_INFRASTRUCTURE"
echo "Removing KServe..."
hu kserve-runtime-configs -n "$NS_INFRASTRUCTURE"
hu kserve -n "$NS_INFRASTRUCTURE"
hu kserve-crd -n "$NS_INFRASTRUCTURE"
echo "Removing cert-manager..."
hu cert-manager -n "$NS_INFRASTRUCTURE"
echo "Removing Envoy Gateway..."
hu envoy-gateway -n "$NS_GATEWAY"

echo "Removing PVCs..."
for ns in "$NS_PLATFORM" "$NS_AUTH" "$NS_OBSERVABILITY"; do
    kubectl delete pvc -n "$ns" --all 2>/dev/null || true
done

echo "Removing namespaces..."
kubectl delete namespace "$NS_PLATFORM" "$NS_MLOPS" "$NS_AUTH" \
    "$NS_INFRASTRUCTURE" "$NS_OBSERVABILITY" "$NS_GATEWAY" 2>/dev/null || true
