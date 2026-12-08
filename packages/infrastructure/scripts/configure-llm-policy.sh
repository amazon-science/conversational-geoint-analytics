#!/bin/bash
# Platform LLM Policy Bootstrap Script for Fangorn
#
# Configures the platform LLM routing policy through the same admin API a
# platform administrator uses (PUT /admin/llm/settings), then triggers model
# discovery (POST /admin/llm/models/refresh). A fresh install stores no policy
# (revision 0) until this script or an admin configures one.
#
# Idempotent: an already-configured policy (revision > 0) is left untouched
# unless FORCE=true, so re-running deployments never clobbers an admin's
# configuration. Discovery is triggered either way — it is a cache refresh,
# not policy state.
#
# Requires a workspace context for the admin routes: declares the caller's
# personal workspace, provisioned via POST /api/v1/workspaces/personal.
#
# Usage:
#   # Standard (reads auth config from ConfigMap):
#   ./configure-llm-policy.sh
#
#   # Local development (with port-forward):
#   FANGORN_GATEWAY_URL=http://localhost:3000 ./configure-llm-policy.sh
#
#   # Custom primary model:
#   FANGORN_LLM_PRIMARY_MODEL_ID=us.anthropic.claude-opus-4-5 ./configure-llm-policy.sh
#
# Environment Variables:
#   FANGORN_LLM_PRIMARY_MODEL_ID - Primary model ID (default: us.anthropic.claude-sonnet-5-5)
#   FANGORN_LLM_PROVIDER         - Provider enum value (default: bedrock_runtime)
#   FANGORN_LLM_REGION           - Model region. For FANGORN_LLM_PROVIDER=openai_compatible
#                                  defaults to the openai-compatible sentinel; otherwise
#                                  falls back to AWS_REGION / AWS_DEFAULT_REGION
#                                  (required — no default region)
#   FANGORN_LLM_CRIS_GEO         - CRIS geography prefix to allow (default: us) —
#                                  matches model-id prefixes like us./eu./apac.;
#                                  changing it after first write requires FORCE=true
#   FORCE                        - Overwrite an existing policy (default: false)
#   SKIP_DISCOVERY               - Skip the discovery trigger (default: false)
#   SKIP_VERIFY                  - Skip primary-model verification (default: false;
#                                  defaults true in local mode). Also implied by
#                                  SKIP_DISCOVERY (nothing to promote against
#                                  without a catalog).
#   VERIFY_TIMEOUT               - Seconds to wait for discovery to finish before
#                                  probing the primary (default: 180)
#   VERIFY_PROBE_ATTEMPTS        - Re-probe attempts to promote the primary to
#                                  selectable before failing (default: 3)
#   FANGORN_GATEWAY_URL          - Override gateway URL
#   KEYCLOAK_URL                 - Override Keycloak URL from config. Also disables
#                                  the local-mode localhost:8080 rewrite — required
#                                  for externally managed Keycloak.
#   KEYCLOAK_REALM               - Override Keycloak realm from config
#   KEYCLOAK_CLIENT_ID           - Override Keycloak client ID from config (fangorn-api)
#   KEYCLOAK_CLIENT_SECRET       - Keycloak client secret (default: fangorn-api-secret)
#   KEYCLOAK_USERNAME            - Admin user (default: admin)
#   KEYCLOAK_PASSWORD            - Admin password (default: admin)
#   MAX_RETRIES                  - Max retries for health checks (default: 60)
#   RETRY_INTERVAL               - Seconds between retries (default: 5)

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

wait_for_entmoot() {
    wait_for_health Entmoot "$1" "${MAX_RETRIES:-60}" "${RETRY_INTERVAL:-5}"
}

