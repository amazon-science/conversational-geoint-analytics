#!/usr/bin/env bash
# Shared helpers for the admin-API scripts: the Cognito client-secret lookup,
# the bounded health wait, and the token and workspace an admin call is made
# with.
#
# Sourced by register-datasets.sh, configure-llm-policy.sh and
# capability-rollback.sh, which always run from a checkout. register-servers.sh
# is mounted into its Job as a single-file ConfigMap, so it cannot source this
# and carries a copy of the first two functions, kept identical by
# tests/test_admin_lib.py.
#
# The caller defines log_info / log_warn / log_error.
#
# Provides:
#   load_config
#       Sets CONFIG_JSON from the fangorn-server-registry ConfigMap.
#   get_auth_token
#       Sets AUTH_TOKEN for the auth provider CONFIG_JSON names: a Keycloak
#       password grant, or a Cognito client-credentials grant.
#   resolve_workspace_id <warden-url>
#       Prints the caller's personal workspace id (provisioned on first call).
#   resolve_cognito_client_secret <client-id>
#       Sets RESOLVED_CLIENT_SECRET from, in order: $COGNITO_CLIENT_SECRET, the
#       secret ${COGNITO_SECRET_NAME:-fangorn-cognito-credentials}/client-secret,
#       the ESO-managed fangorn-auth-secrets/COGNITO_MACHINE_CLIENT_SECRET, and
#       describe-user-pool-client (when $COGNITO_USER_POOL_ID is set). Returns 1,
#       naming every source tried, when none has it.
#   wait_for_health <name> <url> <max-retries> <retry-interval>
#       Polls <url>/health until it answers 200. Each probe is bounded to 10 s;
#       a DNS failure (curl exit 6) stops the wait at once.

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

load_config() {
    local namespace="${NAMESPACE:-fangorn-platform}"
    local configmap_name="${CONFIGMAP_NAME:-fangorn-server-registry}"

    if ! command -v kubectl &> /dev/null; then
        log_error "kubectl not found - cannot read ConfigMap"
        return 1
    fi

    CONFIG_JSON=$(kubectl get configmap "$configmap_name" -n "$namespace" \
        -o jsonpath='{.data.config\.json}' 2>/dev/null) || {
        log_error "Failed to read config.json from ConfigMap"
        return 1
    }
}

# Authentication — same pattern as register-servers.sh / register-datasets.sh.
get_auth_token() {
    local auth_provider
    auth_provider=$(echo "$CONFIG_JSON" | jq -r '.authProvider')

    case "$auth_provider" in
        keycloak)
            local keycloak_url keycloak_realm keycloak_client_id
            keycloak_url="${KEYCLOAK_URL:-$(echo "$CONFIG_JSON" | jq -r '.keycloak.url')}"
            keycloak_realm="${KEYCLOAK_REALM:-$(echo "$CONFIG_JSON" | jq -r '.keycloak.realm')}"
            keycloak_client_id="${KEYCLOAK_CLIENT_ID:-$(echo "$CONFIG_JSON" | jq -r '.keycloak.clientId')}"

            local client_secret="${KEYCLOAK_CLIENT_SECRET:-fangorn-api-secret}"
            local username="${KEYCLOAK_USERNAME:-admin}"
            local password="${KEYCLOAK_PASSWORD:-admin}"

            log_info "Getting token from Keycloak (${keycloak_url})..."

            local token_url="${keycloak_url}/realms/${keycloak_realm}/protocol/openid-connect/token"
            local response
            response=$(curl -sf -X POST "$token_url" \
                -H "Content-Type: application/x-www-form-urlencoded" \
                -d "grant_type=password" \
                -d "client_id=${keycloak_client_id}" \
                -d "client_secret=${client_secret}" \
                -d "username=${username}" \
                -d "password=${password}" 2>&1) || {
                log_error "Failed to get auth token"
                return 1
            }

            AUTH_TOKEN=$(echo "$response" | grep -o '"access_token":"[^"]*"' | sed 's/"access_token":"//;s/"$//')
            ;;
        cognito)
            local cognito_domain cognito_client_id
            cognito_domain=$(echo "$CONFIG_JSON" | jq -r '.cognito.domain' | sed 's|^https://||')
            cognito_client_id=$(echo "$CONFIG_JSON" | jq -r '.cognito.machineClientId // .cognito.clientId')

            resolve_cognito_client_secret "$cognito_client_id" || return 1
            local client_secret="$RESOLVED_CLIENT_SECRET"

            local response
            response=$(curl -sf -X POST "https://${cognito_domain}/oauth2/token" \
                -H "Content-Type: application/x-www-form-urlencoded" \
                -d "grant_type=client_credentials" \
                -d "client_id=${cognito_client_id}" \
                -d "client_secret=${client_secret}" \
                -d "scope=fangorn-api/admin" 2>&1) || {
                log_error "Failed to get Cognito token"
                return 1
            }

            AUTH_TOKEN=$(echo "$response" | grep -o '"access_token":"[^"]*"' | sed 's/"access_token":"//;s/"$//')
            ;;
        *)
            log_error "Unknown auth provider: $auth_provider"
            return 1
            ;;
    esac

    if [[ -z "$AUTH_TOKEN" ]]; then
        log_error "Failed to extract access_token"
        return 1
    fi

    log_info "Successfully obtained auth token"
}

# The admin routes sit behind Warden's AuthMiddleware, which refuses an identity
# token that names no workspace. The platform-admin gate is a role check,
# orthogonal to workspace scope, so the caller's own personal workspace (stable,
# provisioned on first call) is declared.
resolve_workspace_id() {
    local warden_url="$1"

    local response
    response=$(curl -sf -X POST "${warden_url}/api/v1/workspaces/personal" \
        -H "Authorization: Bearer ${AUTH_TOKEN}" 2>&1) || {
        log_error "Failed to resolve personal workspace"
        return 1
    }

    local ws_id
    ws_id=$(echo "$response" | jq -r '.workspace.id // empty')
    if [[ -z "$ws_id" ]]; then
        log_error "No workspace ID in response"
        return 1
    fi
    echo "$ws_id"
}
