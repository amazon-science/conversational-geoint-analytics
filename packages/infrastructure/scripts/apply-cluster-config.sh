#!/usr/bin/env bash
# Apply cluster-level config (namespaces, ServiceAccounts, StorageClasses,
# ESO ClusterSecretStore, and ExternalSecrets) for an environment.
#
# Usage:
#   # AWS (default):
#   TARGET=integ ./apply-cluster-config.sh infra
#   TARGET=integ ./apply-cluster-config.sh platform
#
#   # Local k3s (only the infra phase applies — local has no ExternalSecrets):
#   MODE=local ./apply-cluster-config.sh infra
#
# Phase argument:
#   infra     — applies clusters/<spec>/infrastructure.yaml (BEFORE operators)
#   platform  — applies clusters/<spec>/platform.yaml (AFTER operators; AWS only)

set -euo pipefail

PHASE="${1:-}"
if [[ "$PHASE" != "infra" && "$PHASE" != "platform" ]]; then
    echo "Usage: $0 infra|platform"
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_deploy-common.sh
source "$SCRIPT_DIR/_deploy-common.sh"

# Phase name -> file name. (The infra phase applies infrastructure.yaml, not infra.yaml.)
case "$PHASE" in
    infra)    YAML_BASENAME="infrastructure.yaml" ;;
    platform) YAML_BASENAME="platform.yaml" ;;
esac
YAML_FILE="$INFRA_DIR/clusters/${CLUSTER_SPEC}/${YAML_BASENAME}"
if [[ ! -f "$YAML_FILE" ]]; then
    echo "ERROR: $YAML_FILE not found" >&2
    exit 1
fi

# Local mode: platform phase has no ExternalSecrets, so the platform.yaml is
# essentially a no-op. Skip rather than fail to keep `make dev` callable.
if [[ "$MODE" == "local" && "$PHASE" == "platform" ]]; then
    echo "Skipping platform-phase config: not used for MODE=local (no ExternalSecrets)"
    exit 0
fi

# AWS-platform-phase prep: ESO substitutions + CRD wait.
if [[ "$MODE" == "aws" && "$PHASE" == "platform" ]]; then
    # shellcheck source=ssm-helpers.sh
    source "$SCRIPT_DIR/ssm-helpers.sh"
    export_infra_vars "/fangorn/${TARGET}"
    # `--for=create` is load-bearing. `kubectl wait` on a *named* resource that
    # does not exist exits immediately with NotFound and never consults
    # --timeout, so without it this wait cannot ride out the one situation it
    # exists for: the CRD not being back yet. deploy:operators can reinstall
    # external-secrets (a failed release, a missing CRD), and the chart's CRDs
    # are recreated asynchronously, so a brief absence here is expected rather
    # than an error. (Observed on review2 in !716: deploy:operators saw this CRD
    # Established at 11:37:43, it was gone again by 11:37:47, and deploy:platform
    # failed 2s into what was written as a 60s wait.)
    if ! kubectl wait --for=create --for=condition=Established \
        crd/externalsecrets.external-secrets.io --timeout=60s; then
        echo "ERROR: CRD externalsecrets.external-secrets.io not Established." >&2
        echo "  The external-secrets release owns it. Re-run deploy:operators —" >&2
        echo "  install-operators.sh reinstalls a release whose CRDs went missing." >&2
        exit 1
    fi
fi

echo "Applying $PHASE config for $TARGET (MODE=$MODE, CLUSTER_SPEC=$CLUSTER_SPEC)"
envsubst < "$YAML_FILE" | kubectl apply -f -

# The per-service DB secrets exist only in the RDS Proxy topology (CDK creates a
# Secrets Manager secret per user for the proxy to authenticate with). With no
# proxy, db-init generates each service's k8s secret directly, so these
# ExternalSecrets are neither needed nor satisfiable — apply and wait for them
# only when the proxy is on. FANGORN_DB_PROXY_ENABLED comes from the deployment config
# via the generator; default (unset) is proxy-on, matching every env that
# predates the toggle.
PROXY_SECRETS_FILE="$INFRA_DIR/clusters/${CLUSTER_SPEC}/platform-proxy-secrets.yaml"
# The per-service ExternalSecrets exist only when the proxy is on, the env
# ships the proxy-secrets file, AND IAM database auth is OFF: with IAM auth,
# every client and the proxy itself authenticate with IAM tokens, so no
# per-service password exists to sync.
# DB_IAM_AUTH comes from export_infra_vars above. Apply and wait must gate on
# the exact same predicate — otherwise a proxy-on env missing the file would
# apply nothing yet `kubectl wait` for 120s on ESOs that were never created.
# One helper, both call sites, so they can't drift.
proxy_secrets_present() {
    [[ "${FANGORN_DB_PROXY_ENABLED:-true}" != "false" \
        && "${DB_IAM_AUTH:-false}" != "true" \
        && -f "$PROXY_SECRETS_FILE" ]]
}

