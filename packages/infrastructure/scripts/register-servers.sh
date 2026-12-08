#!/bin/bash
# =============================================================================
# Unified Server Registration Script for Fangorn
# =============================================================================
# Registers MCP servers with Xylem Gateway using configuration from the
# fangorn-server-registry ConfigMap. Supports both Keycloak and Cognito auth.
#
# Usage:
#   # In-cluster (reads from ConfigMap):
#   ./register-servers.sh
#
#   # Local development (with port-forward):
#   FANGORN_GATEWAY_URL=http://localhost:3000 ./register-servers.sh
#
#   # AWS environment (with Cognito):
#   COGNITO_CLIENT_SECRET=xxx ./register-servers.sh
#
#   # Externally managed Keycloak (remote realm, DNS not owned by Fangorn):
#   FANGORN_GATEWAY_URL=https://fangorn.example.com \
#   KEYCLOAK_URL=https://sso.example.com KEYCLOAK_REALM=corp \
#   KEYCLOAK_USERNAME=env-owner KEYCLOAK_PASSWORD=xxx \
#   KEYCLOAK_CLIENT_SECRET=xxx ./register-servers.sh
#
# Exits non-zero, naming them, when a server this release ships is not
# registered: a platform server from the ConfigMap or Xylem's own workspace
# server. A server whose component is tagged `external` (it reaches a public
# host that may be unavailable) is named in a warning and does not fail the run.
#
# Environment Variables (secrets - not in ConfigMap):
#   KEYCLOAK_CLIENT_SECRET  - Keycloak client secret (default: fangorn-api-secret)
#   KEYCLOAK_USERNAME       - Keycloak admin user (default: admin)
#   KEYCLOAK_PASSWORD       - Keycloak admin password (default: admin)
#   COGNITO_CLIENT_SECRET   - Cognito machine client secret (or use k8s secret below)
#   COGNITO_SECRET_NAME     - K8s secret name for Cognito (default: fangorn-cognito-credentials)
#
# Environment Variables (overrides - optional):
#   FANGORN_GATEWAY_URL     - Override gateway URL from config
#   KEYCLOAK_URL            - Override Keycloak URL from config. Also disables
#                             the local-mode localhost:8080 rewrite — required
#                             for externally managed Keycloak.
#   KEYCLOAK_REALM          - Override Keycloak realm from config
#   KEYCLOAK_CLIENT_ID      - Override Keycloak client ID from config (fangorn-api)
#   MAX_RETRIES             - Max retries for health checks (default: 30)
#   RETRY_INTERVAL          - Seconds between retries (default: 2)
# =============================================================================

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log_info() { echo -e "${GREEN}[INFO]${NC} $1"; }
log_warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1"; }

