#!/usr/bin/env bash
# Shared setup for deploy scripts. Source from any deploy script.
#
# A single set of scripts deploys to two destinations: local k3s (humans
# iterating against `make dev*` targets) and AWS (CI + brand-new regions).
# The MODE variable picks. Most behavior is identical; the script branches
# only where local and AWS genuinely differ (chart sources, AWS identity, NLB
# discovery, SSM substitution).
#
# Standard env-var contract:
#
#   MODE                  — local | aws (default: aws)
#   TARGET                — required. Environment name. For MODE=local always "local".
#   CLUSTER_SPEC          — overlay subdir under clusters/ (default derived from TARGET)
#
#   AWS-only:
#     AWS_DEFAULT_REGION  — required; no default
#     AWS_PROFILE         — NEVER defaulted. Humans set it themselves; CI vends
#                           credentials to the default profile (~/.aws/credentials)
#                           and leaves AWS_PROFILE unset. Defaulting it here
#                           caused CI failures because `aws eks update-kubeconfig`
#                           bakes whatever AWS_PROFILE is in env into the
#                           kubeconfig's exec block, and CI has no $TARGET profile.
#     AWS_ACCOUNT         — auto-resolved via `aws sts get-caller-identity`
#     AWS_PARTITION       — derived from region (aws, aws-us-gov, aws-iso, ...);
#                           override for partitions the case table doesn't know
#     ECR_DOMAIN          — ECR DNS suffix, derived from partition; overridable
#     ECR_REGISTRY        — derived: <acct>.dkr.ecr.<region>.<ECR_DOMAIN>; overridable
#     ECR_HELM            — derived: oci://<ECR_REGISTRY>/fangorn-<TARGET>-helm
#
# Also sources operator-versions.env so every deploy script sees ENVOY_GATEWAY_VERSION etc.
# Idempotent — safe to source multiple times.

_DEPLOY_COMMON_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Overridable via NAMESPACED test-only vars so tests can point path resolution at
# a scaffold; defaults to the real package layout, so production behaviour is
# unchanged when unset. INFRA_DIR resolves the chart itself, the certs manifest,
# and every config/deployments lookup, so it is NOT read from a bare (ambient)
# INFRA_DIR — only from FANGORN_INFRA_DIR — to keep a stray env var from silently
# deploying a different chart.
INFRA_DIR="${FANGORN_INFRA_DIR:-$(cd "$_DEPLOY_COMMON_DIR/.." && pwd)}"
REPO_ROOT="${FANGORN_REPO_ROOT:-$(cd "$INFRA_DIR/../.." && pwd)}"
export INFRA_DIR REPO_ROOT

export MODE="${MODE:-aws}"
case "$MODE" in
    local|aws) ;;
    *)
        echo "ERROR: MODE must be 'local' or 'aws' (got '$MODE')" >&2
        exit 1
        ;;
esac

# MODE=local mutates whatever cluster the current kubeconfig points at, so it
# refuses anything that is not a local k3s (judged from the cluster, not the
# context name) before any other setup runs. This covers direct runs of
# helm-deploy-*.sh, install-operators.sh and apply-cluster-config.sh, not only
# the make targets. MODE=aws never calls it.
if [[ "$MODE" == "local" ]]; then
    bash "$_DEPLOY_COMMON_DIR/require-local-k3s.sh" || exit 1
fi

if [[ -z "${TARGET:-}" ]]; then
    if [[ "$MODE" == "local" ]]; then
        export TARGET="local"
    else
        echo "ERROR: TARGET is required for MODE=aws (e.g., TARGET=integ)" >&2
        echo "See packages/infrastructure/scripts/README.md for the env-var contract." >&2
        exit 1
    fi
fi

