#!/usr/bin/env bash
# Verify the per-env ECR mirror holds every pinned operator chart and image.
#
# Usage:
#   ./packages/infrastructure/scripts/verify-ecr-mirror.sh <env-name>
#
# Read-only: it only calls `aws ecr describe-images`, and never mirrors. CI
# mirrors in its own job (mirror:operators / patch:mirror:operators) and a hand
# deploy mirrors with mirror-charts.sh / mirror-base-images.sh; this check runs
# at the start of install-operators.sh (both paths) so a missing chart or image
# fails up front with the full list, instead of deep inside the operator install.
#
# What it checks is exactly what the mirror scripts push: every row of
# operator-charts.manifest and operator-images.manifest, loaded by
# _manifest-lib.sh (the same loader mirror-*.sh use), under the same names
# (its ecr_* helpers, which the mirror scripts push with):
#   chart  → fangorn-<env>-helm/<name>:<version, + as _>   (mirror-charts.sh)
#   image  → fangorn-<env>/<ecr_repo>:<tag>                (mirror-base-images.sh)
# Rows installed only locally (valkey-operator) are mirrored on AWS too, so they
# are checked too: a mirror run that cannot push them fails the same way.
# Rows of a subsystem the deployment profile turns off (kserve* → mlops,
# spark*/flink* → streaming; artifact_in_profile in _features-lib.sh) are not
# checked: install-operators.sh does not install them and an air-gapped bundle
# (bundle.sh) does not carry them, so install.sh never pushes them.
#
# Environment variables:
#   MODE          - local skips the check (local pulls from upstream); default aws
#   AWS_REGION    - region of the ECR registry (AWS_DEFAULT_REGION is accepted)
#   ECR_REGISTRY  - optional: the registry install-operators.sh pulls from; its
#                   account prefix selects the registry to check
#   AWS_ACCOUNT   - optional: registry account when ECR_REGISTRY is unset
#                   (otherwise the caller's account, as `aws ecr` defaults)
#   FEATURES_OVERLAY - the cluster overlay whose `features` map picks the
#                   profile, merged over components.yaml and the overlay's
#                   global.yaml (install-operators.sh passes it); when unset,
#                   clusters/${CLUSTER_SPEC:-<env-name>}/values.yaml, and with
#                   no such overlay every row is checked
#
# Exit status: 0 when every item is present; 1 when any is missing or could not
# be checked (nothing is tolerated: an unverified item is reported, not assumed).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSIONS_FILE="$SCRIPT_DIR/../operator-versions.env"

if [[ "${MODE:-aws}" == "local" ]]; then
    echo "ECR mirror check skipped (MODE=local pulls operators from upstream)."
    exit 0
fi

ENV_NAME="${1:-}"
if [[ -z "$ENV_NAME" ]]; then
    echo "Usage: $0 <env-name>" >&2
    exit 1
fi

REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-}}"
if [[ -z "$REGION" ]]; then
    echo "ERROR: AWS_REGION (or AWS_DEFAULT_REGION) is required (no default region)" >&2
    exit 1
fi

if [[ ! -f "$VERSIONS_FILE" ]]; then
    echo "Error: $VERSIONS_FILE not found" >&2
    exit 1
fi
# shellcheck source=../operator-versions.env
source "$VERSIONS_FILE"
# shellcheck source=_manifest-lib.sh
source "$SCRIPT_DIR/_manifest-lib.sh"
# shellcheck source=_features-lib.sh
source "$SCRIPT_DIR/_features-lib.sh"

# The deployment profile install-operators.sh installs for. Without a known
# overlay nothing is skipped: an unverified row is reported, never assumed.
CHECK_EVERY_ROW=false
if [[ -z "${FEATURES_OVERLAY:-}" ]]; then
    FEATURES_OVERLAY="$SCRIPT_DIR/../clusters/${CLUSTER_SPEC:-$ENV_NAME}/values.yaml"
    [[ -f "$FEATURES_OVERLAY" ]] || CHECK_EVERY_ROW=true