configure_policy() {
    local entmoot_url="$1"
    local workspace_id="$2"

    local model_id="${FANGORN_LLM_PRIMARY_MODEL_ID:-us.anthropic.claude-sonnet-5-5}"
    local provider="${FANGORN_LLM_PROVIDER:-bedrock_runtime}"
    local region="$LLM_REGION"
    local cris_geo="${FANGORN_LLM_CRIS_GEO:-us}"
    local force="${FORCE:-false}"

    local current
    current=$(curl -sf "${entmoot_url}/api/v1/admin/llm/settings" \
        -H "Authorization: Bearer ${AUTH_TOKEN}" \
        -H "X-Fangorn-Workspace: ${workspace_id}" 2>&1) || {
        log_error "Failed to read current LLM settings"
        return 1
    }

    local revision
    revision=$(echo "$current" | jq -r '.revision')

    if [[ ! "$revision" =~ ^[0-9]+$ ]]; then
        log_error "Unexpected LLM settings response (revision: ${revision})"
        log_error "Response: $current"
        return 1
    fi

    if [[ "$revision" != "0" && "$force" != "true" ]]; then
        log_info "Policy already configured (revision ${revision}); leaving it untouched"
        log_info "  primary: $(echo "$current" | jq -r '.primary.model_id // "none"')"
        return 0
    fi

    log_info "Storing platform LLM policy:"
    log_info "  primary:  ${model_id} (${provider}, ${region})"
    log_info "  policy:   deny by default; allow ${cris_geo} CRIS (${cris_geo}.*), deny global CRIS (global.*)"

    # Deny-by-default governance, first-match-wins:
    #   1. allow the exact primary, so the policy never rejects its own route;
    #   2. deny global cross-region inference profiles (global.*);
    #   3. allow cross-region profiles in the declared geography.
    # Matched by model-id prefix, not region/scope/geography: a bare primary
    # ref carries no geography, so pinning either would deny its own route.
    local payload
    payload=$(jq -n \
        --argjson rev "$revision" \
        --arg model_id "$model_id" \
        --arg provider "$provider" \
        --arg region "$region" \
        --arg cris_geo "$cris_geo" \
        '{
            expected_revision: $rev,
            primary: {provider: $provider, model_id: $model_id, region: $region},
            fallbacks: [],
            model_policy: {
                default_action: "deny",
                rules: [
                    {model_id_pattern: $model_id, provider: $provider, action: "allow"},
                    {model_id_pattern: "global.*", action: "deny"},
                    {model_id_pattern: ($cris_geo + ".*"), action: "allow"}
                ]
            }
        }')

    local response http_code body_file
    body_file=$(mktemp)
    http_code=$(curl -s -o "$body_file" -w '%{http_code}' \
        -X PUT "${entmoot_url}/api/v1/admin/llm/settings" \
        -H "Content-Type: application/json" \
        -H "Authorization: Bearer ${AUTH_TOKEN}" \
        -H "X-Fangorn-Workspace: ${workspace_id}" \
        -d "$payload") || {
        rm -f "$body_file"
        log_error "Failed to reach the LLM settings API"
        return 1
    }
    response=$(cat "$body_file")
    rm -f "$body_file"

    if [[ "$http_code" == "409" ]]; then
        # Another deploy or an admin stored a policy between our read and
        # write. The desired end state exists; a bootstrap must not clobber
        # it or fail on it.
        log_info "Policy was configured concurrently (409); leaving it untouched"
        return 0
    fi
    if [[ "$http_code" != "200" ]]; then
        log_error "Failed to store LLM policy (HTTP ${http_code})"
        log_error "Response: $response"
        return 1
    fi

    log_info "Stored policy at revision $(echo "$response" | jq -r '.revision')"
}

trigger_discovery() {
    local entmoot_url="$1"
    local workspace_id="$2"

    if [[ "${SKIP_DISCOVERY:-false}" == "true" ]]; then
        log_info "SKIP_DISCOVERY=true — not triggering model discovery"
        return 0
    fi

    local response
    response=$(curl -sf -X POST "${entmoot_url}/api/v1/admin/llm/models/refresh" \
        -H "Authorization: Bearer ${AUTH_TOKEN}" \
        -H "X-Fangorn-Workspace: ${workspace_id}" 2>&1) || {
        # Discovery is a cache refresh, not policy state — never fail the
        # bootstrap on it. A later admin trigger or restart recovers.
        log_warn "Failed to trigger model discovery (non-fatal): $response"
        return 0
    }

    log_info "Model discovery triggered (runs in the background; poll GET /admin/llm/models/refresh)"
}