# Which config this deploy uses. TARGET is the environment's IDENTITY (every
# resource is named after it); CLUSTER_SPEC is which config describes it —
# clusters/<spec>/ for the manifests, config/deployments/<spec>.yaml for the
# topology. They are the same for every environment that owns its config.
#
# The one exception is the review fleet: review1..reviewN are interchangeable
# slots that deliberately share ONE config, so a review target maps to the
# `review` spec by name.
#
# Anything else without its own config is an ERROR rather than a fallback: with
# a fallback, a typo ("intge") or a target used before `make new-env` silently
# deploys another environment's config under its own resource names.
if [[ -z "${CLUSTER_SPEC:-}" ]]; then
    if [[ -d "$INFRA_DIR/clusters/$TARGET" ]]; then
        CLUSTER_SPEC="$TARGET"
    elif [[ "$TARGET" == review* ]]; then
        CLUSTER_SPEC="review"
    else
        echo "ERROR: no config for TARGET='$TARGET'." >&2
        echo "  Expected clusters/$TARGET/ (its cluster manifests) — not found." >&2
        echo >&2
        echo "  If this is a new environment, scaffold it:" >&2
        echo "    TARGET=$TARGET make new-env" >&2
        echo >&2
        echo "  If you meant an existing environment, check the spelling:" >&2
        # shellcheck disable=SC2012  # ls is fine here: one level, names only.
        echo "    available: $(ls -d "$INFRA_DIR"/clusters/*/ 2>/dev/null | xargs -n1 basename | tr '\n' ' ')" >&2
        echo >&2
        echo "  To deploy TARGET='$TARGET' using another environment's config on" >&2
        echo "  purpose, say so explicitly: CLUSTER_SPEC=<spec> TARGET=$TARGET ..." >&2
        exit 1
    fi
fi
export CLUSTER_SPEC

# Appends to the caller's VALUES_FILES array, which it must declare.
add_global_values() {
    local file="$INFRA_DIR/clusters/${CLUSTER_SPEC}/global.yaml"
    if [[ -f "$file" ]]; then
        VALUES_FILES+=("$file")
    fi
}

if [[ -f "$INFRA_DIR/operator-versions.env" ]]; then
    # shellcheck source=../operator-versions.env
    source "$INFRA_DIR/operator-versions.env"
fi

# ---------------------------------------------------------------------------
# Discover AWS_ACCOUNT before resolving the config.
#
# A deployment config is designed to OMIT account/region so it stays portable,
# and the generator discovers them from AWS_ACCOUNT / the region env vars. The
# config block below runs that generator, so `aws sts` MUST resolve first or a
# portable config fails account discovery. (A config that pins `account:` needs
# none of this; a caller that set AWS_ACCOUNT keeps it.)
# ---------------------------------------------------------------------------
if [[ "$MODE" == "aws" && -z "${AWS_ACCOUNT:-}" ]]; then
    AWS_ACCOUNT="$(aws sts get-caller-identity --query Account --output text 2>/dev/null || true)"
    [[ -n "$AWS_ACCOUNT" ]] && export AWS_ACCOUNT
fi

