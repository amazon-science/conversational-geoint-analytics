#!/usr/bin/env bash
# Bootstrap a brand-new AWS environment, end to end.
#
# Sequences the existing one-step scripts so a human bringing up a new
# account doesn't have to remember the order or thread env vars through
# six separate commands. Each phase is the same script CI calls.
#
# Usage:
#   TARGET=<env> ./packages/infrastructure/scripts/bootstrap-env.sh [--check|--dry-run]
#   make bootstrap-env TARGET=<env>
#
# Flags:
#   --check          Run preflight checks only (tools, AWS creds, CDK, overlay) and exit.
#                    Always runs implicitly before bootstrap; this lets you run it standalone.
#   --dry-run        Run preflight, then print what each phase WOULD do (and a real
#                    `cdk diff` for the CDK phase). No mutating commands.
#   --only <phase>   Run preflight + exactly ONE phase, then exit. One phase = one
#                    command, so a failure is easy to re-run in isolation.
#   --from <phase>   Run preflight + every phase from <phase> onward (resume a
#                    partial bootstrap without hand-assembling SKIP_* flags).
#                    <phase> is one of: scaffold cdk mirror push deploy register.
#   --only / --from compose with --dry-run (preview just those phases).
#   --bundle-dir <d> AIR-GAPPED deploy: load images + charts from the pre-built
#                    bundles in <d> instead of mirroring from upstream registries
#                    and building images locally (both need public internet).
#                    Everything else is identical. Also settable as BUNDLE_DIR.
#
# Required env:
#   TARGET                — environment name (must match clusters/<TARGET>/)
#
# Auto-resolved if not set:
#   AWS_ACCOUNT           — from `aws sts get-caller-identity`
#   AWS_DEFAULT_REGION    — required; no default
#
# Optional env (skip phases — useful when re-running after a partial bootstrap):
#   SKIP_SCAFFOLD         — skip new-env.sh (cluster config already scaffolded)
#   SKIP_CDK              — skip cdk deploy
#   SKIP_MIRROR           — skip mirroring upstream charts + base images to ECR,
#                           here and in deploy-aws.sh's mirror phase
#   SKIP_PUSH             — skip building + pushing first-party images
#   SKIP_DEPLOY           — skip helm deploys
#   SKIP_REGISTER         — skip MCP server + dataset registration and LLM policy configuration
#   (--only/--from are the ergonomic front-end for these; they set the SKIP_* set
#    for you. An explicit SKIP_* still wins.)
#
# Phase ordering:
#   1. scaffold      — clusters/<TARGET>/ + config/deployments/<TARGET>.yaml
#   2. cdk           — AWS resources (EKS, RDS, S3, Cognito, ECR, IAM roles)
#   3. mirror        — upstream Helm charts + container images → per-env ECR
#   4. push          — fangorn-python / fangorn-ui / etc. images → per-env ECR
#   5. deploy        — full helm + operator install (deploy-aws.sh)
#   6. register      — MCP servers + datasets + LLM routing policy
#
#   With --bundle-dir, phases 3 + 4 are replaced by a single load of the bundle
#   (install.sh) — the only difference between a connected and an air-gapped
#   bring-up.
#
# Air-gapped, end to end:
#   # on a machine WITH internet:
#   make bundle STAGE=all ENV_NAME=<env>        # → dist/fangorn-*.tar.gz
#   # copy dist/ across, then on the air-gapped machine:
#   TARGET=<env> BUNDLE_DIR=/path/to/bundles make bootstrap-env

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

CHECK_ONLY=false
DRY_RUN=false
ONLY_PHASE=""
FROM_PHASE=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --check)   CHECK_ONLY=true; shift ;;
        --dry-run) DRY_RUN=true; shift ;;
        --only)    ONLY_PHASE="${2:-}"; shift 2 ;;
        --from)    FROM_PHASE="${2:-}"; shift 2 ;;
        --bundle-dir) BUNDLE_DIR="${2:-}"; shift 2 ;;
        -h|--help)
            sed -n '2,/^[^#]/{ /^#/!q; s/^# \?//p; }' "$0"
            exit 0
            ;;
        *) echo "ERROR: unknown flag: $1" >&2; exit 1 ;;
    esac
done

if [[ -n "$ONLY_PHASE" && -n "$FROM_PHASE" ]]; then
    echo "ERROR: --only and --from are mutually exclusive." >&2
    exit 1
fi

