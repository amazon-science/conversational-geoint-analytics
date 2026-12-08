#!/usr/bin/env bash
# Helm deploy of the fangorn-auth chart: in-cluster Keycloak (a Keycloak CR plus
# the fangorn KeycloakRealmImport, run by the Keycloak Operator) and its
# PostgreSQL (a CloudNativePG Cluster). Both operators come from
# install-operators.sh, which must run first.
#
# Only for an environment whose deployment config selects
# `identity.provider: keycloak` AND does not point at an externally-run Keycloak.
# A cognito environment needs none of this and is skipped.
#
# Why this exists: deploy-aws.sh installs fangorn → observability → gateway, and
# nothing installed the auth chart, so `identity.provider: keycloak` configured
# the platform to TRUST a Keycloak that no phase ever deployed. Locally
# `make dev-auth` covers it; on AWS there was no equivalent.
#
# Usage:
#   # AWS (default):
#   TARGET=my-region ./helm-deploy-auth.sh
#
#   # Local k3s (upstream images, no ECR mirror) — `make dev-auth` wraps this:
#   MODE=local ./helm-deploy-auth.sh
#
# Environment:
#   FANGORN_DOMAIN_NAME                   — AWS: required; the public hostname,
#                                           Keycloak's token issuer.
#   FANGORN_AUTH_KEYCLOAK_ADMIN_USER      — AWS: required; the bootstrap admin
#   FANGORN_AUTH_KEYCLOAK_ADMIN_PASSWORD    (keycloak.auth.*).
#   FANGORN_AUTH_POSTGRES_PASSWORD        — AWS: required; the keycloak database
#                                           owner's password (postgresql.auth.password).
#   FANGORN_AUTH_UI_CLIENT_SECRET         — AWS: required; the realm's confidential
#   FANGORN_AUTH_API_CLIENT_SECRET          client secrets (keycloak.realm.clients.*),
#                                           which the platform's copies must equal.
#     The chart defaults all five to well-known dev literals so local dev needs
#     no setup; locally they are left alone, on AWS the deploy refuses to run
#     with any of them unset or equal to the chart default. Each reaches helm
#     through a mode-600 file (--set-file), never the command line.
#   FANGORN_AUTH_ACCEPT_DATA_LOSS=true    — proceed over a release from before the
#     CloudNativePG move (one that still owns PersistentVolumeClaim
#     /fangorn-auth-postgresql), accepting that the upgrade deletes Keycloak's
#     old database. Any other value, or unset, stops the deploy.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_deploy-common.sh
source "$SCRIPT_DIR/_deploy-common.sh"
# shellcheck source=_diagnose-lib.sh
source "$SCRIPT_DIR/_diagnose-lib.sh"

# Only deploy for a keycloak environment, and only when the operator has not
# pointed at a Keycloak they run themselves. The decision is shared with
# install-operators.sh (which installs the CloudNativePG operator on AWS only
# when this chart will need it), so it lives in _deploy-common.sh.
if ! auth_in_cluster_keycloak; then
    echo "Skipping auth chart (${AUTH_SKIP_REASON})"
    exit 0
fi

# Versions come from operator-versions.env, the same source the bundle and the
# ECR mirror use. The Keycloak tag is set per mode below: its ship tag on AWS,
# the upstream tag on a local k3s, which has no registry and pulls the upstream
# reference (replaced by `make build-third-party` when it has run).
SET_ARGS=()

# Keycloak's database is a CloudNativePG Cluster; its operand image is a full
# reference (the Cluster's imageName), not a registry/repository/tag triple, so
# it is set here per mode rather than through global.imageRegistry.
if [[ "$MODE" == "aws" ]]; then
    CNPG_POSTGRES_IMAGE="${ECR_REGISTRY}/fangorn-${TARGET}/cloudnative-pg/postgresql:${CNPG_POSTGRES_IMAGE_VERSION}"
else
    CNPG_POSTGRES_IMAGE="ghcr.io/cloudnative-pg/postgresql:${CNPG_POSTGRES_IMAGE_VERSION}"
fi
SET_ARGS+=(--set "postgresql.imageName=${CNPG_POSTGRES_IMAGE}")

