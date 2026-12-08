#!/usr/bin/env bash
# Install the Keycloak Operator — the controller behind helm/auth's
# `k8s.keycloak.org/v2beta1` Keycloak and KeycloakRealmImport CRs.
#
# Keycloak publishes no official Helm chart for its operator; the supported
# install is the plain manifests in keycloak/keycloak-k8s-resources (kubernetes/:
# four CRDs and kubernetes.yml with the operator Deployment and its RBAC). They
# come at the KEYCLOAK_OPERATOR_VERSION tag (operator-versions.env), listed in
# operator-files.manifest. Air-gapped, set OPERATOR_FILES_DIR to the files/
# directory install.sh extracts from the operators bundle and nothing is
# downloaded.
#
# The operator runs in fangorn-auth and watches only that namespace (upstream's
# JOSDK_WATCH_CURRENT). kubernetes.yml carries no namespace, so it is rendered
# through a throwaway kustomization that sets one, sets the pull policy of the
# operator and of the Keycloak it deploys (KEYCLOAK_IMAGE_PULL_POLICY), and,
# with an image prefix, points the operator image and the Keycloak image it
# deploys (RELATED_IMAGE_KEYCLOAK and kc.operator.keycloak.image) at it.
#
# Images and pull secret follow install-operators.sh, which passes both:
#   IMAGE_PREFIX  <registry>/fangorn-<env>, under which the images sit at their
#                 operator-images.manifest paths (keycloak/keycloak-operator,
#                 keycloak/keycloak). Unset: the environment's ECR on MODE=aws,
#                 upstream's quay.io images elsewhere.
#   PULL_SECRET   the operator pod's imagePullSecrets[0].name; unset: none.
#
# There is no uninstall here: teardown needs neither the manifests nor a render,
# so it is keycloak_operator_teardown in _keycloak-operator-lib.sh (by label and
# CRD name), shared by teardown-local.sh (`make clean-all`) and helm-destroy.sh.
#
# Called by install-operators.sh (install).
#
# Usage:
#   MODE=local ./keycloak-operator.sh install|render
#   TARGET=<env> ./keycloak-operator.sh install

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_deploy-common.sh
source "$SCRIPT_DIR/_deploy-common.sh"
# shellcheck source=_ecr-lib.sh
source "$SCRIPT_DIR/_ecr-lib.sh"
# shellcheck source=_manifest-lib.sh
source "$SCRIPT_DIR/_manifest-lib.sh"
# shellcheck source=_keycloak-operator-lib.sh
source "$SCRIPT_DIR/_keycloak-operator-lib.sh"

KEYCLOAK_OPERATOR_FILES=(
    keycloak-operator/keycloaks.k8s.keycloak.org-v1.yml
    keycloak-operator/keycloakrealmimports.k8s.keycloak.org-v1.yml
    keycloak-operator/keycloakoidcclients.k8s.keycloak.org-v1.yml
    keycloak-operator/keycloaksamlclients.k8s.keycloak.org-v1.yml
)
KEYCLOAK_OPERATOR_OBJECTS="keycloak-operator/kubernetes.yml"
# The repo's pull policy (global.imagePullPolicy in helm/fangorn, the image
# pullPolicy values in helm/observability) for pinned tags. Upstream pulls
# Always: the operator container in kubernetes.yml, and the Keycloak
# StatefulSet by the operator's kc.operator.keycloak.image-pull-policy default
# (the Keycloak CR has no field for it). The render sets both from this.
KEYCLOAK_IMAGE_PULL_POLICY="IfNotPresent"

# fetch_files <dir> — put every file this script needs under <dir>/<name>.
fetch_files() {
    local dir="$1" name src
    for name in "${KEYCLOAK_OPERATOR_FILES[@]}" "$KEYCLOAK_OPERATOR_OBJECTS"; do
        mkdir -p "$dir/$(dirname "$name")"
        if [[ -n "${OPERATOR_FILES_DIR:-}" ]]; then
            if [[ ! -f "$OPERATOR_FILES_DIR/$name" ]]; then
                echo "ERROR: OPERATOR_FILES_DIR=$OPERATOR_FILES_DIR has no $name" >&2
                echo "       (rebuild the operators bundle with bundle.sh, then install.sh)" >&2
                return 1
            fi
            cp "$OPERATOR_FILES_DIR/$name" "$dir/$name"
        else
            if ! src="$(file_source "$name")"; then
                echo "ERROR: $name is not listed in operator-files.manifest" >&2
                return 1
            fi
            curl -fsSL --retry 3 -o "$dir/$name" "$src"
        fi
    done
    # A bundle built for another release (or a moved tag) would install an
    # operator that cannot run the pinned Keycloak. The operator Deployment is
    # labelled with its release, so check it against the pin.
    if ! grep -q "app.kubernetes.io/version: ${KEYCLOAK_OPERATOR_VERSION}\$" \
        "$dir/$KEYCLOAK_OPERATOR_OBJECTS"; then
        echo "ERROR: $KEYCLOAK_OPERATOR_OBJECTS is not release ${KEYCLOAK_OPERATOR_VERSION}" >&2
        return 1
    fi
}