# Air-gapped mode. `mirror` and `push` both reach the public internet (upstream
# registries + a docker build), so in an environment without egress they are
# replaced by ONE load of the pre-built bundle. Same phase slot, same ordering —
# the only difference is where the artifacts come from.
BUNDLE_DIR="${BUNDLE_DIR:-}"
if [[ -n "$BUNDLE_DIR" ]]; then
    if [[ ! -d "$BUNDLE_DIR" ]]; then
        echo "ERROR: BUNDLE_DIR '$BUNDLE_DIR' is not a directory." >&2
        echo "  It should hold the fangorn-*.tar.gz files built by 'make bundle'." >&2
        exit 1
    fi
    if ! compgen -G "$BUNDLE_DIR/fangorn-*.tar.gz" >/dev/null; then
        echo "ERROR: no fangorn-*.tar.gz bundles found in '$BUNDLE_DIR'." >&2
        echo "  Build them on a connected machine with:" >&2
        echo "    make bundle STAGE=all ENV_NAME=<env>" >&2
        exit 1
    fi
fi

# Validate inputs early via the shared deploy-common contract.
export MODE="aws"

# Chicken-and-egg: _deploy-common refuses a TARGET with no config (so a typo
# cannot silently deploy another environment's config), but a cold bootstrap is
# the one case where that is legitimate — phase 1 below CREATES clusters/$TARGET.
# Declare the spec we are about to scaffold so the contract has something to
# resolve. Review targets are left alone: they intentionally share the `review`
# config, which _deploy-common derives from the name.
# (INFRA_DIR is set by _deploy-common itself, so derive the path from SCRIPT_DIR.)
if [[ -z "${CLUSTER_SPEC:-}" && ! -d "$SCRIPT_DIR/../clusters/${TARGET:-}" && "${TARGET:-}" != review* ]]; then
    export CLUSTER_SPEC="${TARGET:-}"
fi

# shellcheck source=_deploy-common.sh
source "$SCRIPT_DIR/_deploy-common.sh"
# shellcheck source=_build-sources-lib.sh
source "$SCRIPT_DIR/_build-sources-lib.sh"

# shellcheck source=_preflight.sh
source "$SCRIPT_DIR/_preflight.sh"

is_skipped() { [[ "${!1:-false}" == "true" ]]; }

# Tracks the most recently entered phase. On failure (trap below), we use this
# to print the exact "resume from here" command — so users don't have to think
# about which SKIP_* flags get them past the phases that already succeeded.
CURRENT_PHASE=""
PHASE_NAMES=(scaffold cdk mirror push deploy register)

# Index of a phase name in PHASE_NAMES (0-based), or -1 if unknown.
phase_index() {
    local want="$1" i
    for i in "${!PHASE_NAMES[@]}"; do
        [[ "${PHASE_NAMES[$i]}" == "$want" ]] && { echo "$i"; return; }
    done
    echo "-1"
}

# --only <phase> / --from <phase>: translate the requested window into the
# SKIP_<PHASE> env vars the phase guards below already honour, rather than a
# second code path — so there is exactly one place phases are gated.
if [[ -n "$ONLY_PHASE" || -n "$FROM_PHASE" ]]; then
    _sel="${ONLY_PHASE:-$FROM_PHASE}"
    _sel_idx="$(phase_index "$_sel")"
    if [[ "$_sel_idx" == "-1" ]]; then
        echo "ERROR: unknown phase '${_sel}'. Valid: ${PHASE_NAMES[*]}" >&2
        exit 1
    fi
    for _i in "${!PHASE_NAMES[@]}"; do
        # --only: skip everything except the selected phase.
        # --from: skip everything before the selected phase.
        if { [[ -n "$ONLY_PHASE" ]] && (( _i != _sel_idx )); } ||
           { [[ -n "$FROM_PHASE" ]] && (( _i < _sel_idx )); }; then
            _var="SKIP_$(echo "${PHASE_NAMES[$_i]}" | tr '[:lower:]' '[:upper:]')"
            # Only set what the caller left unset — an explicit SKIP_* wins.
            [[ -z "${!_var:-}" ]] && export "$_var=true"
        fi
    done
    unset _sel _sel_idx _i _var
fi

