#!/bin/bash
# Dataset Registration Script for Fangorn
#
# Registers pre-existing S3 datasets in existing workspaces. It never creates
# a workspace: a workspace's data is readable only by its members, so the
# caller names the workspace each dataset belongs to.
#
# Datasets come from DATASETS_FILE, a JSON array of entries:
#   [{"workspace_id": "ws-...", "datasets": [{"dataset_id": ..., ...}]}]
# With no DATASETS_FILE there is nothing to register and the script exits 0.
# The fangorn-server-registry ConfigMap supplies only auth config and the S3
# bucket.
#
# Usage:
#   DATASETS_FILE=./my-datasets.json ./register-datasets.sh
#
#   # Retarget every entry at one workspace:
#   WORKSPACE_ID=ws-abc DATASETS_FILE=./my-datasets.json ./register-datasets.sh
#
# Environment Variables:
#   DATASETS_FILE           - Path to dataset definitions (JSON)
#   WORKSPACE_ID            - Register everything into this workspace ID,
#                             overriding each entry's workspace_id. An entry
#                             with neither is an error.
#   FANGORN_GATEWAY_URL     - Override gateway URL
#   KEYCLOAK_URL            - Override Keycloak URL from config. Also disables
#                             the local-mode localhost:8080 rewrite — required
#                             for externally managed Keycloak.
#   KEYCLOAK_REALM          - Override Keycloak realm from config
#   KEYCLOAK_CLIENT_ID      - Override Keycloak client ID from config (fangorn-api)
#   KEYCLOAK_CLIENT_SECRET  - Keycloak client secret (default: fangorn-api-secret)
#   KEYCLOAK_USERNAME       - Admin user (default: admin)
#   KEYCLOAK_PASSWORD       - Admin password (default: admin)
#   COGNITO_CLIENT_SECRET   - Cognito machine-client secret. Falls back to the
#                             fangorn-auth-secrets Secret, then to
#                             describe-user-pool-client (needs COGNITO_USER_POOL_ID)
#   COGNITO_SECRET_NAME     - Legacy K8s secret name (default: fangorn-cognito-credentials)
#   MAX_RETRIES             - Max retries for health checks (default: 15)
#   RETRY_INTERVAL          - Seconds between retries (default: 2)

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log_info() { echo -e "${GREEN}[INFO]${NC} $1"; }
log_warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1"; }

# shellcheck source=_admin-lib.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/_admin-lib.sh"

AUTH_TOKEN=""
CONFIG_JSON=""
DATASETS_JSON=""
S3_BUCKET=""
TMPFILE=$(mktemp)
trap 'rm -f "$TMPFILE"' EXIT

load_config() {
    local namespace="${NAMESPACE:-fangorn-platform}"
    local configmap_name="${CONFIGMAP_NAME:-fangorn-server-registry}"

    # Always need config.json for auth + S3 bucket
    if ! command -v kubectl &> /dev/null; then
        log_error "kubectl not found - cannot read ConfigMap"
        return 1
    fi

    CONFIG_JSON=$(kubectl get configmap "$configmap_name" -n "$namespace" \
        -o jsonpath='{.data.config\.json}' 2>/dev/null) || {
        log_error "Failed to read config.json from ConfigMap"
        return 1
    }

    S3_BUCKET=$(echo "$CONFIG_JSON" | jq -r '.s3Bucket // empty')
    if [[ -z "$S3_BUCKET" ]]; then
        log_error "s3Bucket not found in config.json"
        return 1
    fi

    log_info "S3 bucket: ${S3_BUCKET}"

    DATASETS_JSON="[]"
    if [[ -n "${DATASETS_FILE:-}" ]]; then
        if [[ -f "$DATASETS_FILE" ]]; then
            DATASETS_JSON=$(cat "$DATASETS_FILE")
        else
            log_error "DATASETS_FILE not found: ${DATASETS_FILE}"
            return 1
        fi
    fi
    log_info "Total: $(echo "$DATASETS_JSON" | jq 'length') workspace entries"
}

# Authentication — same pattern as register-servers.sh.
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

wait_for_xylem() {
    wait_for_health Xylem "$1" "${MAX_RETRIES:-15}" "${RETRY_INTERVAL:-2}"
}

