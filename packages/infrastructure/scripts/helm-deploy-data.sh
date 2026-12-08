#!/usr/bin/env bash
# Helm deploy of the fangorn-data chart: the local platform PostgreSQL (a
# CloudNativePG Cluster) and Valkey (a valkey-operator ValkeyCluster), plus the
# Secrets, alias Services and NetworkPolicy around them. Both operators come
# from install-operators.sh (`make infrastructure`), which must run first.
#
# Local k3s only. AWS environments use Aurora and ElastiCache Serverless, which
# CDK provisions; nothing in-cluster stands in for them there.
#
# Usage (`make dev-infra` wraps this):
#   MODE=local ./helm-deploy-data.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Refuse AWS before _deploy-common.sh, which would otherwise go looking for an
# AWS account and a TARGET first and fail with a less useful message.
if [[ "${MODE:-aws}" != "local" ]]; then
    echo "ERROR: helm-deploy-data.sh is MODE=local only (got MODE=${MODE:-aws})." >&2
    echo "       AWS uses Aurora/ElastiCache, provisioned by CDK; there is no" >&2
    echo "       in-cluster data chart to deploy there." >&2
    exit 1
fi
# shellcheck source=_deploy-common.sh
source "$SCRIPT_DIR/_deploy-common.sh"

NS_PLATFORM="fangorn-platform"
# The CR names are values in the chart (postgresql.clusterName,
# valkey.clusterName), deliberately independent of the release name; these are
# the chart defaults, which the waits below must match.
PG_CLUSTER="fangorn-pg"
VALKEY_CLUSTER="fangorn-valkey"

# Image pins come from operator-versions.env (sourced by _deploy-common.sh) —
# the chart has no default tag to fall back on.
SET_ARGS=(
    --set "postgresql.clusterName=${PG_CLUSTER}"
    --set "postgresql.imageName=ghcr.io/cloudnative-pg/postgresql:${CNPG_POSTGRES_IMAGE_VERSION:?CNPG_POSTGRES_IMAGE_VERSION is not pinned in operator-versions.env}"
    --set "valkey.clusterName=${VALKEY_CLUSTER}"
    --set "valkey.image=docker.io/valkey/valkey:${VALKEY_VERSION:?VALKEY_VERSION is not pinned in operator-versions.env}"
)

# This chart was the fangorn-dev release before it became fangorn-data. The CRs
# and Secrets keep their names but carry the old release's ownership, so helm
# refuses to adopt them; a one-time `make clean-all` removes them (and the old
# release with its namespace). Say so rather than fail on an ownership error.
if helm status fangorn-dev --namespace "$NS_PLATFORM" >/dev/null 2>&1; then
    echo "ERROR: the old fangorn-dev release is still installed in ${NS_PLATFORM}." >&2
    echo "       It became fangorn-data; run 'make clean-all && make dev' once" >&2
    echo "       (local Postgres and Valkey data do not carry over)." >&2
    exit 1
fi

# helm covers only the chart's own objects; the database and the cache are run
# by the operators after the release returns, so each CR is waited on. The waits
# are load-bearing: db-init runs as a pre-install hook of the fangorn release
# that follows and must find the CNPG primary accepting connections, and the
# ValkeyCluster's Ready condition means its slots are assigned and the node
# serves, so the platform pods that follow find it up.
echo "Deploying data services (PostgreSQL, Valkey) → ${NS_PLATFORM} (MODE=${MODE})"
# clusters/<spec>/global.yaml (optional) — the pull secrets every chart takes.
VALUES_FILES=()
add_global_values
VALUES_FLAGS=()
for f in ${VALUES_FILES[@]+"${VALUES_FILES[@]}"}; do
    VALUES_FLAGS+=("-f" "$f")
done

if ! helm upgrade --install fangorn-data "$INFRA_DIR/helm/fangorn-data" \
    --namespace "$NS_PLATFORM" --create-namespace \
    --timeout 5m \
    ${VALUES_FLAGS[@]+"${VALUES_FLAGS[@]}"} \
    "${SET_ARGS[@]}" \
    || ! kubectl wait --for=condition=Ready "cluster/${PG_CLUSTER}" \
        -n "$NS_PLATFORM" --timeout=300s \
    || ! kubectl wait --for=condition=Ready "valkeycluster/${VALKEY_CLUSTER}" \
        -n "$NS_PLATFORM" --timeout=300s; then

    echo "--- Data services deploy failed. Diagnosing ---" >&2
    kubectl get clusters.postgresql.cnpg.io,valkeyclusters.valkey.io \
        -n "$NS_PLATFORM" -o wide >&2 2>/dev/null || true
    kubectl get pods -n "$NS_PLATFORM" -o wide \
        -l 'cnpg.io/cluster' >&2 2>/dev/null || true
    kubectl get pods -n "$NS_PLATFORM" -o wide \
        -l 'valkey.io/cluster' >&2 2>/dev/null || true
    kubectl get events -n "$NS_PLATFORM" --sort-by='.lastTimestamp' 2>/dev/null \
        | tail -20 >&2 || true
    exit 1
fi

echo "✓ Data services deployed to ${NS_PLATFORM}"