# Copy of resolve_cognito_client_secret / wait_for_health from _admin-lib.sh —
# this script is mounted into its Job as a single-file ConfigMap, so it cannot
# source the lib. tests/test_admin_lib.py keeps the copies identical.
resolve_cognito_client_secret() {
    local client_id="$1"
    local namespace="${NAMESPACE:-fangorn-platform}"
    local secret_name="${COGNITO_SECRET_NAME:-fangorn-cognito-credentials}"
    local client_secret="${COGNITO_CLIENT_SECRET:-}"

    # A hand-made override; nothing in the repo creates this secret.
    if [[ -z "$client_secret" ]]; then
        log_info "COGNITO_CLIENT_SECRET not set, checking Kubernetes secret..."
        client_secret=$(kubectl get secret "$secret_name" -n "$namespace" \
            -o jsonpath='{.data.client-secret}' 2>/dev/null | base64 -d 2>/dev/null) || true
    fi

    # The secret ESO creates from the Cognito machine client.
    if [[ -z "$client_secret" ]]; then
        log_info "Checking ESO-managed secret (fangorn-auth-secrets)..."
        client_secret=$(kubectl get secret fangorn-auth-secrets -n "$namespace" \
            -o jsonpath='{.data.COGNITO_MACHINE_CLIENT_SECRET}' 2>/dev/null | base64 -d 2>/dev/null) || true
    fi

    # Last resort: ask Cognito directly, as the CI pipeline does. Needs
    # cognito-idp:DescribeUserPoolClient, which a deploying operator has.
    if [[ -z "$client_secret" && -n "${COGNITO_USER_POOL_ID:-}" ]]; then
        log_info "Resolving client secret from Cognito..."
        client_secret=$(aws cognito-idp describe-user-pool-client \
            --user-pool-id "$COGNITO_USER_POOL_ID" \
            --client-id "$client_id" \
            --query 'UserPoolClient.ClientSecret' --output text 2>/dev/null) || true
        # A public client has no secret; the CLI prints the literal None.
        [[ "$client_secret" == "None" ]] && client_secret="" # pragma: allowlist secret
    fi

    if [[ -z "$client_secret" ]]; then
        log_error "Cognito client secret not found"
        log_info "Tried: \$COGNITO_CLIENT_SECRET, secret ${secret_name}/client-secret,"
        log_info "       secret fangorn-auth-secrets/COGNITO_MACHINE_CLIENT_SECRET,"
        log_info "       and describe-user-pool-client (needs \$COGNITO_USER_POOL_ID)."
        return 1
    fi

    # shellcheck disable=SC2034  # read by the caller
    RESOLVED_CLIENT_SECRET="$client_secret"
}

wait_for_health() {
    local name="$1"
    local url="$2"
    local max_retries="$3"
    local retry_interval="$4"

    log_info "Waiting for ${name} at ${url}..."

    local status curl_rc
    for i in $(seq 1 "$max_retries"); do
        # The HTTP status and curl's exit code are kept apart: a bare `curl -sf`
        # collapses "host does not resolve", "TLS failed", 404 and 503 into one
        # failure that reads as an unhealthy service whatever actually broke.
        status=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 \
            "${url}/health" 2>/dev/null) && curl_rc=0 || curl_rc=$?

        if [[ "$curl_rc" -eq 0 ]] && [[ "$status" == "200" ]]; then
            log_info "${name} is healthy"
            return 0
        fi

        # Exit 6 is "could not resolve host": no amount of retrying fixes a
        # missing DNS record, so name it and stop.
        if [[ "$curl_rc" -eq 6 ]]; then
            log_error "Cannot resolve the host in ${url} — this is a DNS failure, not an unhealthy ${name}."
            log_error "Check the gateway's DNS record and external-dns in fangorn-infrastructure."
            return 1
        fi

        if [[ "$i" -eq "$max_retries" ]]; then
            log_error "${name} not healthy after ${max_retries} attempts (last: curl exit ${curl_rc}, HTTP ${status:-none})"
            return 1
        fi

        log_warn "Attempt $i/$max_retries - ${name} not ready (curl exit ${curl_rc}, HTTP ${status:-none}), retrying in ${retry_interval}s..."
        sleep "$retry_interval"
    done
}

AUTH_TOKEN=""
# Workspace every authenticated request declares (Warden refuses none).
AUTH_WORKSPACE=""
CONFIG_JSON=""
SERVERS_JSON=""

load_config_from_configmap() {
    local namespace="${NAMESPACE:-fangorn-platform}"
    local configmap_name="${CONFIGMAP_NAME:-fangorn-server-registry}"

    log_info "Loading configuration from ConfigMap: ${configmap_name}"

    if ! command -v kubectl &> /dev/null; then
        log_error "kubectl not found - cannot read ConfigMap"
        return 1
    fi

    CONFIG_JSON=$(kubectl get configmap "$configmap_name" -n "$namespace" \
        -o jsonpath='{.data.config\.json}' 2>/dev/null) || {
        log_error "Failed to read config.json from ConfigMap"
        return 1
    }

    SERVERS_JSON=$(kubectl get configmap "$configmap_name" -n "$namespace" \
        -o jsonpath='{.data.servers\.json}' 2>/dev/null) || {
        log_error "Failed to read servers.json from ConfigMap"
        return 1
    }

    log_info "Successfully loaded configuration from ConfigMap"
}

