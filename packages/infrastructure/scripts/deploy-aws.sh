#!/usr/bin/env bash
# Orchestrator: deploy the Fangorn stack to an AWS environment imperatively.
#
# Use this for review, integ, and any new region. Deploys imperatively via
# helm — no Flux, no GitOps controller.
#
# Usage:
#   TARGET=<env> ./packages/infrastructure/scripts/deploy-aws.sh
#   make deploy-aws TARGET=<env>
#
# Required env:
#   TARGET                — environment name (review1, integ, dev-alice, ...)
#
# Auto-resolved if not set:
#   AWS_ACCOUNT           — from `aws sts get-caller-identity`
#
# Optional env (deploy behavior):
#   AWS_DEFAULT_REGION    — required; no default
#   AWS_PROFILE           — leave unset in CI (uses default profile / vended creds);
#                           humans set explicitly, e.g. AWS_PROFILE=integ
#   CLUSTER_SPEC          — overlay subdir under clusters/ (default derived from TARGET)
#   CDK_EXTRA_ARGS        — extra args appended to `npx cdk deploy`
#   CONTENT_HASH_PYTHON   — image tag for fangorn-python (default: latest)
#   CONTENT_HASH_UI       — image tag for fangorn-ui (default: latest)
#   CONTENT_HASH_FLINK    — image tag for fangorn-flink (skipped when unset)
#   CONTENT_HASH_SPARK    — image tag for fangorn-spark (skipped when unset)
#
# Optional env (phase selection):
#   SKIP_CDK              — skip cdk deploy (true|false, default false)
#   SKIP_MIRROR           — skip the mirror phase (true|false, default false)
#   SKIP_OPERATORS        — skip operator install (true|false, default false)
#   SKIP_OBSERVABILITY    — skip observability deploy (true|false, default false)
#   SKIP_HOOKS            — run helm with --no-hooks so chart hooks (the db-init
#                           pre-upgrade Job) don't fire (true|false, default false)
#   ONLY                  — comma-separated phase names to run exclusively;
#                           when set, every other phase is skipped.
#                           Phases: cdk, kubeconfig, infra, mirror, operators,
#                                   platform-config, auth, fangorn,
#                                   observability, gateway, endpoint, llm-policy
#
# Phase selection flags (same surface as bootstrap-env.sh):
#   --only <phase>        — run exactly one phase (translates to ONLY=<phase>).
#   --from <phase>        — run <phase> and everything after it.
#   --plan                — print the phases this invocation would run, then
#                           exit (no AWS calls) — a preview of the selection.
#   (The ONLY= env var above still works; a flag wins when both are given.)
#
# Examples:
#   TARGET=integ make deploy-aws
#   TARGET=integ ONLY=fangorn,gateway make deploy-aws        # redeploy app only
#   TARGET=integ SKIP_CDK=true make deploy-aws               # skip CDK (already applied)
#   ./deploy-aws.sh --from fangorn                           # resume from the app deploy
#   ./deploy-aws.sh --only gateway                           # just the gateway
#
# Phase ordering (each phase calls the corresponding script in this directory):
#
#   cdk              → cdk-deploy via `npx cdk deploy --all`
#   kubeconfig       → aws eks update-kubeconfig
#   infra            → apply-cluster-config.sh infra      (namespaces, service accounts)
#   mirror           → mirror-base-images.sh <image>       (each image the deploy
#                                                           needs that ECR lacks)
#   operators        → install-operators.sh                (Envoy, cert-manager, KServe, ESO, ...)
#   platform-config  → apply-cluster-config.sh platform   (ESO ExternalSecrets)
#   auth             → helm-deploy-auth.sh                 (in-cluster Keycloak;
#                                                           no-op under cognito)
#   fangorn          → helm-deploy-fangorn.sh              (the platform chart)
#   observability    → helm-deploy-observability.sh        (OTEL, Tempo, Grafana)
#   gateway          → helm-deploy-gateway.sh              (Envoy HTTPRoutes)
#   endpoint         → discover-endpoint.sh                (resolve FANGORN_GATEWAY_URL)
#   llm-policy       → configure-llm-policy.sh             (store policy + verify primary)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_deploy-common.sh
source "$SCRIPT_DIR/_deploy-common.sh"
# shellcheck source=_build-sources-lib.sh
source "$SCRIPT_DIR/_build-sources-lib.sh"

# Phase definitions. Add new phases here: the ONLY filter and the banner pick
# them up automatically.

phase_cdk() {
    [[ "${SKIP_CDK:-false}" == "true" ]] && { echo "(SKIP_CDK=true — skipping)"; return; }
    install_repo_npm_deps
    # cdk-run.sh appends CDK_EXTRA_ARGS split as the shell would quote it.
    (cd "$INFRA_DIR/aws" && bash "$SCRIPT_DIR/cdk-run.sh" deploy --all \
        --require-approval never \
        -c "environment=$TARGET" \
        -c "account=$AWS_ACCOUNT" \
        -c "region=$AWS_DEFAULT_REGION")
}