register_dataset() {
    local xylem_url="$1"
    local workspace_id="$2"
    local dataset_json="$3"

    local dataset_id source ds_structure title description location
    dataset_id=$(echo "$dataset_json" | jq -r '.dataset_id')
    source=$(echo "$dataset_json" | jq -r '.source')
    ds_structure=$(echo "$dataset_json" | jq -r '.structure // "structured"')
    title=$(echo "$dataset_json" | jq -r '.title // empty')
    description=$(echo "$dataset_json" | jq -r '.description // empty')

    # Resolve location: explicit URI takes precedence, otherwise derive from pathPrefix
    location=$(echo "$dataset_json" | jq -r '.location // empty')
    if [[ -z "$location" ]]; then
        local path_prefix
        path_prefix=$(echo "$dataset_json" | jq -r '.pathPrefix // empty')
        if [[ -z "$path_prefix" ]]; then
            log_error "    ✗ '${dataset_id}' — requires pathPrefix or location"
            return 1
        fi

        # Build hive-aware glob from partition_keys if present, otherwise
        # fall back to recursive glob. Hive-aware globs enable the query
        # engine's _narrow_hive_glob() to scope S3 listings from WHERE
        # predicates, avoiding full scans on partitioned datasets.
        local partition_keys
        partition_keys=$(echo "$dataset_json" | jq -r '.partition_keys // empty')
        if [[ -n "$partition_keys" && "$partition_keys" != "null" ]]; then
            local hive_segments=""
            while IFS= read -r key; do
                hive_segments="${hive_segments}/${key}=*"
            done < <(echo "$dataset_json" | jq -r '.partition_keys[]')
            location="s3://${S3_BUCKET}/${workspace_id}/${path_prefix}${hive_segments}/*.parquet"
        else
            location="s3://${S3_BUCKET}/${workspace_id}/${path_prefix}/**/*.parquet"
        fi
    fi

    local fill_pattern table_format
    fill_pattern=$(echo "$dataset_json" | jq -r '.fill_pattern // "snapshot"')
    table_format=$(echo "$dataset_json" | jq -r '.table_format // "parquet"')

    local payload
    payload=$(jq -n \
        --arg id "$dataset_id" \
        --arg source "$source" \
        --arg structure "$ds_structure" \
        --arg location "$location" \
        --arg fp "$fill_pattern" \
        --arg tf "$table_format" \
        '{dataset_id: $id, source: $source, structure: $structure, location: $location, fill_pattern: $fp, table_format: $tf}')

    if [[ -n "$title" ]]; then
        payload=$(echo "$payload" | jq --arg t "$title" '. + {title: $t}')
    fi
    if [[ -n "$description" ]]; then
        payload=$(echo "$payload" | jq --arg d "$description" '. + {description: $d}')
    fi

    # Rich metadata passthrough — the API accepts the full WorkspaceObject shape.
    local has_dimensions has_columns has_annotations
    has_dimensions=$(echo "$dataset_json" | jq 'has("dimensions")')
    has_columns=$(echo "$dataset_json" | jq 'has("columns")')
    has_annotations=$(echo "$dataset_json" | jq 'has("annotations")')

    if [[ "$has_dimensions" == "true" ]]; then
        payload=$(echo "$payload" "$dataset_json" | jq -s '.[0] + {dimensions: .[1].dimensions}')
    fi
    if [[ "$has_columns" == "true" ]]; then
        payload=$(echo "$payload" "$dataset_json" | jq -s '.[0] + {columns: .[1].columns}')
    fi
    if [[ "$has_annotations" == "true" ]]; then
        payload=$(echo "$payload" "$dataset_json" | jq -s '.[0] + {annotations: .[1].annotations}')
    fi

    # Flat spatial fields (backwards compat — used when dimensions is absent)
    if [[ "$has_dimensions" != "true" ]]; then
        local latitude_column longitude_column
        latitude_column=$(echo "$dataset_json" | jq -r '.latitude_column // empty')
        longitude_column=$(echo "$dataset_json" | jq -r '.longitude_column // empty')
        if [[ -n "$latitude_column" ]]; then
            payload=$(echo "$payload" | jq --arg lc "$latitude_column" '. + {latitude_column: $lc}')
        fi
        if [[ -n "$longitude_column" ]]; then
            payload=$(echo "$payload" | jq --arg lc "$longitude_column" '. + {longitude_column: $lc}')
        fi
    fi

    local response http_code
    http_code=$(curl -s -o "$TMPFILE" -w "%{http_code}" \
        -X POST "${xylem_url}/api/v1/datasets/register" \
        -H "Content-Type: application/json" \
        -H "Authorization: Bearer ${AUTH_TOKEN}" \
        -H "X-Fangorn-Workspace: ${workspace_id}" \
        -d "$payload" 2>/dev/null)

    response=$(cat "$TMPFILE" 2>/dev/null || echo "")

    case "$http_code" in
        201)
            log_info "    ✓ Registered '${dataset_id}' -> ${location}"
            return 0
            ;;
        200)
            log_info "    ✓ Updated '${dataset_id}' -> ${location}"
            return 0
            ;;
        *)
            log_error "    ✗ Failed to register '${dataset_id}' (HTTP ${http_code})"
            log_error "      ${response}"
            return 1
            ;;
    esac
}