phase() {
    local n="$1" total="$2" label="$3"
    # n=0 is the preflight pseudo-phase (not in PHASE_NAMES); leave CURRENT_PHASE
    # empty so failures during preflight don't mis-suggest a SKIP_* resume.
    if (( n >= 1 && n <= ${#PHASE_NAMES[@]} )); then
        CURRENT_PHASE="${PHASE_NAMES[$((n-1))]}"
    fi
    echo
    echo "═══════════════════════════════════════════════════════════════════════════════"
    printf "  [%d/%d] %s\n" "$n" "$total" "$label"
    echo "═══════════════════════════════════════════════════════════════════════════════"
}

# On failure: tell the user how to resume past everything that already worked.
on_failure() {
    local exit_code=$?
    local phase="${CURRENT_PHASE:-?}"
    [[ "$phase" == "?" ]] && return $exit_code

    # Build the SKIP_* env-var list for phases that completed before this one.
    # `${var^^}` is bash 4+; use `tr` for macOS bash 3.2 compatibility.
    local skips=()
    for p in "${PHASE_NAMES[@]}"; do
        [[ "$p" == "$phase" ]] && break
        skips+=("SKIP_$(echo "$p" | tr '[:lower:]' '[:upper:]')=true")
    done

    echo >&2
    echo "═══════════════════════════════════════════════════════════════════════════════" >&2
    echo "  ✗ Bootstrap failed in phase: $phase" >&2
    echo "═══════════════════════════════════════════════════════════════════════════════" >&2
    echo "  After fixing the issue, resume from this phase with:" >&2
    echo >&2
    echo "    ${skips[*]:-} TARGET=$TARGET make bootstrap-env" >&2
    echo >&2
    return $exit_code
}
trap on_failure ERR

# Run a command, OR print it under [DRY RUN].
# Use `run` for atomic commands, `run_block` for inlined functions.
run() {
    if [[ "$DRY_RUN" == "true" ]]; then
        printf '  [DRY RUN] %s\n' "$*"
        return 0
    fi
    "$@"
}

run_block() {
    local label="$1"
    shift
    if [[ "$DRY_RUN" == "true" ]]; then
        printf '  [DRY RUN] %s\n' "$label"
        return 0
    fi
    "$@"
}

mode_label="bootstrap"
[[ -n "$FROM_PHASE" ]] && mode_label="from '${FROM_PHASE}'"
[[ -n "$ONLY_PHASE" ]] && mode_label="only '${ONLY_PHASE}'"
$DRY_RUN    && mode_label="${mode_label} (dry run)"
$CHECK_ONLY && mode_label="check only"
[[ -n "$BUNDLE_DIR" ]] && mode_label="${mode_label} — AIR-GAPPED"

# Phase 3/4 read differently in air-gapped mode: one bundle load replaces the
# mirror-from-upstream and build-and-push steps.
if [[ -n "$BUNDLE_DIR" ]]; then
    _phase3_label="load bundle  "
    _phase4_note="(in bundle)  "
else
    _phase3_label="mirror       "
    _phase4_note="             "
fi

cat <<EOF

═══════════════════════════════════════════════════════════════════════════════
  Bootstrap AWS environment — ${mode_label}
═══════════════════════════════════════════════════════════════════════════════
  TARGET             = $TARGET
  AWS_ACCOUNT        = $AWS_ACCOUNT
  AWS_DEFAULT_REGION = $AWS_DEFAULT_REGION
  AWS_PROFILE        = ${AWS_PROFILE:-(unset — using default profile / vended creds)}
  BUNDLE_DIR         = ${BUNDLE_DIR:-(unset — mirror + build from upstream)}

  Phases:
    1. scaffold      ${SKIP_SCAFFOLD:+SKIP}
    2. cdk           ${SKIP_CDK:+SKIP}
    3. ${_phase3_label}${SKIP_MIRROR:+SKIP}
    4. push          ${_phase4_note}${SKIP_PUSH:+SKIP}
    5. deploy        ${SKIP_DEPLOY:+SKIP}
    6. register      ${SKIP_REGISTER:+SKIP}
═══════════════════════════════════════════════════════════════════════════════
EOF

phase 0 6 "Preflight checks"
preflight_check

if $CHECK_ONLY; then
    echo
    echo "✓ check-only mode — exiting without running any phases"
    exit 0
fi

# ---------------------------------------------------------------------------
# 1. Scaffold cluster config (idempotent — skip if already exists)
# ---------------------------------------------------------------------------
if ! is_skipped SKIP_SCAFFOLD; then
    phase 1 6 "Scaffold cluster config"
    if [[ -d "$INFRA_DIR/clusters/$TARGET" ]]; then
        echo "✓ clusters/$TARGET already exists — skipping scaffold"
    else
        run bash "$SCRIPT_DIR/new-env.sh"
    fi
fi

# ---------------------------------------------------------------------------
# 2. CDK — provisions AWS resources, outputs SSM parameters
# ---------------------------------------------------------------------------
if ! is_skipped SKIP_CDK; then
    phase 2 6 "CDK deploy"
    # Ensure service-linked roles exist (idempotent — new accounts lack these).
    # SLRs take seconds to propagate; without the wait, RDS Proxy and ElastiCache
    # Serverless creation fail in brand-new accounts.
    run_block "Ensure RDS service-linked role" \
        bash -c "aws iam create-service-linked-role --aws-service-name rds.amazonaws.com 2>/dev/null && echo '  (created — waiting 10s for propagation)' && sleep 10 || true"
    run_block "Ensure ElastiCache service-linked role" \
        bash -c "aws iam create-service-linked-role --aws-service-name elasticache.amazonaws.com 2>/dev/null && echo '  (created — waiting 10s for propagation)' && sleep 10 || true"
    run_block "(cd repo root && npm ci --silent)" install_repo_npm_deps
    # Include the resolved CDK_EXTRA_ARGS in the label so a --dry-run shows the
    # EXACT context CDK will receive (the deployment config topology: db/cache
    # mode, proxy on/off, network, cert, model).
    _cdk_ctx="-c 'environment=$TARGET' -c 'account=$AWS_ACCOUNT' -c 'region=$AWS_DEFAULT_REGION' ${CDK_EXTRA_ARGS:-}"
    if [[ "$DRY_RUN" == "true" ]]; then
        # A dry run is most useful when it shows the actual resource delta, not
        # just the command. `cdk diff` is read-only (no CloudFormation changes),
        # so run it for real here. `npm ci` was skipped above under dry-run, so
        # fall back gracefully if deps are not installed.
        printf '  [DRY RUN] (cd aws && npx cdk deploy --all %s)\n' "$_cdk_ctx"
        if [[ -x "$REPO_ROOT/node_modules/.bin/cdk" ]]; then
            echo "  Running read-only cdk diff to preview the resource delta..."
            # `cdk diff` (no --all; it diffs every stack by default) makes only
            # read calls — CloudFormation describe + context lookups (does the
            # imported VPC/subnets exist? is the cert ARN real?) — so it surfaces
            # a whole class of "not available" errors before any resource is made.
            # It does NOT exercise create-time IAM, quotas, or instance/AZ
            # availability; those only appear at apply time.
            ( cd "$INFRA_DIR/aws" && eval "npx cdk diff $_cdk_ctx" ) \
                || echo "  ⚠ cdk diff failed (often just missing CDK bootstrap on a new account) — the deploy above is still what would run"
        else
            echo "  (skipping cdk diff — root node_modules not installed; run 'npm ci' from the repo root to preview the delta)"
        fi
    else
        run_block "(cd aws && npx cdk deploy --all $_cdk_ctx)" \
            bash -c "cd '$INFRA_DIR/aws' && npx cdk deploy --all --require-approval never $_cdk_ctx"
    fi
fi

# ---------------------------------------------------------------------------
# 3. Mirror upstream charts + base images to per-env ECR
# ---------------------------------------------------------------------------
if [[ -n "$BUNDLE_DIR" ]]; then
    # Air-gapped: one load covers what mirror + push do on a connected machine.
    if ! is_skipped SKIP_MIRROR; then
        phase 3 6 "Load bundled images + charts into ECR (air-gapped)"
        run env AWS_ACCOUNT="$AWS_ACCOUNT" AWS_REGION="$AWS_DEFAULT_REGION" \
            bash "$SCRIPT_DIR/install.sh" "$TARGET" --bundle-dir "$BUNDLE_DIR"
    fi
    if ! is_skipped SKIP_PUSH; then
        phase 4 6 "Build + push first-party images"
        echo "  (covered by the bundle load above — nothing to build here)"
    fi
else
    if ! is_skipped SKIP_MIRROR; then
        phase 3 6 "Mirror upstream charts + base images to ECR"
        run env AWS_ACCOUNT="$AWS_ACCOUNT" AWS_REGION="$AWS_DEFAULT_REGION" \
            bash "$SCRIPT_DIR/mirror-charts.sh" "$TARGET" all
        run env AWS_ACCOUNT="$AWS_ACCOUNT" AWS_REGION="$AWS_DEFAULT_REGION" \
            bash "$SCRIPT_DIR/mirror-base-images.sh" "$TARGET" all
    fi

    # -----------------------------------------------------------------------
    # 4. Build + push first-party images
    # -----------------------------------------------------------------------
    if ! is_skipped SKIP_PUSH; then
        phase 4 6 "Build + push first-party images"
        run env AWS_ACCOUNT="$AWS_ACCOUNT" AWS_REGION="$AWS_DEFAULT_REGION" \
            bash "$SCRIPT_DIR/dev-push.sh" "$TARGET" all
    fi
fi

# ---------------------------------------------------------------------------
# 5. Deploy — deploy-aws.sh wraps infra apply + operators +
#    helm-deploy-{fangorn,gateway,observability} + endpoint discovery.
#    CDK already ran in phase 2, so pass SKIP_CDK=true — deploy-aws's own CDK
#    phase is for the warm-redeploy entry point, not this cold bring-up.
# ---------------------------------------------------------------------------
if ! is_skipped SKIP_DEPLOY; then
    phase 5 6 "Deploy platform"
    if [[ "$DRY_RUN" == "true" ]]; then
        # deploy-aws.sh is itself several sub-steps; enumerate them so the dry
        # run shows the real sequence rather than one opaque line. (Its CDK phase
        # is skipped here — phase 2 above owns CDK.)
        printf '  [DRY RUN] %s\n' "SKIP_CDK=true SKIP_MIRROR=${SKIP_MIRROR:-false} deploy-aws.sh, which runs in order:"
        printf '            %s\n' \
            "1. apply-cluster-config.sh infra   (namespaces, service accounts, NodePool)" \
            "2. mirror-base-images.sh <image>   (each image the deploy needs that ECR lacks; not with SKIP_MIRROR)" \
            "3. install-operators.sh            (ESO, cert-manager, Envoy GW, KServe from ECR)" \
            "4. apply-cluster-config.sh platform (ExternalSecrets; proxy secrets only if proxy on)" \
            "5. helm-deploy-auth.sh             (in-cluster Keycloak; no-op under cognito)" \
            "6. helm-deploy-fangorn.sh          (platform services)" \
            "7. helm-deploy-observability.sh    (OTEL, Tempo, Grafana)" \
            "8. helm-deploy-gateway.sh          (Envoy routes; TLS at NLB or Envoy)" \
            "9. discover-endpoint.sh            (resolve the gateway URL)"
    else
        # SKIP_REGISTER=true: deploy-aws's llm-policy phase is owned by phase 6
        # (register) below — without this it would configure + probe the policy
        # twice per bring-up.
        run env SKIP_CDK=true SKIP_REGISTER=true SKIP_MIRROR="${SKIP_MIRROR:-false}" \
            bash "$SCRIPT_DIR/deploy-aws.sh"
    fi
fi

# ---------------------------------------------------------------------------
# 6. Register MCP servers + datasets, configure the LLM routing policy
# ---------------------------------------------------------------------------
if ! is_skipped SKIP_REGISTER; then
    phase 6 6 "Register MCP servers + datasets, configure LLM policy"
    if [[ "$DRY_RUN" == "true" ]]; then
        printf '  [DRY RUN] %s\n' "discover-endpoint.sh"
        printf '  [DRY RUN] %s\n' "register-servers.sh"
        printf '  [DRY RUN] %s\n' "register-datasets.sh"
        printf '  [DRY RUN] %s\n' "configure-llm-policy.sh"
    else
        # discover-endpoint.sh prints FANGORN_GATEWAY_URL=... on stdout
        eval "$(bash "$SCRIPT_DIR/discover-endpoint.sh")"
        export FANGORN_GATEWAY_URL
        bash "$SCRIPT_DIR/register-servers.sh"
        bash "$SCRIPT_DIR/register-datasets.sh" || echo "⚠ register-datasets.sh failed (often optional)"
        bash "$SCRIPT_DIR/configure-llm-policy.sh"
    fi
fi

# Disarm the failure trap — only the success banner runs from here.
trap - ERR

echo
echo "═══════════════════════════════════════════════════════════════════════════════"
if $DRY_RUN; then
    echo "  ✓ Dry run complete — re-run without --dry-run to execute"
elif ! is_skipped SKIP_REGISTER; then
    echo "  ✓ Bootstrap of $TARGET complete"
    echo
    echo "  Gateway URL:  ${FANGORN_GATEWAY_URL:-(not yet resolved)}"
    [[ -n "${FANGORN_GATEWAY_URL:-}" ]] && echo "  UI:           ${FANGORN_GATEWAY_URL}/"
    [[ -n "${FANGORN_GATEWAY_URL:-}" ]] && echo "  Health:       ${FANGORN_GATEWAY_URL}/xylem/health"
    echo
    echo "  Re-deploy after code changes:  TARGET=$TARGET make deploy-aws"
    echo "  Tail platform logs:            kubectl logs -n fangorn-platform -l app.kubernetes.io/instance=fangorn -f"
else
    echo "  ✓ Bootstrap of $TARGET complete (registration skipped)"
    echo
    echo "  Re-deploy after code changes:  TARGET=$TARGET make deploy-aws"
fi
echo "═══════════════════════════════════════════════════════════════════════════════"