# Verify the primary is actually routable: invocable + tool-capable AND
# selectable in the catalog. Submission drops unselectable refs (503), so a
# stored policy with no selectable primary would only fail on first execution.
verify_primary() {
    local entmoot_url="$1"
    local workspace_id="$2"

    if [[ "${SKIP_VERIFY:-false}" == "true" ]]; then
        log_info "SKIP_VERIFY=true — not verifying the primary model"
        return 0
    fi
    if [[ "${SKIP_DISCOVERY:-false}" == "true" ]]; then
        log_info "SKIP_DISCOVERY=true — skipping primary verification (no catalog to promote against)"
        return 0
    fi

    local auth="Authorization: Bearer ${AUTH_TOKEN}"
    local ws="X-Fangorn-Workspace: ${workspace_id}"

    local interval="${RETRY_INTERVAL:-5}"

    # Wait for the discovery refresh we just triggered, so the primary has a
    # catalog entry a passing probe can promote.
    local deadline=$((SECONDS + ${VERIFY_TIMEOUT:-180}))
    local discovery_done=false
    while ((SECONDS < deadline)); do
        local status running
        status=$(curl -sf "${entmoot_url}/api/v1/admin/llm/models/refresh" \
            -H "$auth" -H "$ws" 2>/dev/null) || status=""
        running=$(echo "$status" | jq -r '.running // empty' 2>/dev/null)
        if [[ "$running" == "false" ]]; then
            discovery_done=true
            break
        fi
        sleep "$interval"
    done
    if [[ "$discovery_done" != "true" ]]; then
        log_warn "Discovery did not report complete within ${VERIFY_TIMEOUT:-180}s; probing anyway (the primary may not be in the catalog yet)"
    fi

    # Verify whatever primary the stored policy actually carries (covers the
    # idempotent "policy already configured" path too).
    local settings primary primary_id
    settings=$(curl -sf "${entmoot_url}/api/v1/admin/llm/settings" \
        -H "$auth" -H "$ws" 2>&1) || {
        log_error "Failed to read LLM settings for verification"
        return 1
    }
    primary=$(echo "$settings" | jq -c '.primary // empty')
    if [[ -z "$primary" || "$primary" == "null" ]]; then
        log_error "Stored policy has no primary model; nothing to verify"
        return 1
    fi
    primary_id=$(echo "$primary" | jq -r '.model_id')

    # Probe the primary and confirm it is selectable. Re-probe (not just re-read)
    # on a miss: the catalog is Postgres-backed, so there is no stale read to
    # ride out — a missing entry is a cross-replica lost write, where a discovery
    # refresh saved over the verify mark (_refresh_lock is a per-process
    # asyncio.Lock, so it does not serialize across replicas). Only a fresh probe
    # re-applies the mark; a re-read never recovers it. If the primary still is
    # not selectable after re-probes, that is not a race and the deploy must fail
    # — routing binds the primary and would 503 on every execution.
    #
    # A passing probe reporting verification_persisted=false is a different case:
    # the server wrote no mark, because a discovery refresh still held the catalog
    # lock past the probe's bound (or the primary is not in the catalog yet). That
    # is neither a clobber nor a verdict, so it does not spend a re-probe attempt:
    # wait for discovery to finish, then probe again, up to VERIFY_TIMEOUT.
    local attempts="${VERIFY_PROBE_ATTEMPTS:-3}"
    local attempt=1 result selectable persisted
    local defer_deadline=$((SECONDS + ${VERIFY_TIMEOUT:-180}))
    while ((attempt <= attempts)); do
        log_info "Verifying primary is invocable + tool-capable (attempt ${attempt}/${attempts}): ${primary_id}"
        result=$(curl -sf -X POST "${entmoot_url}/api/v1/admin/llm/models/test" \
            -H "Content-Type: application/json" -H "$auth" -H "$ws" \
            -d "$primary" 2>&1) || {
            log_error "Failed to reach the model-test API"
            return 1
        }
        if [[ "$(echo "$result" | jq -r '.success')" != "true" ]]; then
            log_error "Primary ${primary_id} failed verification: $(echo "$result" | jq -r '.error // "unknown"')"
            return 1
        fi
        # Not `// empty`: jq's alternative operator treats false as absent.
        persisted=$(echo "$result" | jq -r '.verification_persisted')
        if [[ "$persisted" == "false" ]]; then
            if ((SECONDS >= defer_deadline)); then
                log_error "Primary ${primary_id} probes OK but its verify mark was never persisted within ${VERIFY_TIMEOUT:-180}s — the server deferred every write (a discovery refresh still holding the catalog lock, or the primary absent from the discovery catalog). Routing binds the primary and will fail closed; refusing the deploy."
                return 1
            fi
            log_warn "Verify mark for ${primary_id} deferred (discovery refresh in flight or primary not yet catalogued); waiting for discovery, then re-probing"
            while ((SECONDS < defer_deadline)); do
                local status running
                status=$(curl -sf "${entmoot_url}/api/v1/admin/llm/models/refresh" \
                    -H "$auth" -H "$ws" 2>/dev/null) || status=""
                running=$(echo "$status" | jq -r '.running // empty' 2>/dev/null)
                [[ "$running" == "false" ]] && break
                sleep "$interval"
            done
            sleep "$interval"
            continue
        fi
        # Distinguish an unreachable catalog API from a genuine "not selectable".
        if ! selectable=$(curl -sf "${entmoot_url}/api/v1/admin/llm/models?selectable=true" \
            -H "$auth" -H "$ws" 2>/dev/null); then
            log_error "Failed to read the model catalog to confirm the primary is selectable"
            return 1
        fi
        # Match the FULL ref, not just model_id: routing resolves the policy
        # primary by provider+model_id+region, so a same-id entry in another
        # region being selectable does not make the primary routable.
        if echo "$selectable" | jq -e --argjson p "$primary" \
            'any(.[]; .ref.provider == $p.provider
                and .ref.model_id == $p.model_id
                and .ref.region == $p.region)' >/dev/null 2>&1; then
            log_info "Primary verified and selectable: ${primary_id}"
            return 0
        fi
        attempt=$((attempt + 1))
        sleep "$interval"
    done

    log_error "Primary ${primary_id} probes OK but never became selectable after ${attempts} attempts — its verify mark was written but did not stick (e.g. a concurrent discovery refresh clobbering it cross-replica, or discovery recording it under a different region). Routing binds the primary and will fail closed; refusing the deploy."
    return 1
}