# The master credential ExternalSecret (db-credentials → fangorn-db-credentials)
# is gated on the same auth flag alone: password auth needs it for db-init's
# superuser DSN and the Iceberg catalog consumers; IAM auth must not have it.
PASSWORD_SECRETS_FILE="$INFRA_DIR/clusters/${CLUSTER_SPEC}/platform-password-secrets.yaml"
password_secrets_present() {
    [[ "${DB_IAM_AUTH:-false}" != "true" && -f "$PASSWORD_SECRETS_FILE" ]]
}

if [[ "$MODE" == "aws" && "$PHASE" == "platform" ]] && password_secrets_present; then
    echo "Applying master DB credential secret (password-auth topology)"
    envsubst < "$PASSWORD_SECRETS_FILE" | kubectl apply -f -
fi

if [[ "$MODE" == "aws" && "$PHASE" == "platform" ]] && proxy_secrets_present; then
    echo "Applying per-service DB secrets (RDS Proxy topology)"
    envsubst < "$PROXY_SECRETS_FILE" | kubectl apply -f -
fi
# The test-seed shared secret exists only where the UI enables test seeding
# (review, integ), so only those overlays ship the file. Apply and wait share
# this predicate, like the DB credential files above.
TEST_SEED_SECRETS_FILE="$INFRA_DIR/clusters/${CLUSTER_SPEC}/platform-test-seed-secrets.yaml"
test_seed_secrets_present() {
    [[ -f "$TEST_SEED_SECRETS_FILE" ]]
}
if [[ "$MODE" == "aws" && "$PHASE" == "platform" ]] && test_seed_secrets_present; then
    echo "Applying test-seed shared secret"
    envsubst < "$TEST_SEED_SECRETS_FILE" | kubectl apply -f -
fi

# Converge existing clusters onto the IAM-auth invariant. `kubectl apply` never
# prunes, so an environment that switched to IAM auth (or predates the gate)
# still carries the credential ExternalSecrets an earlier run applied — and ESO
# keeps reconciling them, so the passwords stay projected into the cluster no
# matter what the manifests now say. Delete each ESO before its target Secret
# (the other order lets ESO recreate the Secret immediately), then the Secrets
# db-init itself created under password auth, including MLflow's in the mlops
# namespace. Nothing rendered by the chart reads any of these under IAM auth, so
# removal cannot strand a consumer.
if [[ "$MODE" == "aws" && "$PHASE" == "platform" && "${DB_IAM_AUTH:-false}" == "true" ]]; then
    echo "IAM database auth: removing any credential ExternalSecrets from earlier deploys"
    kubectl delete externalsecret db-credentials \
        warden-db-credentials-eso xylem-db-credentials-eso \
        entmoot-db-credentials-eso capabilities-db-credentials-eso \
        -n fangorn-platform --ignore-not-found
    kubectl delete secret fangorn-db-credentials \
        warden-db-credentials xylem-db-credentials \
        entmoot-db-credentials capabilities-db-credentials \
        -n fangorn-platform --ignore-not-found
    kubectl delete secret mlflow-db-credentials \
        -n "${MLOPS_NAMESPACE:-fangorn-mlops}" --ignore-not-found
    # db-init's Secrets RBAC (get/create/patch) is a Helm hook resource, so a
    # release switched to IAM auth never prunes it: hook resources are not in
    # the release manifest, and before-hook-creation only deletes what the
    # render still produces. Remove the standing grant in both namespaces.
    for _ns in fangorn-platform "${MLOPS_NAMESPACE:-fangorn-mlops}"; do
        kubectl delete role,rolebinding fangorn-db-init \
            -n "$_ns" --ignore-not-found
    done
fi

# AWS-platform: wait for required ExternalSecrets to be Ready. Auth secrets
# exist in every topology; db-credentials only under password auth (with IAM
# auth db-init logs in with an IAM token and no credential ESO exists); the
# per-service ones only when we just applied them.
if [[ "$MODE" == "aws" && "$PHASE" == "platform" ]]; then
    _base_secrets=(auth-secrets test-client-secrets)
    if password_secrets_present; then
        _base_secrets+=(db-credentials)
    fi
    kubectl wait externalsecret \
        "${_base_secrets[@]}" \
        -n fangorn-platform --for=condition=Ready --timeout=120s

    if proxy_secrets_present; then
        kubectl wait externalsecret \
            warden-db-credentials-eso xylem-db-credentials-eso \
            entmoot-db-credentials-eso capabilities-db-credentials-eso \
            -n fangorn-platform --for=condition=Ready --timeout=120s
    fi
    if test_seed_secrets_present; then
        kubectl wait externalsecret test-seed-secret \
            -n fangorn-platform --for=condition=Ready --timeout=120s
    fi
fi

echo "✓ $PHASE config applied"