get_keycloak_token() {
    local keycloak_url="$1"
    local realm="$2"
    local client_id="$3"

    # Secrets from environment (not ConfigMap)
    local client_secret="${KEYCLOAK_CLIENT_SECRET:-fangorn-api-secret}"
    local username="${KEYCLOAK_USERNAME:-admin}"
    local password="${KEYCLOAK_PASSWORD:-admin}"
    local max_retries="${MAX_RETRIES:-30}"
    local retry_interval="${RETRY_INTERVAL:-2}"
    local grant_type="${KEYCLOAK_GRANT_TYPE:-password}"

    # Validate up front: the dispatch below is ``== client_credentials`` else
    # password, so an unrecognised value (e.g. the hyphenated
    # ``client-credentials`` half the OAuth docs use) would SILENTLY fall through
    # to a password grant with admin/admin — a 401 against an external realm that
    # reads like a bad client secret, while the log claims the flow you asked for.
    # Fail loudly instead of guessing.
    if [[ "$grant_type" != "password" && "$grant_type" != "client_credentials" ]]; then
        log_error "Invalid KEYCLOAK_GRANT_TYPE='${grant_type}' — expected 'password' or 'client_credentials'"
        return 1
    fi

    log_info "Getting authentication token from Keycloak..."
    log_info "  URL: ${keycloak_url}"
    log_info "  Realm: ${realm}"

    local token_url="${keycloak_url}/realms/${realm}/protocol/openid-connect/token"

    local response curl_status last_response=""
    for i in $(seq 1 "$max_retries"); do
        if [[ "$grant_type" == "client_credentials" ]]; then
            response=$(curl -sf -X POST "$token_url" \
                -H "Content-Type: application/x-www-form-urlencoded" \
                -d "grant_type=client_credentials" \
                -d "client_id=${client_id}" \
                -d "client_secret=${client_secret}" 2>&1)
        else
            response=$(curl -sf -X POST "$token_url" \
                -H "Content-Type: application/x-www-form-urlencoded" \
                -d "grant_type=password" \
                -d "client_id=${client_id}" \
                -d "client_secret=${client_secret}" \
                -d "username=${username}" \
                -d "password=${password}" 2>&1)
        fi
        curl_status=$?
        last_response="$response"

        if [[ "$curl_status" -eq 0 ]]; then
            AUTH_TOKEN=$(echo "$response" | grep -o '"access_token":"[^"]*"' | sed 's/"access_token":"//;s/"$//')
            if [[ -n "$AUTH_TOKEN" ]]; then
                if [[ "$i" -gt 1 ]]; then
                    log_info "Successfully obtained auth token from Keycloak (attempt $i/$max_retries)"
                else
                    log_info "Successfully obtained auth token from Keycloak"
                fi
                return 0
            fi
        fi

        if [[ "$i" -eq "$max_retries" ]]; then
            log_error "Failed to get auth token from Keycloak after ${max_retries} attempts"
            log_error "Response: $last_response"
            return 1
        fi

        log_warn "Attempt $i/$max_retries - Keycloak token fetch failed, retrying in ${retry_interval}s..."
        sleep "$retry_interval"
    done
}

