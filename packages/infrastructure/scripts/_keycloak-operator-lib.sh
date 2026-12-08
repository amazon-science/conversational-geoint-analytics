#!/usr/bin/env bash
# The Keycloak Operator's identity and its one teardown path. Source it; it
# defines constants and a function and runs nothing.
#
# keycloak-operator.sh installs the operator from upstream's plain manifests
# (no Helm release). Every object kubernetes.yml carries is labelled
# app.kubernetes.io/name=keycloak-operator: the Deployment, Service and
# ServiceAccount in fangorn-auth, the RoleBindings there, and the cluster-scoped
# ClusterRoles and ClusterRoleBinding. So teardown deletes by that label and by
# CRD name — no download, no render, no OPERATOR_FILES_DIR — and both
# teardown-local.sh (`make clean-all`) and helm-destroy.sh call
# keycloak_operator_teardown rather than each keeping its own.

# shellcheck disable=SC2034  # read by the scripts that source this file.
KEYCLOAK_OPERATOR_NAMESPACE="fangorn-auth"
KEYCLOAK_OPERATOR_LABEL="app.kubernetes.io/name=keycloak-operator"
# The kinds kubernetes.yml holds. The namespaced ones would go with fangorn-auth
# anyway; the ClusterRoles and binding would not.
KEYCLOAK_OPERATOR_KINDS="deployment,service,serviceaccount,rolebinding,clusterrolebinding,clusterrole"
KEYCLOAK_CRDS=(
    keycloaks.k8s.keycloak.org
    keycloakrealmimports.k8s.keycloak.org
    keycloakoidcclients.k8s.keycloak.org
    keycloaksamlclients.k8s.keycloak.org
)

# keycloak_operator_teardown — the Keycloak and KeycloakRealmImport CRs while
# the operator still runs (it removes what it made: the Keycloak StatefulSet,
# Services, the realm-import Job), then the operator's objects by label, then
# its CRDs. Never the namespace: fangorn-auth also holds Keycloak's database.
# Every call is bounded. Best-effort: it runs every step and returns non-zero
# if any failed, so the caller decides whether that is fatal.
keycloak_operator_teardown() {
    local rc=0 crd
    if kubectl get crd keycloaks.k8s.keycloak.org >/dev/null 2>&1; then
        echo "Removing Keycloak and KeycloakRealmImport resources..."
        kubectl delete keycloakrealmimports.k8s.keycloak.org --all -A \
            --wait --timeout=120s || rc=1
        kubectl delete keycloaks.k8s.keycloak.org --all -A \
            --wait --timeout=180s || rc=1
    fi
    echo "Removing Keycloak Operator objects (-l ${KEYCLOAK_OPERATOR_LABEL})..."
    kubectl delete "$KEYCLOAK_OPERATOR_KINDS" -l "$KEYCLOAK_OPERATOR_LABEL" -A \
        --ignore-not-found --wait --timeout=60s || rc=1
    for crd in "${KEYCLOAK_CRDS[@]}"; do
        kubectl delete crd "$crd" --ignore-not-found --wait --timeout=60s || rc=1
    done
    return "$rc"
}