if [[ "$MODE" == "aws" ]]; then
    # global.imageRegistry wins over the keycloak image's own registry in
    # auth.thirdPartyImage, redirecting it at the private mirror. Without it the
    # chart pulls keycloak from quay.io at install time, which fails outright in
    # a region with no public egress. Keycloak is rebuilt (docker/third-party/),
    # so ECR has it under its ship tag (image_ship_tag), not KEYCLOAK_VERSION.
    # shellcheck source=_manifest-lib.sh
    source "$SCRIPT_DIR/_manifest-lib.sh"
    _keycloak_tag="$(image_ship_tag keycloak)" || exit 1
    SET_ARGS+=(
        --set "global.imageRegistry=$(fangorn_image_prefix "$ECR_REGISTRY" "$TARGET")"
        --set keycloak.image.registry=""
        --set "keycloak.image.tag=${_keycloak_tag}"
        # Reachable through the gateway, not a per-service load balancer.
        --set service.type=ClusterIP
        --set service.port=80
        # Real TLS in front of it, so the realm must require it.
        --set keycloak.realm.sslRequired=external
    )
    # The browser-facing URL has to match how clients reach Keycloak, or every
    # token is rejected for a mismatched issuer. There is no usable default: a
    # Keycloak on AWS whose issuer is localhost rejects every real client.
    if [[ -z "${FANGORN_DOMAIN_NAME:-}" ]]; then
        echo "ERROR: FANGORN_DOMAIN_NAME is unset — the in-cluster Keycloak needs" >&2
        echo "       its public hostname as the token issuer." >&2
        exit 1
    fi
    SET_ARGS+=(
        --set "keycloak.hostname=https://${FANGORN_DOMAIN_NAME}"
        # TLS terminates in front of Keycloak; trust the gateway's
        # X-Forwarded-* for scheme and client address.
        --set keycloak.proxyHeaders=xforwarded
    )
    # The chart's credentials default to dev literals anyone can read in
    # values.yaml (admin/admin, the realm's fangorn-*-secret). Fail closed: each
    # must come from the environment (an ESO-synced secret, a CI variable) and
    # must not be the default. Entries are env var|chart key|chart default; the
    # defaults are held equal to values.yaml by test_helm_deploy_auth.py.
    AUTH_CREDENTIALS=(
        "FANGORN_AUTH_KEYCLOAK_ADMIN_USER|keycloak.auth.adminUser|admin"
        "FANGORN_AUTH_KEYCLOAK_ADMIN_PASSWORD|keycloak.auth.adminPassword|admin"  # pragma: allowlist secret
        "FANGORN_AUTH_POSTGRES_PASSWORD|postgresql.auth.password|keycloak"  # pragma: allowlist secret
        "FANGORN_AUTH_UI_CLIENT_SECRET|keycloak.realm.clients.ui.secret|fangorn-ui-secret"  # pragma: allowlist secret
        "FANGORN_AUTH_API_CLIENT_SECRET|keycloak.realm.clients.api.secret|fangorn-api-secret"  # pragma: allowlist secret
    )
    credential_errors=()
    for entry in "${AUTH_CREDENTIALS[@]}"; do
        IFS='|' read -r var _key default <<<"$entry"
        if [[ -z "${!var:-}" ]]; then
            credential_errors+=("${var} is unset")
        elif [[ "${!var}" == "$default" ]]; then
            credential_errors+=("${var} is the chart's default")
        fi
    done
    if ((${#credential_errors[@]})); then
        echo "ERROR: the in-cluster Keycloak on AWS would run with dev credentials:" >&2
        printf '         %s\n' "${credential_errors[@]}" >&2
        echo "       Supply each from the environment (e.g. an ESO-synced secret);" >&2
        echo "       the client secrets must equal the platform's copies." >&2
        exit 1
    fi
    # Through files, not --set: argv is visible in the process table and in any
    # log that echoes the command.
    CREDENTIAL_DIR="$(umask 077 && mktemp -d)"
    trap 'rm -rf "$CREDENTIAL_DIR"' EXIT
    for entry in "${AUTH_CREDENTIALS[@]}"; do
        IFS='|' read -r var key _default <<<"$entry"
        (umask 077 && printf '%s' "${!var}" >"$CREDENTIAL_DIR/$key")
        SET_ARGS+=(--set-file "${key}=${CREDENTIAL_DIR}/${key}")
    done
else
    SET_ARGS+=(
        --set service.type=LoadBalancer --set service.port=8080
        --set "keycloak.image.tag=${KEYCLOAK_VERSION}"
        # The browser reaches Keycloak through the port-forward / LoadBalancer
        # on localhost:8080 (clusters/local/values.yaml identity issuer).
        --set keycloak.hostname=http://localhost:8080
    )
fi

# Before the CloudNativePG move the chart ran its own postgres on the
# fangorn-auth-postgresql PVC, with no resource-policy keep. The current chart no
# longer lists it, so the first upgrade over such a release deletes it while the
# new Cluster initdbs empty — every runtime user, client and admin edit lost,
# silently. Stop unless the loss is acknowledged.
release_has_legacy_postgres_pvc() {
    helm get manifest fangorn-auth -n fangorn-auth 2>/dev/null | awk '
        function check() {
            if (kind == "PersistentVolumeClaim" && name == "fangorn-auth-postgresql") found = 1
        }
        /^---/ { check(); kind = ""; name = ""; in_meta = 0; next }
        /^kind:/ { kind = $2 }
        /^metadata:/ { in_meta = 1; next }
        in_meta && /^  name:/ && name == "" { name = $2; gsub(/["\047]/, "", name) }
        /^[^ #]/ { in_meta = 0 }
        END { check(); exit !found }
    '
}
if release_has_legacy_postgres_pvc; then
    if [[ "${FANGORN_AUTH_ACCEPT_DATA_LOSS:-}" == "true" ]]; then
        echo "WARNING: FANGORN_AUTH_ACCEPT_DATA_LOSS=true — upgrading over the old" >&2
        echo "         release deletes PersistentVolumeClaim/fangorn-auth-postgresql" >&2
        echo "         and Keycloak starts from an empty database." >&2
    else
        echo "ERROR: the installed fangorn-auth release still owns" >&2
        echo "       PersistentVolumeClaim/fangorn-auth-postgresql, Keycloak's database" >&2
        echo "       from before the CloudNativePG move. Upgrading deletes it and" >&2
        echo "       Keycloak starts empty (users, clients and admin edits are lost)." >&2
        echo "       Locally, where that loss is fine: make clean-all && make dev." >&2
        echo "       Otherwise take a backup of the keycloak database first, then" >&2
        echo "       rerun with FANGORN_AUTH_ACCEPT_DATA_LOSS=true." >&2
        exit 1
    fi
fi

VALUES_FILES=()
add_global_values
VALUES_FLAGS=()
for f in ${VALUES_FILES[@]+"${VALUES_FILES[@]}"}; do
    VALUES_FLAGS+=("-f" "$f")
done

# helm --wait covers only the chart's own objects (the alias Services); the
# workloads belong to the operators, so each CR is waited on explicitly, in
# dependency order: the database, then Keycloak — whose production `start`
# builds on boot and, on a first install, retries until initdb has finished —
# then the realm import Job, which runs once Keycloak is up.
echo "Deploying auth (Keycloak) → ${TARGET} (MODE=${MODE})"
if ! helm upgrade --install fangorn-auth "$INFRA_DIR/helm/auth" \
    --namespace fangorn-auth --create-namespace \
    --wait --timeout 900s \
    ${VALUES_FLAGS[@]+"${VALUES_FLAGS[@]}"} \
    "${SET_ARGS[@]}" \
    || ! kubectl wait --for=condition=Ready cluster/fangorn-auth-pg \
        -n fangorn-auth --timeout=300s \
    || ! kubectl wait --for=condition=Ready keycloak/fangorn-auth-keycloak \
        -n fangorn-auth --timeout=600s \
    || ! kubectl wait --for=condition=Done keycloakrealmimport/fangorn \
        -n fangorn-auth --timeout=600s; then

    echo "--- Auth deploy failed. Diagnosing ---" >&2
    kubectl get pods -n fangorn-auth -o wide 2>/dev/null || true
    kubectl get clusters.postgresql.cnpg.io -n fangorn-auth 2>/dev/null || true
    kubectl get keycloaks.k8s.keycloak.org,keycloakrealmimports.k8s.keycloak.org \
        -n fangorn-auth -o wide 2>/dev/null || true
    kubectl describe keycloaks.k8s.keycloak.org,keycloakrealmimports.k8s.keycloak.org \
        -n fangorn-auth 2>/dev/null | grep -A15 '^Status:' >&2 || true
    describe_not_ready_pods fangorn-auth 30
    kubectl get events -n fangorn-auth --sort-by='.lastTimestamp' 2>/dev/null | tail -20 >&2
    exit 1
fi

echo "✓ Auth deploy complete"
