#!/usr/bin/env bash
# Scaffold the config for a new environment.
#
# Writes three things, because they are three different kinds of file:
#   config/deployments/<TARGET>.yaml     — the deployment config (the one you edit).
#                                          Not applied to anything; it GENERATES
#                                          the CDK context + env-var contract.
#   clusters/<TARGET>/                   — the cluster manifests that get applied.
#   helm/gateway/values-<TARGET>.yaml    — the gateway's routes + load balancer
#                                          shape. Every environment needs its own:
#                                          the deploy has no fallback, because
#                                          inheriting another environment's would
#                                          hand this one that environment's edge
#                                          network ACL and MCP server routes.
#
# Copies clusters/template/ — the maintained starting point — for the manifests.
# The template is parameterized with
# ${AWS_ACCOUNT}/${TARGET}/${AWS_PARTITION} placeholders that envsubst expands
# at `kubectl apply` time, so role ARNs, registries, and namespaces resolve from
# the environment at deploy time with no manual editing.
#
# Its sizing and service posture mirror `integ` (a continuously-exercised
# multi-service environment), but with nothing account-, region-, or
# domain-specific baked in.
#
# SRC_ENV can override the source (e.g. SRC_ENV=review to clone the review
# overlay, which additionally carries the CI warm-floor balloon).
#
# Usage:
#   TARGET=<env> ./packages/infrastructure/scripts/new-env.sh
#
# After this script: run `make bootstrap-env` to deploy CDK + mirror + push
# + helm + register in one command. Or run the individual scripts manually
# (see packages/infrastructure/scripts/README.md).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INFRA_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

if [[ -z "${TARGET:-}" ]]; then
    echo "ERROR: TARGET is required (e.g., TARGET=my-region)" >&2
    exit 1
fi

SRC="$INFRA_DIR/clusters/${SRC_ENV:-template}"
DST="$INFRA_DIR/clusters/${TARGET}"
CONFIG_SRC="$INFRA_DIR/config/deployments/${SRC_ENV:-template}.yaml"
CONFIG_DST="$INFRA_DIR/config/deployments/${TARGET}.yaml"
GATEWAY_SRC="$INFRA_DIR/helm/gateway/values-${SRC_ENV:-template}.yaml"
GATEWAY_DST="$INFRA_DIR/helm/gateway/values-${TARGET}.yaml"
# Keep the .tpl suffix on the clone: a plain .yaml is read by the deploy's static
# branch verbatim, leaving ${ACM_CERTIFICATE_ARN} et al. unexpanded — literals the
# empty-annotation guard cannot catch (they are non-empty, not "").
if [[ ! -f "$GATEWAY_SRC" && -f "${GATEWAY_SRC}.tpl" ]]; then
    GATEWAY_SRC="${GATEWAY_SRC}.tpl"
    GATEWAY_DST="${GATEWAY_DST}.tpl"
fi

if [[ -d "$DST" ]]; then
    echo "ERROR: $DST already exists. Refusing to overwrite." >&2
    exit 1
fi
if [[ -f "$CONFIG_DST" ]]; then
    echo "ERROR: $CONFIG_DST already exists. Refusing to overwrite." >&2
    exit 1
fi
if [[ -f "$GATEWAY_DST" ]]; then
    echo "ERROR: $GATEWAY_DST already exists. Refusing to overwrite." >&2
    exit 1
fi
if [[ ! -f "$GATEWAY_SRC" ]]; then
    echo "ERROR: source gateway values $GATEWAY_SRC not found" >&2
    exit 1
fi
if [[ ! -f "$CONFIG_SRC" ]]; then
    echo "ERROR: source deployment config $CONFIG_SRC not found" >&2
    exit 1
fi

if [[ ! -d "$SRC" ]]; then
    echo "ERROR: source template $SRC not found" >&2
    exit 1
fi

mkdir -p "$DST"
echo "Scaffolding $DST from $SRC..."
for f in infrastructure.yaml network-policy.yaml platform.yaml platform-password-secrets.yaml platform-proxy-secrets.yaml values.yaml; do
    [[ -f "$SRC/$f" ]] || continue
    cp "$SRC/$f" "$DST/$f"
    echo "  Wrote $f"
done

# The deployment config, named for the environment. Pre-fill the one required
# field so the scaffold is valid immediately: the template ships
# `environment: CHANGE-ME`, and the loader refuses a config whose `environment`
# does not match its filename — so filling it here removes the single most likely
# first-run failure.
mkdir -p "$(dirname "$CONFIG_DST")"
if grep -q '^environment: CHANGE-ME$' "$CONFIG_SRC"; then
    # Portable in-place edit (BSD and GNU sed disagree about -i).
    sed "s|^environment: CHANGE-ME$|environment: ${TARGET}|" "$CONFIG_SRC" > "$CONFIG_DST"
    echo "  Wrote config/deployments/${TARGET}.yaml (environment: ${TARGET})"
else
    cp "$CONFIG_SRC" "$CONFIG_DST"
    echo "  WARNING: $CONFIG_SRC no longer has the expected" >&2
    echo "           'environment: CHANGE-ME' line — set \`environment\` by hand." >&2
fi

# Gateway values for the environment. helm-deploy-gateway.sh requires a file per
# environment and deliberately has no fallback: inheriting another environment's
# would hand this one that environment's MCP server routes and edge network ACL.
cp "$GATEWAY_SRC" "$GATEWAY_DST"
echo "  Wrote helm/gateway/values-${TARGET}.yaml"

cat <<EOF

✓ Scaffolded ${TARGET}

  config/deployments/${TARGET}.yaml  ← the only file you should need to edit
  clusters/${TARGET}/
    infrastructure.yaml  namespaces, ServiceAccounts, NodePool
    network-policy.yaml  NetworkPolicy enforcement, applied after the platform upgrade
    platform.yaml        ExternalSecrets (auth)
    platform-password-secrets.yaml  master DB credential — password auth only
    platform-proxy-secrets.yaml     per-service DB credentials — proxy + password auth
    values.yaml          Helm overrides (sizing, features)
  helm/gateway/values-${TARGET}.yaml  gateway routes + load balancer shape

The cluster manifests use \${AWS_ACCOUNT} / \${TARGET} / \${AWS_PARTITION}
placeholders that envsubst expands at deploy time — no manual editing needed
for role ARNs, registries, or namespaces.

Next:
  1. Review config/deployments/${TARGET}.yaml. It defaults to the 'managed-aws'
     profile; account and region are discovered from your AWS credentials.
     For a custom domain, set edge.hostname + edge.hostedZoneId.
  2. Check the resolved config without deploying anything:
       cd packages/infrastructure/aws
       npx tsx lib/outputs/values-generator.ts --env ${TARGET} --env-contract
  3. Deploy:
       TARGET=${TARGET} make bootstrap-env

EOF