main() {
    log_info "=== Fangorn Platform LLM Policy Bootstrap ==="

    if ! load_config; then
        exit 1
    fi

    # Validate the region before touching the cluster — resolve_workspace_id
    # can create persistent public state, so fail fast on missing config.
    #
    # The region default depends on the provider: openai_compatible's only
    # valid region is the OPENAI_COMPATIBLE_REGION sentinel (ModelRef enforces
    # this pairing — domain/models/llm.py), never an AWS region.
    if [[ "${FANGORN_LLM_PROVIDER:-bedrock_runtime}" == "openai_compatible" ]]; then
        LLM_REGION="${FANGORN_LLM_REGION:-openai-compatible}"
    else
        LLM_REGION="${FANGORN_LLM_REGION:-${AWS_REGION:-${AWS_DEFAULT_REGION:-}}}"
    fi
    if [[ -z "$LLM_REGION" ]]; then
        log_error "No region: set FANGORN_LLM_REGION, AWS_REGION, or AWS_DEFAULT_REGION"
        exit 1
    fi

    local gateway_url="${FANGORN_GATEWAY_URL:-}"

    if [[ -z "$gateway_url" ]] && [[ -z "${KUBERNETES_SERVICE_HOST:-}" ]]; then
        gateway_url="http://localhost:3000"
        # The localhost fallback reaches whatever cluster is port-forwarded, so
        # it only proceeds against a local k3s (judged from the cluster).
        bash "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/require-local-k3s.sh" || exit 1
        log_info "Detected local mode, using gateway: ${gateway_url}"
        # Local dev often has no Bedrock access (e.g. an EC2 instance
        # role without bedrock:InvokeModel), and the probe is a deploy-time gate
        # for real environments — so default verification off locally. Set
        # SKIP_VERIFY=false to run it against a Bedrock-capable local cluster.
        : "${SKIP_VERIFY:=true}"
    fi

    local entmoot_url warden_url
    if [[ -n "$gateway_url" ]]; then
        entmoot_url="${gateway_url}/entmoot"
        warden_url="${gateway_url}/warden"

        # Override Keycloak URL for local mode. Skipped when KEYCLOAK_URL is
        # set (externally managed Keycloak).
        if [[ -z "${KEYCLOAK_URL:-}" ]] && \
           [[ "$(echo "$CONFIG_JSON" | jq -r '.authProvider')" == "keycloak" ]]; then
            CONFIG_JSON=$(echo "$CONFIG_JSON" | jq --arg url "http://localhost:8080" '.keycloak.url = $url')
        fi
    else
        entmoot_url="http://fangorn-entmoot:8020"
        warden_url="http://fangorn-warden:8010"
    fi

    log_info "Entmoot: ${entmoot_url}"
    log_info "Warden: ${warden_url}"

    if ! wait_for_entmoot "$entmoot_url"; then
        log_error "Cannot proceed without Entmoot"
        exit 1
    fi

    if ! get_auth_token; then
        log_error "Cannot proceed without authentication"
        exit 1
    fi

    local workspace_id
    workspace_id=$(resolve_workspace_id "$warden_url") || {
        log_error "Cannot proceed without a workspace context"
        exit 1
    }
    log_info "Workspace context: ${workspace_id}"

    if ! configure_policy "$entmoot_url" "$workspace_id"; then
        exit 1
    fi

    trigger_discovery "$entmoot_url" "$workspace_id"

    if ! verify_primary "$entmoot_url" "$workspace_id"; then
        exit 1
    fi

    log_info "Done"
}

main "$@"