# ---------------------------------------------------------------------------
# Deployment config (config/deployments/<env>.yaml).
#
# When an environment ships one, it is the single source of truth: the
# generator resolves it (profile -> defaults -> overrides) and emits the same
# env-var contract this file would otherwise derive by hand. Sourcing it here
# means EVERY deploy script picks it up, so there is one config system rather
# than two.
#
# Values already set in the environment win, so an explicit
# `AWS_DEFAULT_REGION=... ./script.sh` still overrides the file — and
# environments with no deployment config are completely
# unaffected.
#
# Set FANGORN_SKIP_CONFIG=true to bypass.
# ---------------------------------------------------------------------------
_fangorn_config="$INFRA_DIR/config/deployments/${CLUSTER_SPEC}.yaml"
if [[ -f "$_fangorn_config" && "${FANGORN_SKIP_CONFIG:-false}" != "true" ]]; then
    if _fangorn_rendered="$(cd "$INFRA_DIR/aws" && npx --no-install tsx \
        lib/outputs/values-generator.ts --env "$CLUSTER_SPEC" --env-contract 2>&1)"; then
        # AWS_PARTITION is DERIVED from the region, so it must not be imported
        # when the caller overrode the region — a config written for a GovCloud
        # region would otherwise leave partition=aws-us-gov on a commercial
        # override, and every IAM role ARN would name the wrong partition.
        # Dropping it here lets the derivation below recompute it from the
        # region actually in effect.
        _fangorn_skip_partition=false
        if [[ -n "${AWS_DEFAULT_REGION:-}" ]]; then
            _fangorn_config_region="$(sed -n "s/^AWS_DEFAULT_REGION='\(.*\)'$/\1/p" \
                <<< "$_fangorn_rendered")"
            if [[ "$AWS_DEFAULT_REGION" != "$_fangorn_config_region" ]]; then
                _fangorn_skip_partition=true
            fi
            unset _fangorn_config_region
        fi

        while IFS= read -r _line; do
            [[ -z "$_line" ]] && continue
            _key="${_line%%=*}"
            if [[ "$_key" == "AWS_PARTITION" && "$_fangorn_skip_partition" == "true" ]]; then
                continue
            fi
            # Only fill what the caller has not already set.
            if [[ -z "${!_key:-}" ]]; then
                eval "export $_line"
            fi
        done <<< "$_fangorn_rendered"
        unset _line _key _fangorn_skip_partition

        # Feed the SAME config to the CDK side. The deploy scripts pass
        # ${CDK_EXTRA_ARGS} to `cdk deploy`, so exporting the generated
        # `-c key=value` args here is what makes the deployment config actually drive the
        # stacks (database/cache topology, network, cert). Without this, CDK
        # falls back to its serverless defaults and a config selecting
        # provisioned/node-based/no-proxy would deploy something else and fail at
        # CloudFormation. The env-contract (above) and this CDK context come from
        # one generator, so they cannot disagree.
        #
        # --cdk-context deliberately omits environment/account/region: the deploy
        # scripts pass those three explicitly (honoring any operator override),
        # and CDK's precedence between duplicate -c flags is not something worth
        # depending on. One key, one place.
        if [[ -z "${CDK_EXTRA_ARGS:-}" ]]; then
            CDK_EXTRA_ARGS="$(cd "$INFRA_DIR/aws" && npx --no-install tsx \
                lib/outputs/values-generator.ts --env "$CLUSTER_SPEC" --cdk-context 2>/dev/null)"
            export CDK_EXTRA_ARGS
        fi
    else
        # A config that exists but does not resolve is a hard error: proceeding
        # would silently deploy something other than what it describes.
        echo "ERROR: config/deployments/${CLUSTER_SPEC}.yaml did not resolve:" >&2
        echo "$_fangorn_rendered" >&2
        exit 1
    fi
    unset _fangorn_rendered
fi
unset _fangorn_config

# AWS-specific resolution. Local deploys don't touch AWS.
if [[ "$MODE" == "aws" ]]; then
    export AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:?AWS_DEFAULT_REGION is required (no default region)}"

    # shellcheck source=_ecr-lib.sh
    source "$_DEPLOY_COMMON_DIR/_ecr-lib.sh"

    # ARN partition, derived from the region (overridable). Substituted into
    # clusters/<env>/ templates by envsubst (IAM role ARNs).
    AWS_PARTITION="$(resolve_aws_partition "$AWS_DEFAULT_REGION")"
    export AWS_PARTITION

    # AWS_PROFILE is intentionally NOT defaulted. See header.

    if [[ -z "${AWS_ACCOUNT:-}" ]]; then
        AWS_ACCOUNT="$(aws sts get-caller-identity --query Account --output text 2>/dev/null || true)"
        if [[ -z "$AWS_ACCOUNT" ]]; then
            echo "ERROR: cannot resolve AWS_ACCOUNT — no working AWS credentials." >&2
            echo "  Set AWS_ACCOUNT explicitly, or set AWS_PROFILE to a configured profile, or vend credentials." >&2
            exit 1
        fi
        export AWS_ACCOUNT
    fi

    # ECR DNS suffix per partition. Overridable for anything not covered here.
    ECR_DOMAIN="$(resolve_ecr_domain "$AWS_DEFAULT_REGION")"
    export ECR_DOMAIN

    export ECR_REGISTRY="${ECR_REGISTRY:-${AWS_ACCOUNT}.dkr.ecr.${AWS_DEFAULT_REGION}.${ECR_DOMAIN}}"
    ECR_HELM="${ECR_HELM:-$(fangorn_chart_repository "$ECR_REGISTRY" "$TARGET")}"
    export ECR_HELM