fi
# The files the features are merged from, in helm's order (FEATURES_FILES, read
# by _features-lib.sh): the fangorn chart's defaults, components.yaml, then the
# overlay's global.yaml when there is one and the overlay itself.
FEATURES_FILES=()
while IFS= read -r file; do FEATURES_FILES+=("$file"); done < <(
    {
        echo "$SCRIPT_DIR/../config/components.yaml"
        _global="$(dirname "$FEATURES_OVERLAY")/global.yaml"
        [[ -f "$_global" ]] && echo "$_global"
        [[ -f "$FEATURES_OVERLAY" ]] && echo "$FEATURES_OVERLAY"
        true
    } | features_values_files "$SCRIPT_DIR/.."
)

# is_installed <name> — does this deploy's profile install the row's subsystem?
SKIPPED=()
is_installed() {
    [[ "$CHECK_EVERY_ROW" == "true" ]] && return 0
    artifact_in_profile "$1" "" && return 0
    SKIPPED+=("$1 ($(artifact_feature "$1") off)")
    return 1
}

REGISTRY_ARGS=()
if [[ -n "${ECR_REGISTRY:-}" ]]; then
    REGISTRY_ARGS=(--registry-id "${ECR_REGISTRY%%.*}")
elif [[ -n "${AWS_ACCOUNT:-}" ]]; then
    REGISTRY_ARGS=(--registry-id "$AWS_ACCOUNT")
fi

# Every expected item as "kind|name|repo|tag".
ITEMS=()
for entry in "${CHARTS[@]}"; do
    name="${entry%%|*}"
    is_installed "$name" || continue
    ITEMS+=("chart|$name|$(ecr_chart_repo "$ENV_NAME" "$name")|$(ecr_chart_tag "$(chart_version "$name")")")
done
for entry in "${IMAGES[@]}"; do
    name="${entry%%|*}"
    is_installed "$name" || continue
    # The tag the mirror pushed: an image Fangorn rebuilds is in ECR under its
    # ship tag (image_ship_tag), never its upstream tag. Resolved apart so a
    # failure stops the check rather than checking an empty tag.
    tag="$(image_ship_tag "$name")" || exit 1
    ITEMS+=("image|$name|$(ecr_image_repo "$ENV_NAME" "$(image_ecr_repo "$name")")|${tag}")
done

# Fields of an item, by parameter expansion (no subshell per lookup).
_item_repo() { local r="${1%|*}"; ITEM_REPO="${r##*|}"; }

# Distinct repositories, in manifest order (bash 3.2: no associative arrays).
REPOS=()
for item in "${ITEMS[@]}"; do
    _item_repo "$item"
    repo="$ITEM_REPO"
    seen=false
    for r in "${REPOS[@]+"${REPOS[@]}"}"; do
        [[ "$r" == "$repo" ]] && { seen=true; break; }
    done
    [[ "$seen" == "true" ]] || REPOS+=("$repo")
done

MISSING=()      # "kind|name|repo:tag|reason"
UNVERIFIED=()   # "kind|name|repo:tag|error"
MISSING_CHARTS=0
MISSING_IMAGES=0

# describe_tags <repo> <tag>... — prints the tags ECR reports for <repo> among
# those asked for; fails with the aws error on stderr.
describe_tags() {
    local repo="$1"
    shift
    local -a ids=()
    local t
    for t in "$@"; do ids+=("imageTag=$t"); done
    aws ecr describe-images --region "$REGION" \
        ${REGISTRY_ARGS[@]+"${REGISTRY_ARGS[@]}"} \
        --repository-name "$repo" --image-ids "${ids[@]}" \
        --query 'imageDetails[].imageTags[]' --output text
}

_record() {
    local list="$1" item="$2" reason="$3" kind name repo tag
    IFS='|' read -r kind name repo tag <<< "$item"
    if [[ "$list" == "missing" ]]; then
        MISSING+=("$kind|$name|$repo:$tag|$reason")
        if [[ "$kind" == "chart" ]]; then
            MISSING_CHARTS=$((MISSING_CHARTS + 1))
        else
            MISSING_IMAGES=$((MISSING_IMAGES + 1))
        fi
    else
        UNVERIFIED+=("$kind|$name|$repo:$tag|$reason")
    fi
}