get_cognito_token() {
    local domain="$1"
    local client_id="$2"

    local namespace="${NAMESPACE:-fangorn-platform}"
    local secret_name="${COGNITO_SECRET_NAME:-fangorn-cognito-credentials}"
    local client_secret
    if resolve_cognito_client_secret "$client_id"; then
        client_secret="$RESOLVED_CLIENT_SECRET"
    else
        log_info "Either:"
        log_info "  1. Set COGNITO_CLIENT_SECRET environment variable"
        log_info "  2. Create secret: kubectl create secret generic $secret_name \\"
        log_info "       -n $namespace --from-literal=client-secret=<secret>"
        log_info ""
        log_info "Retrieve the secret with:"
        log_info "  aws cognito-idp describe-user-pool-client \\"
        log_info "    --user-pool-id <pool-id> --client-id ${client_id} \\"
        log_info "    --query 'UserPoolClient.ClientSecret' --output text"
        return 1
    fi

    log_info "Getting authentication token from Cognito..."
    log_info "  Domain: ${domain}"
    log_info "  Client ID: ${client_id}"

    local token_url="${domain}/oauth2/token"
    local auth_header
    auth_header=$(echo -n "${client_id}:${client_secret}" | base64 | tr -d '\n')

    local max_retries="${MAX_RETRIES:-30}"
    local retry_interval="${RETRY_INTERVAL:-2}"

    local response curl_status last_response=""
    for i in $(seq 1 "$max_retries"); do
        response=$(curl -sf -X POST "$token_url" \
            -H "Content-Type: application/x-www-form-urlencoded" \
            -H "Authorization: Basic ${auth_header}" \
            -d "grant_type=client_credentials" \
            -d "scope=fangorn-api/admin" 2>&1)
        curl_status=$?
        last_response="$response"

        if [[ "$curl_status" -eq 0 ]]; then
            AUTH_TOKEN=$(echo "$response" | grep -o '"access_token":"[^"]*"' | sed 's/"access_token":"//;s/"$//')
            if [[ -n "$AUTH_TOKEN" ]]; then
                if [[ "$i" -gt 1 ]]; then
                    log_info "Successfully obtained auth token from Cognito (attempt $i/$max_retries)"
                else
                    log_info "Successfully obtained auth token from Cognito"
                fi
                return 0
            fi
        fi

        if [[ "$i" -eq "$max_retries" ]]; then
            log_error "Failed to get auth token from Cognito after ${max_retries} attempts"
            log_error "Response: $last_response"
            return 1
        fi

        log_warn "Attempt $i/$max_retries - Cognito token fetch failed, retrying in ${retry_interval}s..."
        sleep "$retry_interval"
    done
}

get_auth_token() {
    local auth_provider
    auth_provider=$(echo "$CONFIG_JSON" | jq -r '.authProvider')

    case "$auth_provider" in
        keycloak)
            local keycloak_url keycloak_realm keycloak_client_id
            keycloak_url="${KEYCLOAK_URL:-$(echo "$CONFIG_JSON" | jq -r '.keycloak.url')}"
            keycloak_realm="${KEYCLOAK_REALM:-$(echo "$CONFIG_JSON" | jq -r '.keycloak.realm')}"
            keycloak_client_id="${KEYCLOAK_CLIENT_ID:-$(echo "$CONFIG_JSON" | jq -r '.keycloak.clientId')}"
            get_keycloak_token "$keycloak_url" "$keycloak_realm" "$keycloak_client_id"
            ;;
        cognito)
            local cognito_domain cognito_client_id
            cognito_domain=$(echo "$CONFIG_JSON" | jq -r '.cognito.domain')
            # Use machineClientId for server registration (client credentials flow)
            cognito_client_id=$(echo "$CONFIG_JSON" | jq -r '.cognito.machineClientId // .cognito.clientId')
            get_cognito_token "$cognito_domain" "$cognito_client_id"
            ;;
        *)
            log_error "Unknown auth provider: $auth_provider"
            return 1
            ;;
    esac
}