fi

# ---------------------------------------------------------------------------
# auth_in_cluster_keycloak — does this environment run the in-cluster Keycloak
# (helm/auth, and with it the CloudNativePG Cluster that holds its database)?
#
# True when identity.provider is keycloak AND no externally-run Keycloak URL is
# configured. One function, so helm-deploy-auth.sh (deploy the chart?) and
# install-operators.sh (install the CNPG operator on AWS?) cannot disagree.
#
# The provider is published to SSM from the deployment config's
# `identity.provider` (SSM is the transport; the config file stays the single
# source) — the same resolution helm-deploy-fangorn.sh does. An absent parameter
# means an environment predating the toggle, i.e. cognito. Locally `make
# dev-auth` deploys Keycloak unconditionally. AUTH_PROVIDER / KEYCLOAK_URL in the
# environment win over SSM.
#
# Exports AUTH_PROVIDER and KEYCLOAK_URL as resolved, and on a false result sets
# AUTH_SKIP_REASON to a one-line explanation for the caller to print.
# ---------------------------------------------------------------------------
# shellcheck disable=SC2034  # AUTH_SKIP_REASON is read by the callers.
auth_in_cluster_keycloak() {
    AUTH_SKIP_REASON=""
    if [[ "$MODE" == "aws" ]]; then
        # shellcheck source=ssm-helpers.sh
        source "$_DEPLOY_COMMON_DIR/ssm-helpers.sh"
        AUTH_PROVIDER="${AUTH_PROVIDER:-$(get_ssm "/fangorn/${TARGET}/auth/provider" 2>/dev/null || echo "cognito")}"
        if [[ "$AUTH_PROVIDER" == "keycloak" ]]; then
            KEYCLOAK_URL="${KEYCLOAK_URL:-$(get_ssm "/fangorn/${TARGET}/keycloak/url" 2>/dev/null || echo "")}"
        fi
    else
        AUTH_PROVIDER="${AUTH_PROVIDER:-keycloak}"
    fi
    export AUTH_PROVIDER KEYCLOAK_URL="${KEYCLOAK_URL:-}"

    if [[ "$AUTH_PROVIDER" != "keycloak" ]]; then
        AUTH_SKIP_REASON="identity.provider=${AUTH_PROVIDER}, not keycloak"
        return 1
    fi
    # An external URL that is not this cluster's in-namespace Service means the
    # operator brought their own Keycloak — deploying ours would shadow it.
    if [[ -n "$KEYCLOAK_URL" && "$KEYCLOAK_URL" != *"fangorn-auth"* ]]; then
        AUTH_SKIP_REASON="identity.keycloak.url points at an external Keycloak (${KEYCLOAK_URL}); the platform will trust that instead"
        return 1
    fi
    return 0
}

# shellcheck source=_features-lib.sh
source "$_DEPLOY_COMMON_DIR/_features-lib.sh"

# platform_values_files [<values.yaml.tpl>]: the fangorn chart's -f files, one
# per line, in helm's order: on AWS the values template first (the caller passes
# its rendered copy; the raw one carries the same switches), then
# cluster_values_files for CLUSTER_SPEC.
platform_values_files() {
    if [[ "$MODE" == "aws" ]]; then
        echo "${1:-$INFRA_DIR/helm/fangorn/values.yaml.tpl}"
    fi
    cluster_values_files "$INFRA_DIR" "$CLUSTER_SPEC"
}

# The tag a deploy gives a first-party image: an override (PYTHON_IMAGE_TAG /
# UI_IMAGE_TAG) as given, else "latest" as is, else ctx-<content hash>.
# Usage: deployed_image_tag <override> <content hash>
deployed_image_tag() {
    if [[ -n "$1" ]]; then
        echo "$1"
    elif [[ "$2" == latest ]]; then
        echo latest
    else
        echo "ctx-$2"
    fi
}