# render <dir> — the operator objects as applied: namespaced, pulling
# KEYCLOAK_IMAGE_PULL_POLICY, with every image under IMAGE_PREFIX when there is
# one and the pod pulling with PULL_SECRET when there is one. Prints YAML on
# stdout.
render() {
    local dir="$1"
    local prefix operator_image="" keycloak_image=""
    if [[ -n "${IMAGE_PREFIX+x}" ]]; then
        prefix="$IMAGE_PREFIX"
    elif [[ "$MODE" == "aws" ]]; then
        prefix="$(fangorn_image_prefix "$ECR_REGISTRY" "$TARGET")"
    else
        prefix=""
    fi
    if [[ -n "$prefix" ]]; then
        operator_image="${prefix}/$(image_ecr_repo keycloak-operator):${KEYCLOAK_OPERATOR_VERSION}"
        # Keycloak is rebuilt (docker/third-party/keycloak), so a registry has it
        # under its ship tag (image_ship_tag), not KEYCLOAK_VERSION.
        local keycloak_tag
        keycloak_tag="$(image_ship_tag keycloak)" || return 1
        keycloak_image="${prefix}/$(image_ecr_repo keycloak):${keycloak_tag}"
    fi
    {
        cat <<EOF
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
resources:
  - $(basename "$KEYCLOAK_OPERATOR_OBJECTS")
# Upstream's own kustomization uses this transformer rather than the plain
# \`namespace:\` field: the ClusterRoleBinding names its ServiceAccount in the
# \`keycloak\` namespace, and only allServiceAccounts rewrites that subject.
transformers:
  - |-
    apiVersion: builtin
    kind: NamespaceTransformer
    metadata:
      name: keycloak-operator-namespace
      namespace: ${KEYCLOAK_OPERATOR_NAMESPACE}
    setRoleBindingSubjects: allServiceAccounts
    fieldSpecs:
    - path: metadata/namespace
      create: true
patches:
  - target:
      kind: Deployment
      name: keycloak-operator
    patch: |-
      apiVersion: apps/v1
      kind: Deployment
      metadata:
        name: keycloak-operator
      spec:
        template:
          spec:
            containers:
              - name: keycloak-operator
                imagePullPolicy: ${KEYCLOAK_IMAGE_PULL_POLICY}
                env:
                  - name: kc.operator.keycloak.image-pull-policy
                    value: ${KEYCLOAK_IMAGE_PULL_POLICY}
EOF
        if [[ -n "$operator_image" ]]; then
            cat <<EOF
  - target:
      kind: Deployment
      name: keycloak-operator
    patch: |-
      apiVersion: apps/v1
      kind: Deployment
      metadata:
        name: keycloak-operator
      spec:
        template:
          spec:
            containers:
              - name: keycloak-operator
                image: ${operator_image}
                env:
                  - name: RELATED_IMAGE_KEYCLOAK
                    value: ${keycloak_image}
                  - name: kc.operator.keycloak.image
                    value: ${keycloak_image}
EOF
        fi
        if [[ -n "${PULL_SECRET:-}" ]]; then
            cat <<EOF
  - target:
      kind: Deployment
      name: keycloak-operator
    patch: |-
      apiVersion: apps/v1
      kind: Deployment
      metadata:
        name: keycloak-operator
      spec:
        template:
          spec:
            imagePullSecrets:
              - name: ${PULL_SECRET}
EOF
        fi
    } > "$dir/$(dirname "$KEYCLOAK_OPERATOR_OBJECTS")/kustomization.yaml"
    kubectl kustomize "$dir/$(dirname "$KEYCLOAK_OPERATOR_OBJECTS")"
}

install() {
    local dir="$1" name crd
    if ! kubectl get namespace "$KEYCLOAK_OPERATOR_NAMESPACE" >/dev/null 2>&1; then
        kubectl create namespace "$KEYCLOAK_OPERATOR_NAMESPACE"
    fi

    # Server-side: the Keycloak and KeycloakRealmImport CRDs are over the 256 KB
    # last-applied-configuration annotation limit of a client-side apply.
    echo "Applying Keycloak Operator CRDs ${KEYCLOAK_OPERATOR_VERSION} (server-side)"
    for name in "${KEYCLOAK_OPERATOR_FILES[@]}"; do
        kubectl apply --server-side --force-conflicts -f "$dir/$name"
    done
    for crd in "${KEYCLOAK_CRDS[@]}"; do
        kubectl wait --for=condition=Established --timeout=60s "crd/${crd}"
    done

    echo "Applying Keycloak Operator ${KEYCLOAK_OPERATOR_VERSION} → ${KEYCLOAK_OPERATOR_NAMESPACE}"
    render "$dir" > "$dir/operator.yaml"
    kubectl apply --server-side --force-conflicts -f "$dir/operator.yaml"
    if ! kubectl rollout status deploy/keycloak-operator \
        -n "$KEYCLOAK_OPERATOR_NAMESPACE" --timeout=300s; then
        echo "--- Keycloak Operator rollout failed ---" >&2
        kubectl get pods -n "$KEYCLOAK_OPERATOR_NAMESPACE" \
            -l app.kubernetes.io/name=keycloak-operator -o wide >&2 || true
        kubectl logs -n "$KEYCLOAK_OPERATOR_NAMESPACE" deploy/keycloak-operator \
            --tail=50 >&2 || true
        return 1
    fi
    echo "✓ Keycloak Operator ready"
}

main() {
    local action="${1:-}"
    case "$action" in
        install|render) ;;
        *)
            echo "Usage: $0 install|render" >&2
            exit 2
            ;;
    esac
    local work
    work="$(mktemp -d)"
    # shellcheck disable=SC2064  # expand now: $work is local to main.
    trap "rm -rf '$work'" EXIT
    fetch_files "$work"
    "$action" "$work"
}

main "$@"