# The registering principal's personal workspace, provisioned on first call.
# Server registration is platform-scoped, but every identity-token request must
# name a workspace; the caller's own personal one grants nothing extra.
resolve_auth_workspace() {
    local warden_url="$1"
    local response
    response=$(curl -sf -X POST "${warden_url}/api/v1/workspaces/personal" \
        -H "Authorization: Bearer ${AUTH_TOKEN}") || {
        log_error "Failed to resolve personal workspace from ${warden_url}"
        return 1
    }
    AUTH_WORKSPACE=$(echo "$response" | jq -r '.workspace.id // empty')
    if [[ -z "$AUTH_WORKSPACE" ]]; then
        log_error "Warden returned no personal workspace: ${response}"
        return 1
    fi
    log_info "Requests declare workspace ${AUTH_WORKSPACE}"
}

wait_for_xylem() {
    wait_for_health Xylem "$1" "${MAX_RETRIES:-30}" "${RETRY_INTERVAL:-2}"
}

wait_for_mcp_server() {
    local name="$1"
    local endpoint="$2"
    local max_retries="${3:-60}"
    local retry_interval=5

    log_info "Waiting for $name at $endpoint..."

    for i in $(seq 1 "$max_retries"); do
        local status_code
        status_code=$(curl -s -o /dev/null -w "%{http_code}" "$endpoint" 2>/dev/null || echo "000")

        # MCP servers return various codes when ready
        if [[ "$status_code" =~ ^(200|307|400|401|405|406)$ ]]; then
            log_info "$name is ready (HTTP $status_code)"
            return 0
        fi

        if [[ "$i" -eq "$max_retries" ]]; then
            log_warn "$name not ready after $max_retries attempts (HTTP $status_code)"
            return 1
        fi

        log_info "Attempt $i/$max_retries - $name not ready (HTTP $status_code), retrying..."
        sleep "$retry_interval"
    done
}

prune_removed_servers() {
    local xylem_url="$1"
    # Server rows upsert ON CONFLICT (id) and are only ever touched at
    # registration time, so a server DELETED from the chart keeps its row — and
    # its tools stay in mcp_tools, where the gateway still advertises them. An
    # agent then calls a verb whose backing Deployment no longer exists.
    #
    # Registration is the only place that knows the full intended set, so it is
    # where the reconcile belongs: anything registered but no longer in
    # servers.json (plus the xylem-workspace/gateway rows this script also
    # registers) is deleted.
    local expected registered stale
    expected=$(echo "$SERVERS_JSON" | jq -r '.[].id')
    # These are registered by this script under fixed ids, not from servers.json.
    expected="${expected}
xylem-workspace
xylem-gateway"

    registered=$(curl -sf "${xylem_url}/api/v1/gateway/servers" \
        -H "Authorization: Bearer ${AUTH_TOKEN}" -H "X-Fangorn-Workspace: ${AUTH_WORKSPACE}" 2>/dev/null | \
        jq -r '.items[].id' 2>/dev/null) || {
        log_warn "Could not list servers — skipping prune"
        return 0
    }

    stale=$(comm -13 <(echo "$expected" | sort -u) <(echo "$registered" | sort -u))
    if [[ -z "$stale" ]]; then
        log_info "No stale server registrations to prune"
        return 0
    fi

    while IFS= read -r id; do
        [[ -z "$id" ]] && continue
        log_warn "Pruning stale server registration: $id"
        if curl -sf -X DELETE "${xylem_url}/api/v1/gateway/servers/${id}" \
            -H "Authorization: Bearer ${AUTH_TOKEN}" -H "X-Fangorn-Workspace: ${AUTH_WORKSPACE}" >/dev/null 2>&1; then
            log_info "  removed $id"
        else
            log_warn "  could not remove $id (leaving it; re-run to retry)"
        fi
    done <<< "$stale"
}