main() {
    log_info "=== Fangorn Dataset Registration ==="

    if ! load_config; then
        log_error "Cannot proceed without configuration"
        exit 1
    fi

    local entry_count
    entry_count=$(echo "$DATASETS_JSON" | jq 'length')

    if [[ "$entry_count" -eq 0 ]]; then
        log_info "No datasets defined — nothing to register"
        exit 0
    fi

    local gateway_url="${FANGORN_GATEWAY_URL:-}"

    if [[ -z "$gateway_url" ]] && [[ -z "${KUBERNETES_SERVICE_HOST:-}" ]]; then
        gateway_url="http://localhost:3000"
        # The localhost fallback reaches whatever cluster is port-forwarded, so
        # it only proceeds against a local k3s (judged from the cluster).
        bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/require-local-k3s.sh" || exit 1
        log_info "Detected local mode, using gateway: ${gateway_url}"
    fi

    local xylem_url
    if [[ -n "$gateway_url" ]]; then
        xylem_url="${gateway_url}/xylem"

        # Override Keycloak URL for local mode. Skipped when KEYCLOAK_URL is
        # set (externally managed Keycloak).
        if [[ -z "${KEYCLOAK_URL:-}" ]] && \
           [[ "$(echo "$CONFIG_JSON" | jq -r '.authProvider')" == "keycloak" ]]; then
            CONFIG_JSON=$(echo "$CONFIG_JSON" | jq --arg url "http://localhost:8080" '.keycloak.url = $url')
        fi
    else
        xylem_url="http://fangorn-xylem:8000"
    fi

    log_info "Xylem: ${xylem_url}"

    if ! wait_for_xylem "$xylem_url"; then
        log_error "Cannot proceed without Xylem"
        exit 1
    fi

    if ! get_auth_token; then
        log_error "Cannot proceed without authentication"
        exit 1
    fi

    local ds_success=0
    local ds_fail=0
    local ds_skip=0

    while IFS= read -r entry; do
        local workspace_id
        # WORKSPACE_ID overrides the file, so a shared definition can be
        # retargeted without editing it.
        workspace_id="${WORKSPACE_ID:-$(echo "$entry" | jq -r '.workspace_id // empty')}"
        if [[ -z "$workspace_id" ]]; then
            # A dataset must name the existing workspace whose members may read
            # it; workspaces are never resolved or created by name.
            log_error "  Skipping — entry has no workspace_id (set WORKSPACE_ID)"
            ds_skip=$((ds_skip + 1))
            continue
        fi
        log_info "Processing workspace: ${workspace_id}"

        while IFS= read -r dataset; do
            if register_dataset "$xylem_url" "$workspace_id" "$dataset"; then
                ds_success=$((ds_success + 1))
            else
                ds_fail=$((ds_fail + 1))
            fi
        done < <(echo "$entry" | jq -c '.datasets[]')

    done < <(echo "$DATASETS_JSON" | jq -c '.[]')

    echo ""
    log_info "=== Dataset Registration Summary ==="
    log_info "Registered: ${ds_success}"
    if [[ "$ds_skip" -gt 0 ]]; then
        log_warn "Skipped: ${ds_skip}"
    fi
    if [[ "$ds_fail" -gt 0 ]]; then
        log_warn "Failed: ${ds_fail}"
    fi
    if [[ "$ds_fail" -gt 0 || "$ds_skip" -gt 0 ]]; then
        exit 1
    fi

    log_info "Done"
}

main "$@"