phase_kubeconfig() {
    aws eks update-kubeconfig --name "fangorn-${TARGET}" --region "$AWS_DEFAULT_REGION" --alias "fangorn-${TARGET}"
}

phase_infra() {
    bash "$SCRIPT_DIR/apply-cluster-config.sh" infra
}

# The deploy pulls its third-party images from this ECR, so mirror the ones it
# needs that ECR lacks: every operator-images.manifest image except those of a
# subsystem the environment turns off (unmirrored_images). With every image
# present it mirrors nothing. Charts are not checked here: mirror-charts.sh
# (bootstrap-env.sh's mirror phase, CI's .mirror-operators) mirrors those, and a
# chart pinned since then fails at the operators' helm pull.
phase_mirror() {
    [[ "${SKIP_MIRROR:-false}" == "true" ]] && { echo "(SKIP_MIRROR=true — skipping)"; return; }
    # shellcheck source=_manifest-lib.sh
    source "$SCRIPT_DIR/_manifest-lib.sh"
    local file missing name _ref
    FEATURES_FILES=()
    while IFS= read -r file; do FEATURES_FILES+=("$file"); done \
        < <(platform_values_files | features_values_files "$INFRA_DIR")
    missing="$(unmirrored_images "$TARGET" "$AWS_DEFAULT_REGION")"
    [[ -z "$missing" ]] && { echo "Every image the deploy needs is in ECR."; return; }
    while read -r name _ref; do
        if ! AWS_ACCOUNT="$AWS_ACCOUNT" AWS_REGION="$AWS_DEFAULT_REGION" \
            bash "$SCRIPT_DIR/mirror-base-images.sh" "$TARGET" "$name" < /dev/null; then
            echo "ERROR: could not mirror ${_ref} into ${ECR_REGISTRY}." >&2
            echo "       In a region without public egress, load the operators bundle instead:" >&2
            echo "         bash packages/infrastructure/scripts/install.sh ${TARGET} operators --bundle-dir <dir>" >&2
            exit 1
        fi
    done <<< "$missing"
}

phase_operators() {
    [[ "${SKIP_OPERATORS:-false}" == "true" ]] && { echo "(SKIP_OPERATORS=true — skipping)"; return; }
    bash "$SCRIPT_DIR/install-operators.sh"
}

phase_platform_config() {
    bash "$SCRIPT_DIR/apply-cluster-config.sh" platform
}

phase_auth() {
    # No-op unless identity.provider is keycloak and no external Keycloak is
    # configured. Runs BEFORE fangorn so the issuer exists when services start.
    bash "$SCRIPT_DIR/helm-deploy-auth.sh"
}

phase_fangorn() {
    : "${CONTENT_HASH_PYTHON:=latest}"
    : "${CONTENT_HASH_UI:=latest}"
    export CONTENT_HASH_PYTHON CONTENT_HASH_UI
    bash "$SCRIPT_DIR/helm-deploy-fangorn.sh"
}

phase_observability() {
    [[ "${SKIP_OBSERVABILITY:-false}" == "true" ]] && { echo "(SKIP_OBSERVABILITY=true — skipping)"; return; }
    bash "$SCRIPT_DIR/helm-deploy-observability.sh"
}

phase_gateway() {
    bash "$SCRIPT_DIR/helm-deploy-gateway.sh"
}

phase_endpoint() {
    # discover-endpoint.sh prints "FANGORN_GATEWAY_URL=..." on stdout (for
    # dotenv consumption) and human messages on stderr. Let it fail loud — if
    # the gateway endpoint can't be resolved, downstream registration will
    # break anyway, and silent failures here lead to cryptic later errors.
    bash "$SCRIPT_DIR/discover-endpoint.sh"
}

phase_llm_policy() {
    # Store the platform LLM routing policy and verify its primary model is
    # routable (invocable, tool-capable, selectable). deploy-aws.sh had no LLM
    # phase historically, so a redeploy of an existing environment never
    # (re)asserted the policy — an env with no llm_settings row, or one that ran
    # discovery but verified no model, comes up unable to route any execution.
    # Idempotent: leaves an already-configured policy untouched (unless FORCE).
    #
    # SKIP_REGISTER covers LLM policy configuration (same contract as
    # bootstrap-env.sh), so bootstrap passes it here and owns policy config in
    # its own register phase — avoiding a double configure + double probe.
    [[ "${SKIP_REGISTER:-false}" == "true" ]] && { echo "(SKIP_REGISTER=true — skipping)"; return; }
    # Resolve the gateway URL the way the endpoint phase does, and FAIL LOUD on a
    # miss: configure-llm-policy.sh falls back to localhost when FANGORN_GATEWAY_URL
    # is empty, so a silent failure here plus a stray `make port-forward` would
    # write the platform policy to the WRONG cluster. Capture stdout (the
    # FANGORN_GATEWAY_URL= line); let discover-endpoint's stderr through.
    local endpoint_env
    if ! endpoint_env="$(bash "$SCRIPT_DIR/discover-endpoint.sh")"; then
        echo "ERROR: discover-endpoint.sh failed; refusing to configure the LLM policy against an unresolved cluster" >&2
        exit 1
    fi
    eval "$endpoint_env"
    if [[ -z "${FANGORN_GATEWAY_URL:-}" ]]; then
        echo "ERROR: no FANGORN_GATEWAY_URL resolved; refusing to configure the LLM policy" >&2
        exit 1
    fi
    export FANGORN_GATEWAY_URL
    bash "$SCRIPT_DIR/configure-llm-policy.sh"
}