register_server() {
    local xylem_url="$1"
    local id="$2"
    local name="$3"
    local endpoint="$4"
    local introspect="${5:-true}"
    local tool_group="${6:-}"
    local self_publishing="${7:-false}"
    local max_retries="${REGISTER_RETRIES:-3}"
    local retry_delay="${REGISTER_RETRY_DELAY:-10}"

    log_info "Registering: $name ($id) at $endpoint"

    local tool_group_field=""
    if [[ -n "$tool_group" ]]; then
        tool_group_field=", \"tool_group\": \"$tool_group\""
    fi

    # All platform data-source servers (ESRI, OGC, roots-*) are shared
    # capabilities and must be invokable from ANY workspace. metadata.global=true
    # keeps their tools un-scoped (workspace_id=None); without it the registry
    # stamps every tool with the registering caller's default workspace, so both
    # discovery AND invocation (e.g. roots-geospatial-esri-1_ASAMeventsV1) fail from every
    # other workspace with "scoped to a different workspace". Tool-group access
    # control and per-result workspace isolation are unaffected.
    #
    # managed_by marks the row as ours rather than the API's. This script upserts
    # every declared server on each deploy and prunes rows it does not declare,
    # so an operator unregistering a declared server through the UI would see it
    # reappear on the next deploy with no explanation. Xylem surfaces this as
    # `declaratively_managed` on the operations facet and the UI disables the
    # affordance rather than offering an action it cannot honour.
    local attempt
    for attempt in $(seq 1 "$max_retries"); do
        local http_code response
        response=$(curl -s -w "\n%{http_code}" -X POST "${xylem_url}/api/v1/gateway/servers" \
            -H "Content-Type: application/json" \
            -H "Authorization: Bearer ${AUTH_TOKEN}" -H "X-Fangorn-Workspace: ${AUTH_WORKSPACE}" \
            --max-time 600 \
            -d "{
                \"id\": \"$id\",
                \"name\": \"$name\",
                \"endpoint\": \"$endpoint\",
                \"transport\": \"streamable-http\",
                \"introspect\": $introspect,
                \"heartbeat_enabled\": true,
                \"heartbeat_interval_seconds\": 60,
                \"metadata\": {\"global\": true, \"self_publishing\": $self_publishing, \"managed_by\": \"helm-chart\"}
                $tool_group_field
            }" 2>&1)

        http_code=$(echo "$response" | tail -1)
        response=$(echo "$response" | sed '$d')

        if [[ "$http_code" =~ ^2 ]]; then
            log_info "  ✓ Registered $name"
            return 0
        fi

        if [[ "$http_code" == "503" && "$attempt" -lt "$max_retries" ]]; then
            log_warn "  Registration returned 503 (introspect may have failed), retrying in ${retry_delay}s ($attempt/$max_retries)..."
            sleep "$retry_delay"
            continue
        fi

        log_error "  ✗ Failed to register $name (HTTP $http_code)"
        log_error "  Response: $response"
        return 1
    done
}

register_when_ready() {
    local gateway_url="$1"
    local xylem_url="$2"
    local id="$3"
    local name="$4"
    local endpoint="$5"
    local wait_timeout="$6"
    local tool_group="$7"
    local self_publishing="$8"

    if [[ -n "$gateway_url" ]]; then
        # Through the gateway the server itself is unreachable: there is no
        # /roots/* route unless roots.exposeDirectRoutes is set, and the
        # in-cluster endpoint does not resolve from here. Xylem's introspect is
        # the readiness probe instead — it answers 503 while the server is
        # unreachable, so retry it.
        REGISTER_RETRIES="$wait_timeout" REGISTER_RETRY_DELAY=5 \
            register_server "$xylem_url" "$id" "$name" "$endpoint" "true" "$tool_group" "$self_publishing"
        return
    fi

    if ! wait_for_mcp_server "$name" "$endpoint" "$wait_timeout"; then
        log_warn "Skipping $name - server not ready"
        return 1
    fi
    register_server "$xylem_url" "$id" "$name" "$endpoint" "true" "$tool_group" "$self_publishing"
}

