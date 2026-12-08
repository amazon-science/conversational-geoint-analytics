#!/usr/bin/env bash
# Resolve FANGORN_GATEWAY_URL for an environment.
#
# Usage: TARGET=<env> ./packages/infrastructure/scripts/discover-endpoint.sh
# Output: prints "FANGORN_GATEWAY_URL=<url>" to stdout (consume via dotenv or eval).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_deploy-common.sh
source "$SCRIPT_DIR/_deploy-common.sh"

if [[ -z "${TARGET:-}" ]]; then
    echo "ERROR: TARGET is required" >&2
    exit 1
fi

# The gateway host has ONE source: the deployment config's edge.hostname, which
# _deploy-common.sh sourced as FANGORN_DOMAIN_NAME. Fall back to cdk.json's
# domainName only for environments that predate the deployment config (integ/review/prod).
DOMAIN="${FANGORN_DOMAIN_NAME:-}"
if [[ -z "$DOMAIN" ]]; then
    CDK_JSON="$INFRA_DIR/aws/cdk.json"
    if [[ -f "$CDK_JSON" ]]; then
        DOMAIN="$(jq -r --arg env "$TARGET" '.context[$env].domainName // empty' "$CDK_JSON" 2>/dev/null || true)"
    fi
fi

if [[ -n "$DOMAIN" ]]; then
    echo "FANGORN_GATEWAY_URL=https://${DOMAIN}"
    echo "Discovered gateway via domain: https://${DOMAIN}" >&2
    exit 0
fi

# Reached through a port-forward (gateway-tunnel.sh): the URL is the local end
# of the tunnel, whatever the load balancer looks like. Wait only for the
# gateway Service to exist, so the clients' tunnels have something to forward to.
if [[ "${FANGORN_GATEWAY_TUNNEL:-}" == "1" ]]; then
    echo "Waiting for the gateway Service (tunnel mode)..." >&2
    for i in $(seq 1 30); do
        SVC="$(kubectl get svc -n fangorn-gateway \
            -l gateway.envoyproxy.io/owning-gateway-name=fangorn \
            -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)"
        [[ -n "$SVC" ]] && break
        echo "  Attempt ${i}/30 — not ready yet..." >&2
        sleep 10
    done
    if [[ -z "${SVC:-}" ]]; then
        echo "ERROR: No gateway Service found after 5 minutes" >&2
        exit 1
    fi
    echo "FANGORN_GATEWAY_URL=http://localhost:3000"
    echo "FANGORN_GATEWAY_TUNNEL=1"
    echo "Gateway via port-forward to svc/${SVC}: http://localhost:3000" >&2
    exit 0
fi

# Review env / no domain — wait for the Envoy gateway's NLB hostname. Select
# by the owning-gateway label, never by type=LoadBalancer across namespaces:
# other LoadBalancer services (Keycloak in fangorn-auth) would match too and
# jsonpath concatenates every hit into one space-joined, invalid URL.
echo "Waiting for LoadBalancer hostname..." >&2
for i in $(seq 1 30); do
    HOSTNAME="$(kubectl get svc -n fangorn-gateway \
        -l gateway.envoyproxy.io/owning-gateway-name=fangorn \
        -o jsonpath='{.items[0].status.loadBalancer.ingress[0].hostname}' 2>/dev/null || true)"
    if [[ -n "$HOSTNAME" ]]; then
        break
    fi
    echo "  Attempt ${i}/30 — not ready yet..." >&2
    sleep 10
done

if [[ -z "${HOSTNAME:-}" ]]; then
    echo "ERROR: No LoadBalancer endpoint found after 5 minutes" >&2
    exit 1
fi

echo "FANGORN_GATEWAY_URL=http://${HOSTNAME}:3000"
echo "Discovered gateway via NLB: http://${HOSTNAME}:3000" >&2