# check_repo <repo> <item>... — one describe-images call for every tag pinned in
# <repo>; per-tag calls only to attribute a not-found among several tags.
check_repo() {
    local repo="$1"
    shift
    local -a items=("$@") tags=()
    local item out err rc found t
    for item in "${items[@]}"; do tags+=("${item##*|}"); done

    err="$(mktemp)"
    rc=0
    out="$(describe_tags "$repo" "${tags[@]}" 2>"$err")" || rc=$?
    local msg
    msg="$(head -n 3 "$err" | tr '\n' ' ')"
    rm -f "$err"

    if [[ "$rc" -eq 0 ]]; then
        for item in "${items[@]}"; do
            found=false
            for t in $out; do
                [[ "$t" == "${item##*|}" ]] && { found=true; break; }
            done
            [[ "$found" == "true" ]] || _record missing "$item" "tag not found"
        done
    elif [[ "$msg" == *RepositoryNotFoundException* ]]; then
        for item in "${items[@]}"; do _record missing "$item" "repository missing"; done
    elif [[ "$msg" == *ImageNotFoundException* && "${#items[@]}" -eq 1 ]]; then
        _record missing "${items[0]}" "tag not found"
    elif [[ "$msg" == *ImageNotFoundException* ]]; then
        for item in "${items[@]}"; do check_repo "$repo" "$item"; done
    else
        for item in "${items[@]}"; do _record unverified "$item" "${msg:-aws exit $rc}"; done
    fi
}

for repo in "${REPOS[@]}"; do
    group=()
    for item in "${ITEMS[@]}"; do
        _item_repo "$item"
        [[ "$ITEM_REPO" == "$repo" ]] && group+=("$item")
    done
    check_repo "$repo" "${group[@]}"
done

if [[ "${#SKIPPED[@]}" -gt 0 ]]; then
    echo "Not checked (subsystem off in this deploy's profile): ${SKIPPED[*]}"
fi
if [[ "${#MISSING[@]}" -eq 0 && "${#UNVERIFIED[@]}" -eq 0 ]]; then
    echo "ECR mirror for '${ENV_NAME}' is complete: ${#ITEMS[@]} chart(s) and image(s) checked."
    exit 0
fi

{
    echo "ERROR: the ECR mirror for '${ENV_NAME}' (${REGION}) is not ready for the operator install."
    if [[ "${#MISSING[@]}" -gt 0 ]]; then
        echo ""
        echo "  Missing (${#MISSING[@]}):"
        for line in "${MISSING[@]}"; do
            IFS='|' read -r kind name ref reason <<< "$line"
            printf '    %-5s %-30s %s  (%s)\n' "$kind" "$name" "$ref" "$reason"
        done
    fi
    if [[ "${#UNVERIFIED[@]}" -gt 0 ]]; then
        echo ""
        echo "  Could not check (${#UNVERIFIED[@]}) — credentials or ecr:DescribeImages permission?"
        for line in "${UNVERIFIED[@]}"; do
            IFS='|' read -r kind name ref reason <<< "$line"
            printf '    %-5s %-30s %s  (%s)\n' "$kind" "$name" "$ref" "$reason"
        done
    fi
    echo ""
    echo "  Mirror, then re-run the deploy:"
    if [[ "$MISSING_CHARTS" -gt 0 || "${#UNVERIFIED[@]}" -gt 0 ]]; then
        echo "    AWS_REGION=${REGION} ./packages/infrastructure/scripts/mirror-charts.sh ${ENV_NAME} all"
    fi
    if [[ "$MISSING_IMAGES" -gt 0 || "${#UNVERIFIED[@]}" -gt 0 ]]; then
        echo "    AWS_REGION=${REGION} ./packages/infrastructure/scripts/mirror-base-images.sh ${ENV_NAME} all"
    fi
    echo "  In CI, run the pipeline mirror job (mirror:operators / patch:mirror:operators) first."
    echo "  An ECR repository that is missing outright is created by CDK (ecr-stack.ts):"
    echo "  run the cdk phase before mirroring."
} >&2
exit 1