register_xylem_workspace() {
    local xylem_url="$1"
    local xylem_endpoint="$2"

    log_info "Registering: Xylem Workspace (xylem-workspace)"
    log_info "  Endpoint: ${xylem_endpoint}/api/v1/datasets/mcp/"
    log_info "  Introspect: true (split MCP architecture)"

    # metadata.global=true keeps these built-in workspace tools (SearchDatasets,
    # ListWorkspaceDatasets, GetDatasetSchema, ...) un-scoped (workspace_id=None)
    # so they are invokable from ANY workspace — same reason as register_server
    # above. Per-result workspace isolation still applies at query time.
    local response
    response=$(curl -sf -X POST "${xylem_url}/api/v1/gateway/servers" \
        -H "Content-Type: application/json" \
        -H "Authorization: Bearer ${AUTH_TOKEN}" -H "X-Fangorn-Workspace: ${AUTH_WORKSPACE}" \
        --max-time 600 \
        -d '{
            "id": "xylem-workspace",
            "name": "Xylem Workspace",
            "endpoint": "'"${xylem_endpoint}"'/api/v1/datasets/mcp/",
            "transport": "streamable-http",
            "introspect": true,
            "heartbeat_enabled": true,
            "heartbeat_interval_seconds": 60,
            "metadata": {"global": true}
        }' 2>&1) && {
        log_info "  ✓ Registered Xylem Workspace (introspected built-in tools)"
        return 0
    } || {
        log_error "  ✗ Failed to register Xylem Workspace"
        log_error "  Response: $response"
        return 1
    }
}

detect_local_mode() {
    if [[ -z "${KUBERNETES_SERVICE_HOST:-}" ]]; then
        return 0  # Local mode
    fi
    return 1  # In-cluster mode
}

