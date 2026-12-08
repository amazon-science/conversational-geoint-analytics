#!/bin/bash
# Roll a registered capability back to an earlier version.
#
# Calls POST /api/v1/capabilities/<name>/rollback on Entmoot, as a workspace
# owner, then polls the execution it returns until the rollback ends. The
# rollback redeploys the earlier version's exact model (and its predictor code,
# verified against the recorded digest), evaluates it on that version's
# holdout and publishes it as a new version.
#
# Usage:
#   make capability-rollback NAME=weather TO=1 REASON="v2 misclassifies storms"
#
# Environment Variables:
#   NAME, TO, REASON       - Capability, version to restore, and why (required)
#   WORKSPACE_ID           - Workspace holding the capability (default: the
#                            caller's personal workspace)
#   POLL_TIMEOUT           - Seconds to wait for the rollback (default: 900)
#   POLL_INTERVAL          - Seconds between status checks (default: 5)
#   FANGORN_GATEWAY_URL    - Override gateway URL (default locally:
#                            http://localhost:3000)
#   KEYCLOAK_URL, KEYCLOAK_REALM, KEYCLOAK_CLIENT_ID, KEYCLOAK_CLIENT_SECRET,
#   KEYCLOAK_USERNAME, KEYCLOAK_PASSWORD - as for configure-llm-policy.sh
#   MAX_RETRIES, RETRY_INTERVAL          - Entmoot health wait

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log_info() { echo -e "${GREEN}[INFO]${NC} $1"; }
log_warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1" >&2; }

# shellcheck source=_admin-lib.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_admin-lib.sh"

AUTH_TOKEN=""
CONFIG_JSON=""

# Prints the execution id of the queued rollback.
request_rollback() {
    local entmoot_url="$1"
    local workspace_id="$2"

    local payload
    payload=$(jq -nc --argjson to "$TO" --arg reason "$REASON" \
        '{to_version: $to, reason: $reason}')

    local body_file http_code response
    body_file=$(mktemp)
    http_code=$(curl -s -o "$body_file" -w '%{http_code}' \
        -X POST "${entmoot_url}/api/v1/capabilities/${NAME}/rollback" \
        -H "Content-Type: application/json" \
        -H "Authorization: Bearer ${AUTH_TOKEN}" \
        -H "X-Fangorn-Workspace: ${workspace_id}" \
        -d "$payload") || {
        rm -f "$body_file"
        log_error "Failed to reach the rollback API"
        return 1
    }
    response=$(cat "$body_file")
    rm -f "$body_file"

    if [[ "$http_code" != "202" ]]; then
        log_error "Rollback refused (HTTP ${http_code}): $(echo "$response" | jq -r '.detail // .' 2>/dev/null || echo "$response")"
        return 1
    fi
    echo "$response" | jq -r '.execution_id'
}

# Polls the execution until it ends; prints its result, fails with its error.
wait_for_rollback() {
    local entmoot_url="$1"
    local workspace_id="$2"
    local execution_id="$3"

    local deadline=$((SECONDS + ${POLL_TIMEOUT:-900}))
    local state status
    while ((SECONDS < deadline)); do
        state=$(curl -sf "${entmoot_url}/api/v1/executions/${execution_id}/status" \
            -H "Authorization: Bearer ${AUTH_TOKEN}" \
            -H "X-Fangorn-Workspace: ${workspace_id}" 2>/dev/null) || state=""
        status=$(echo "$state" | jq -r '.status // empty' 2>/dev/null || true)
        case "$status" in
            completed)
                log_info "Rollback completed in $(echo "$state" | jq -r '.duration_ms')ms"
                echo "$state" | jq -r '.output_summary' | jq .
                return 0
                ;;
            failed | cancelled)
                log_error "Rollback ${status}: $(echo "$state" | jq -r '.error // "no error recorded"')"
                return 1
                ;;
            "")
                log_warn "Could not read the rollback's status; retrying"
                ;;
            *)
                log_info "Rollback ${status}..."
                ;;
        esac
        sleep "${POLL_INTERVAL:-5}"
    done
    log_error "Rollback ${execution_id} did not finish within ${POLL_TIMEOUT:-900}s; poll GET /api/v1/executions/${execution_id}/status"
    return 1
}

main() {
    if [[ -z "${NAME:-}" || -z "${TO:-}" || -z "${REASON:-}" ]]; then
        log_error 'Usage: make capability-rollback NAME=<capability> TO=<version> REASON="<why>"'
        exit 1
    fi
    if [[ ! "$TO" =~ ^[1-9][0-9]*$ ]]; then
        log_error "TO must be a version number, not '${TO}'"
        exit 1
    fi
    if [[ ! "$NAME" =~ ^[A-Za-z0-9_-]+$ ]]; then
        log_error "NAME must be a capability name (letters, digits, '_' and '-')"
        exit 1
    fi

    if ! load_config; then
        exit 1
    fi

    local gateway_url="${FANGORN_GATEWAY_URL:-}"
    if [[ -z "$gateway_url" ]] && [[ -z "${KUBERNETES_SERVICE_HOST:-}" ]]; then
        gateway_url="http://localhost:3000"
    fi
    local entmoot_url warden_url
    if [[ -n "$gateway_url" ]]; then
        entmoot_url="${gateway_url}/entmoot"
        warden_url="${gateway_url}/warden"
        if [[ -z "${KEYCLOAK_URL:-}" ]] && \
           [[ "$(echo "$CONFIG_JSON" | jq -r '.authProvider')" == "keycloak" ]]; then
            CONFIG_JSON=$(echo "$CONFIG_JSON" | jq --arg url "http://localhost:8080" '.keycloak.url = $url')
        fi
    else
        entmoot_url="http://fangorn-entmoot:8020"
        warden_url="http://fangorn-warden:8010"
    fi

    wait_for_health Entmoot "$entmoot_url" "${MAX_RETRIES:-60}" "${RETRY_INTERVAL:-5}" || exit 1
    get_auth_token || exit 1

    local workspace_id="${WORKSPACE_ID:-}"
    if [[ -z "$workspace_id" ]]; then
        workspace_id=$(resolve_workspace_id "$warden_url") || exit 1
    fi
    log_info "Rolling ${NAME} back to version ${TO} in workspace ${workspace_id}"

    local execution_id
    execution_id=$(request_rollback "$entmoot_url" "$workspace_id") || exit 1
    log_info "Rollback queued as execution ${execution_id}"

    wait_for_rollback "$entmoot_url" "$workspace_id" "$execution_id" || exit 1
}

main "$@"
