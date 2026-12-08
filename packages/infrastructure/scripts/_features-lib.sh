#!/usr/bin/env bash
# Shared reader for the deployment PROFILE: the `features` map and the switches
# beside it in the fangorn chart's values files.
#
# Every layer that has to agree on what runs reads it from the same files:
#   - the Helm charts (fangorn.featureEnabled / gateway.featureEnabled)
#   - install-operators.sh (skip KServe when mlops is off;
#     Spark/Flink when streaming is off)
#   - bundle.sh (a "lite" bundle omits the images/charts a disabled feature
#     needs)
#   - deploy-aws.sh's mirror phase (unmirrored_images in _ecr-lib.sh, through
#     artifact_runs)
#   - the integration suite (fixtures/components.py)
#
# Those files, in helm's -f order, are cluster_values_files for a cluster in
# this repository, or the files a cluster of your own installs the fangorn chart
# with.
#
# Sourcing this file provides:
#   cluster_values_files <infra dir> <spec>
#                                       → config/components.yaml, then
#                                         clusters/<spec>/global.yaml and
#                                         clusters/<spec>/values.yaml where they
#                                         exist, one per line
#   features_block <file>               → prints that file's `features:` block
#   feature_enabled <name>              → 0 if the feature is on, 1 if off
#   values_get <path>, values_bool <path> <default>, values_string <path>
#                                       → a value from the merged values files
#   artifact_feature <artifact>         → prints the feature an image/chart needs
#                                         ("" = core, always shipped)
#   artifact_in_profile <artifact> <p>  → 0 if this artifact belongs in a bundle
#                                         built for profile <p> ("" | lite | full)
#   artifact_runs <artifact>            → 0 if a deploy with these files runs it:
#                                         its feature, and for Flink and Spark the
#                                         chart's own switch
#   features_values_files <infra dir>   → FEATURES_FILES for the values files on
#                                         stdin: the fangorn chart's values.yaml
#                                         first, as helm puts it under them
#
# The readers merge the files of the caller's FEATURES_FILES array with yq the
# way Helm does: the first YAML document of each, later files winning. Fill it
# from features_values_files, so every reader starts from the chart's defaults.
#
# Semantics (match fangorn.featureEnabled in the charts — default ON, so a
# config that names no features, or names a feature with no `enabled`, is
# treated as fully enabled):
#   - key absent               → ON
#   - key present, no `enabled` → ON
#   - `enabled: true`           → ON
#   - `enabled: false`          → OFF
#   - any other `enabled`       → an error naming the key

cluster_values_files() {
    local infra="$1" spec="$2" file
    echo "$infra/config/components.yaml"
    for file in "$infra/clusters/$spec/global.yaml" "$infra/clusters/$spec/values.yaml"; do
        [[ -f "$file" ]] && echo "$file"
    done
    return 0
}

features_values_files() {
    echo "$1/helm/fangorn/values.yaml"
    cat
}