main() {
    log_info "=== Fangorn Server Registration ==="

    if ! load_config_from_configmap; then
        log_error "Cannot proceed without configuration"
        exit 1
    fi

    local xylem_url warden_url
    xylem_url=$(echo "$CONFIG_JSON" | jq -r '.xylemUrl')
    warden_url=$(echo "$CONFIG_JSON" | jq -r '.wardenUrl')

    local gateway_url="${FANGORN_GATEWAY_URL:-}"

    if [[ -z "$gateway_url" ]] && detect_local_mode; then
        gateway_url="http://localhost:3000"
        # The localhost fallback reaches whatever cluster is port-forwarded, so
        # it only proceeds against a local k3s (judged from the cluster).
        bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/require-local-k3s.sh" || exit 1
        log_info "Detected local mode, using gateway URL: ${gateway_url}"
    fi

    if [[ -n "$gateway_url" ]]; then
        xylem_url="${gateway_url}/xylem"
        warden_url="${gateway_url}/warden"
        log_info "Using gateway URL: ${gateway_url}"

        # Override Keycloak URL for local mode. Skipped when KEYCLOAK_URL is
        # set (externally managed Keycloak) — the in-cluster URL from the
        # ConfigMap is unreachable from outside, so local runs default to the
        # port-forwarded Keycloak.
        if [[ -z "${KEYCLOAK_URL:-}" ]] && \
           [[ "$(echo "$CONFIG_JSON" | jq -r '.authProvider')" == "keycloak" ]]; then
            CONFIG_JSON=$(echo "$CONFIG_JSON" | jq --arg url "http://localhost:8080" '.keycloak.url = $url')
            log_info "Overriding Keycloak URL for local mode: http://localhost:8080"
        fi
    fi

    if [[ -z "$warden_url" || "$warden_url" == "null" ]]; then
        log_error "No Warden URL: ConfigMap key 'wardenUrl' is missing or empty (set FANGORN_GATEWAY_URL to route through the gateway instead)"
        exit 1
    fi

    local auth_provider
    auth_provider=$(echo "$CONFIG_JSON" | jq -r '.authProvider')

    log_info "Xylem URL: ${xylem_url}"
    log_info "Auth provider: ${auth_provider}"

    if ! wait_for_xylem "$xylem_url"; then
        log_error "Cannot proceed without Xylem service"
        exit 1
    fi

    if ! get_auth_token; then
        log_error "Cannot proceed without authentication"
        exit 1
    fi

    if ! resolve_auth_workspace "$warden_url"; then
        log_error "Cannot proceed without a workspace to declare"
        exit 1
    fi

    local success_count=0
    local failure_count=0
    local unregistered_platform=()
    local unregistered_external=()

    local server_count
    server_count=$(echo "$SERVERS_JSON" | jq 'length')
    log_info "Found ${server_count} servers to register"

    while IFS= read -r server; do
        local id name endpoint wait_timeout tool_group
        id=$(echo "$server" | jq -r '.id')
        name=$(echo "$server" | jq -r '.name')
        endpoint=$(echo "$server" | jq -r '.endpoint')
        wait_timeout=$(echo "$server" | jq -r '.waitTimeout // 60')
        tool_group=$(echo "$server" | jq -r '.tool_group // empty')
        # A server that builds its tool set at runtime (roots-mlops-capabilities) needs
        # the non-admin refresh path; the chart declares which ones those are.
        self_publishing=$(echo "$server" | jq -r '.self_publishing // false')

        if register_when_ready "$gateway_url" "$xylem_url" "$id" "$name" "$endpoint" \
            "$wait_timeout" "$tool_group" "$self_publishing"; then
            success_count=$((success_count + 1))
        else
            failure_count=$((failure_count + 1))
            if [[ "$(echo "$server" | jq -r '.external // false')" == "true" ]]; then
                unregistered_external+=("$id")
            else
                unregistered_platform+=("$id")
            fi
        fi
    done < <(echo "$SERVERS_JSON" | jq -c '.[]')

    local xylem_internal_endpoint
    xylem_internal_endpoint=$(echo "$CONFIG_JSON" | jq -r '.xylemUrl' | sed 's|/xylem$||')

    local xylem_health_endpoint
    if [[ -n "$gateway_url" ]]; then
        xylem_health_endpoint="${gateway_url}/xylem/api/v1/datasets/mcp"
    else
        xylem_health_endpoint="${xylem_internal_endpoint}/api/v1/datasets/mcp"
    fi

    if wait_for_mcp_server "Xylem Workspace" "$xylem_health_endpoint" 30; then
        if register_xylem_workspace "$xylem_url" "${xylem_internal_endpoint}"; then
            success_count=$((success_count + 1))
        else
            failure_count=$((failure_count + 1))
            unregistered_platform+=("xylem-workspace")
        fi
    else
        log_warn "Skipping Xylem Workspace - server not ready"
        failure_count=$((failure_count + 1))
        unregistered_platform+=("xylem-workspace")
    fi

    # Reconcile: drop rows for servers that no longer exist in the chart. Done
    # AFTER registering so a transient health-check failure can never prune a
    # server that is merely slow to come up.
    prune_removed_servers "$xylem_url"

    echo ""
    log_info "=== Registration Summary ==="
    log_info "Successful: $success_count"
    if [[ "$failure_count" -gt 0 ]]; then
        log_warn "Failed: $failure_count"
    else
        log_info "Failed: $failure_count"
    fi

    echo ""
    log_info "Registered servers:"
    curl -sf "${xylem_url}/api/v1/gateway/servers" \
        -H "Authorization: Bearer ${AUTH_TOKEN}" -H "X-Fangorn-Workspace: ${AUTH_WORKSPACE}" | \
        jq -r '.items[] | " - \(.id)"' 2>/dev/null || log_warn "Could not list servers"

    if [[ "${#unregistered_external[@]}" -gt 0 ]]; then
        log_warn "External servers not registered (their public host may be unavailable): ${unregistered_external[*]}"
    fi
    if [[ "${#unregistered_platform[@]}" -gt 0 ]]; then
        log_error "Platform servers not registered: ${unregistered_platform[*]}"
        return 1
    fi

    log_info "Server registration complete"
}

main "$@"