# Ordered list. Two columns: phase name (matches ONLY values), display label.
PHASES=(
    "cdk:CDK deploy"
    "kubeconfig:EKS kubeconfig"
    "infra:Apply base infrastructure"
    "mirror:Mirror the images the deploy needs, if missing"
    "operators:Install operators"
    "platform-config:Apply platform config (ExternalSecrets)"
    "auth:Helm deploy auth (Keycloak; skipped for cognito)"
    "fangorn:Helm deploy fangorn (platform)"
    "observability:Helm deploy observability"
    "gateway:Helm deploy gateway"
    "endpoint:Discover endpoint"
    "llm-policy:Configure + verify LLM policy"
)

# Phase selection. --only/--from both translate into the ONLY filter the loop
# below already applies, so the ONLY= env var keeps working as-is (CI sets it);
# a flag wins over it when both are given.
PHASE_NAMES=()
for _entry in "${PHASES[@]}"; do PHASE_NAMES+=("${_entry%%:*}"); done

_valid_phase() { local p; for p in "${PHASE_NAMES[@]}"; do [[ "$p" == "$1" ]] && return 0; done; return 1; }
_bad_phase()   { echo "ERROR: unknown phase '$1'. Valid: ${PHASE_NAMES[*]}" >&2; exit 1; }

PLAN_ONLY=false
while [[ $# -gt 0 ]]; do
    case "$1" in
        --only)
            _valid_phase "${2:-}" || _bad_phase "${2:-}"
            ONLY="$2"; shift 2 ;;
        --from)
            _valid_phase "${2:-}" || _bad_phase "${2:-}"
            # Collect every phase from <phase> to the end into the ONLY filter.
            _sel=""; _seen=false
            for p in "${PHASE_NAMES[@]}"; do
                [[ "$p" == "$2" ]] && _seen=true
                $_seen && _sel="${_sel:+$_sel,}$p"
            done
            ONLY="$_sel"; shift 2 ;;
        --plan)
            PLAN_ONLY=true; shift ;;
        *) echo "ERROR: unknown argument: $1" >&2; exit 1 ;;
    esac
done

# Computed here so --plan prints exactly what the loop below will execute.
SELECTED_PHASES=()
for _p in "${PHASE_NAMES[@]}"; do
    [[ -n "${ONLY:-}" && ",${ONLY}," != *",${_p},"* ]] && continue
    SELECTED_PHASES+=("$_p")
done

if $PLAN_ONLY; then
    echo "Phases that would run for TARGET=${TARGET}: ${SELECTED_PHASES[*]}"
    exit 0
fi

cat <<EOF

═══════════════════════════════════════════════════════════════════════════════
  Fangorn AWS deploy
═══════════════════════════════════════════════════════════════════════════════
  TARGET             = $TARGET
  CLUSTER_SPEC       = $CLUSTER_SPEC
  AWS_ACCOUNT        = $AWS_ACCOUNT
  AWS_DEFAULT_REGION = $AWS_DEFAULT_REGION
  AWS_PROFILE        = ${AWS_PROFILE:-(unset — using default profile / vended creds)}
EOF
[[ -n "${PYTHON_IMAGE_TAG:-}${CONTENT_HASH_PYTHON:-}" ]] && echo "  Image tag (python) = $(deployed_image_tag "${PYTHON_IMAGE_TAG:-}" "${CONTENT_HASH_PYTHON:-}")"
[[ -n "${UI_IMAGE_TAG:-}${CONTENT_HASH_UI:-}"         ]] && echo "  Image tag (ui)     = $(deployed_image_tag "${UI_IMAGE_TAG:-}" "${CONTENT_HASH_UI:-}")"
[[ -n "${ONLY:-}"                ]] && echo "  ONLY               = $ONLY"
echo "═══════════════════════════════════════════════════════════════════════════════"

TOTAL=${#PHASES[@]}
IDX=0
for entry in "${PHASES[@]}"; do
    IDX=$((IDX + 1))
    name="${entry%%:*}"
    label="${entry#*:}"

    if [[ -n "${ONLY:-}" && ",${ONLY}," != *",${name},"* ]]; then
        continue
    fi

    echo
    printf -- "── [%d/%d] %s ──────────────────────────────────────────────\n" "$IDX" "$TOTAL" "$label"
    "phase_${name//-/_}"
done

echo
echo "═══════════════════════════════════════════════════════════════════════════════"
echo "  ✓ Deploy to $TARGET complete"
echo "═══════════════════════════════════════════════════════════════════════════════"