# features_block <file> — the top-level `features:` block of <file>, header
# included, or nothing when the file or the block is absent. The block ends at
# the next line that starts in column 0 and is not a comment.
#
# Printed verbatim so the output is a valid values file in its own right: that is
# how helm-deploy-gateway.sh hands the platform profile to the gateway chart
# WITHOUT the rest of the overlay, whose other keys mean different things there.
features_block() {
    local file="$1"
    [[ -f "$file" ]] || return 0

    awk '
        /^features:[[:space:]]*$/ { inblock=1; print; next }
        inblock && /^[^[:space:]#]/ { inblock=0 }
        inblock { print }
    ' "$file"
}

# The values files the readers below merge: the caller's FEATURES_FILES.
_features_files() {
    local file
    if ! declare -p FEATURES_FILES &> /dev/null; then
        echo "ERROR: set FEATURES_FILES to the fangorn chart's values files first" >&2
        return 1
    fi
    for file in ${FEATURES_FILES[@]+"${FEATURES_FILES[@]}"}; do echo "$file"; done
}

# values_get <path> — the value at the yq <path> once the files are merged as
# helm merges them (the first YAML document of each, later files winning), or
# "null" when none of them sets it.
values_get() {
    local -a files=()
    local listed file
    listed="$(_features_files)" || return 1
    while IFS= read -r file; do
        [[ -n "$file" ]] && files+=("$file")
    done <<< "$listed"
    [[ ${#files[@]} -eq 0 ]] && { echo null; return 0; }
    yq eval-all -o=json -I=0 \
        "select(document_index == 0) | . as \$f ireduce ({}; . * \$f) | $1" "${files[@]}"
}

# values_bool <path> <default> — "true" or "false" for a boolean switch, the
# default when no file sets it. Anything else is an error naming the key: a
# quoted "false" is a string, which helm would read as on.
values_bool() {
    local value
    value="$(values_get "$1")" || return 1
    case "$value" in
        true|false) echo "$value" ;;
        null)       echo "$2" ;;
        *)
            echo "ERROR: ${1#.} must be true or false, not '$value'" >&2
            return 1
            ;;
    esac
}

# values_string <path> — the string at <path>, or nothing when no file sets it.
# Anything that is not a string is an error naming the key.
values_string() {
    local value
    value="$(values_get "$1")" || return 1
    case "$value" in
        null) ;;
        \"*) yq -p=json -o=yaml '.' <<< "$value" ;;
        *)
            echo "ERROR: ${1#.} must be a string, not $value" >&2
            return 1
            ;;
    esac
}

# feature_enabled <name> — is subsystem <name> on? On unless the files set
# features.<name>.enabled to false, as fangorn.featureEnabled decides.
feature_enabled() {
    local value
    value="$(values_bool ".features.$1.enabled" true)" || exit 1
    [[ "$value" == "true" ]]
}

# artifact_feature <name> — which subsystem feature an image/chart belongs to.
# Prints the feature name, or "" for a core artifact that always ships. Globs
# cover whole families so a new kserve/spark image is classified automatically.
# Covers operator images (kserve-*, kube-rbac-proxy, spark-operator-*,
# flink-operator), operator charts (kserve-*, spark-operator,
# flink-kubernetes-operator), and first-party images (predictor, spark, flink).
# cert-manager is core here: the OpenTelemetry Operator, which installs in every
# profile, takes its webhook certificate from it.
artifact_feature() {
    case "$1" in
        kserve*|predictor|kube-rbac-proxy)  echo "mlops" ;;
        spark*|flink*)      echo "streaming" ;;
        *)                  echo "" ;;
    esac
}

# artifact_in_profile <name> <profile> — should this artifact go in a bundle
# built for <profile>? --profile wins; an empty profile reads the features map
# from FEATURES_FILES, the files the deploy reads, so bundle and deploy agree.
#   lite → mlops + streaming artifacts dropped (core kept)
#   full → everything
artifact_in_profile() {
    local name="$1" profile="$2" feat
    feat="$(artifact_feature "$name")"
    [[ -z "$feat" ]] && return 0
    case "$profile" in
        lite) [[ "$feat" != "mlops" && "$feat" != "streaming" ]] ;;
        full) return 0 ;;
        *)    feature_enabled "$feat" ;;
    esac
}

# artifact_runs <name> — does a deploy with FEATURES_FILES run this image or
# chart? Its feature must be on, and Flink's and Spark's artifacts also need
# the chart's own switch (flinkStreaming / sparkCompaction, off unless set).
artifact_runs() {
    local switch value
    artifact_in_profile "$1" "" || return 1
    case "$1" in
        flink*) switch=.flinkStreaming.enabled ;;
        spark*) switch=.sparkCompaction.enabled ;;
        *) return 0 ;;
    esac
    value="$(values_bool "$switch" false)" || exit 1
    [[ "$value" == "true" ]]
}
