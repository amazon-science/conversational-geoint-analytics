#!/usr/bin/env bash
# Install the cluster operators. MODE says which kind of cluster:
#
#   MODE=local   any cluster that is not EKS: make dev's k3s (from
#                `make infrastructure`), or a cluster of your own
#   MODE=aws     EKS, from the environment's ECR (the default; deploy-aws.sh
#                and the pipelines run it)
#
# Which operators install follows the fangorn chart's values files: features,
# flinkStreaming and sparkCompaction. Their global.imagePullSecrets[0] goes on
# every operator pod, and on MODE=local their global.imageRegistry is where the
# operator images and charts come from (each chart's public image and
# repository when it is unset). The files are the ones helm-deploy-fangorn.sh
# passes, unless --values names others.
#
# Every operator follows the same scheme: its chart from chart_url/pull_chart,
# its images from IMAGE_PREFIX at their operator-images.manifest paths, and
# PULL_SECRET through the chart's own pull-secret value. That includes the ones
# only this fork installs: CloudNativePG and the Keycloak Operator (locally, and
# on EKS only with the in-cluster Keycloak), the Valkey Operator (locally only),
# and the OpenTelemetry, Grafana and Fluent Operators (everywhere).
# keycloak-operator.sh, which applies manifests rather than a chart, takes
# IMAGE_PREFIX and PULL_SECRET from this script.
#
# Operator versions live in operator-versions.env (single source). Adding or
# bumping an operator means editing that file plus this script — never the
# Makefile.
#
# Usage:
#   # make dev's k3s:
#   MODE=local ./packages/infrastructure/scripts/install-operators.sh
#
#   # EKS:
#   TARGET=integ ./packages/infrastructure/scripts/install-operators.sh
#
#   # A cluster of your own, with the files you install the fangorn chart with
#   # (docs/deployment/own-cluster.md):
#   MODE=local ./packages/infrastructure/scripts/install-operators.sh \
#       --values packages/infrastructure/config/components.yaml \
#       --values site/global.yaml --values site/fangorn.values.yaml
#
# Options:
#   --values <file>       Repeatable. The fangorn chart's values files, in helm's
#                         -f order, in place of the ones helm-deploy-fangorn.sh
#                         passes.
#   --registry <registry> In place of the files' global.imageRegistry
#                         (MODE=local only).
#   --pull-secret <name>  In place of the files' global.imagePullSecrets[0].name.
#                         The secret must already exist in each namespace an
#                         operator installs into (fangorn-gateway,
#                         fangorn-infrastructure, fangorn-auth with the
#                         in-cluster Keycloak, fangorn-mlops with mlops). The
#                         Envoy proxy pod takes its pull secret from the gateway
#                         chart instead.
#   --charts <source>     Where the charts come from: a directory of
#                         <chart>-<version>.tgz files (the operators bundle's
#                         charts/), or an oci:// repository holding
#                         <source>/<chart>. By default the environment's ECR on
#                         EKS, and elsewhere oci://<registry>-helm, where
#                         `install.sh --registry` pushes them, or each chart's
#                         public repository when there is no registry.
#
# Environment:
#   CRD_SETTLE_TIMEOUT — how long to wait for a terminating CRD to finish
#                        deleting before failing the install (default: 5m)

set -euo pipefail

CRD_SETTLE_TIMEOUT="${CRD_SETTLE_TIMEOUT:-5m}"

need_value() {
    if [[ -z "${2:-}" ]]; then
        echo "ERROR: $1 needs a value" >&2
        exit 1
    fi
}

REGISTRY=""
PULL_SECRET=""
CHART_SOURCE=""
USER_VALUES=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --registry)    need_value "$@"; REGISTRY="${2%/}"; shift 2 ;;
        --pull-secret) need_value "$@"; PULL_SECRET="$2"; shift 2 ;;
        --charts)      need_value "$@"; CHART_SOURCE="${2%/}"; shift 2 ;;
        --values)      need_value "$@"; USER_VALUES+=("$2"); shift 2 ;;
        -h|--help)
            awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"
            exit 0
            ;;
        *) echo "ERROR: unknown argument '$1' (see --help)" >&2; exit 1 ;;
    esac
done

case "$CHART_SOURCE" in
    ""|oci://*) ;;
    *://*)
        echo "ERROR: --charts takes a directory or an oci:// registry, not $CHART_SOURCE" >&2
        exit 1
        ;;
    *)
        if [[ ! -d "$CHART_SOURCE" ]]; then
            echo "ERROR: --charts $CHART_SOURCE is not a directory" >&2
            exit 1
        fi
        CHART_SOURCE="$(cd "$CHART_SOURCE" && pwd)"
        ;;
esac
for file in ${USER_VALUES[@]+"${USER_VALUES[@]}"}; do
    if [[ ! -f "$file" ]]; then
        echo "ERROR: --values $file does not exist" >&2
        exit 1
    fi
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_deploy-common.sh
source "$SCRIPT_DIR/_deploy-common.sh"
# shellcheck source=_diagnose-lib.sh
source "$SCRIPT_DIR/_diagnose-lib.sh"
# shellcheck source=_ecr-lib.sh
source "$SCRIPT_DIR/_ecr-lib.sh"
# shellcheck source=_features-lib.sh
source "$SCRIPT_DIR/_features-lib.sh"
# shellcheck source=_manifest-lib.sh
source "$SCRIPT_DIR/_manifest-lib.sh"

if [[ "$MODE" == "aws" && -n "$REGISTRY" ]]; then
    echo "ERROR: EKS installs from its own ECR; --registry is for MODE=local" >&2
    exit 1
fi

# The fangorn chart's values files, under its own defaults, in helm's -f order.
FEATURES_FILES=()
while IFS= read -r file; do FEATURES_FILES+=("$file"); done < <(
    if [[ ${#USER_VALUES[@]} -gt 0 ]]; then
        printf '%s\n' "${USER_VALUES[@]}"
    else
        platform_values_files
    fi | features_values_files "$INFRA_DIR"
)

feature_enabled mlops && MLOPS=true || MLOPS=false
# CloudNativePG and the Keycloak Operator: always on MODE=local, on MODE=aws only
# when the environment runs the in-cluster Keycloak (auth_in_cluster_keycloak,
# the decision helm-deploy-auth.sh makes; it sets AUTH_SKIP_REASON otherwise).
if [[ "$MODE" == "local" ]] || auth_in_cluster_keycloak; then
    IN_CLUSTER_AUTH=true
else
    IN_CLUSTER_AUTH=false
fi
artifact_runs flink-kubernetes-operator && FLINK=true || FLINK=false
artifact_runs spark-operator && SPARK=true || SPARK=false
PULL_SECRET="${PULL_SECRET:-$(values_string '.global.imagePullSecrets[0].name')}"

# Where the operator images come from: the environment's ECR on EKS, else the
# registry the values name. Empty leaves each chart's public image.
if [[ "$MODE" == "aws" ]]; then
    IMAGE_PREFIX="$(fangorn_image_prefix "$ECR_REGISTRY" "$TARGET")"
else
    IMAGE_PREFIX="${REGISTRY:-$(values_string .global.imageRegistry)}"
fi
if [[ "$IMAGE_PREFIX" == *://* ]]; then
    echo "ERROR: the image registry is a host[/path], as install.sh --registry takes, not $IMAGE_PREFIX" >&2
    exit 1
fi
# An image Fangorn rebuilds (docker/third-party/) is in that registry under its
# ship tag (image_ship_tag), which changes whenever its build inputs do. Each
# rebuilt image's tag is --set from it, so a new build is a value change that
# install_operator's skip gate rolls out, and an unchanged one leaves the
# release alone. Resolved here, where a failure stops the install, rather than
# inside a --set where it would become an empty tag.
ENVOY_GATEWAY_SHIP_TAG="$(image_ship_tag envoy-gateway)" || exit 1
CERT_MANAGER_SHIP_TAG="$(image_ship_tag cert-manager-controller)" || exit 1
METRICS_SERVER_SHIP_TAG="$(image_ship_tag metrics-server)" || exit 1
EXTERNAL_DNS_SHIP_TAG="$(image_ship_tag external-dns)" || exit 1
KSERVE_STORAGE_SHIP_TAG="$(image_ship_tag kserve-storage-initializer)" || exit 1
KSERVE_CONTROLLER_SHIP_TAG="$(image_ship_tag kserve-controller)" || exit 1
KUBE_RBAC_PROXY_SHIP_TAG="$(image_ship_tag kube-rbac-proxy)" || exit 1
KSERVE_SKLEARN_SHIP_TAG="$(image_ship_tag kserve-sklearnserver)" || exit 1
FLINK_OPERATOR_SHIP_TAG="$(image_ship_tag flink-operator)" || exit 1
SPARK_OPERATOR_SHIP_TAG="$(image_ship_tag spark-operator-controller)" || exit 1
if [[ -z "$CHART_SOURCE" ]]; then
    if [[ "$MODE" == "aws" ]]; then
        CHART_SOURCE="$ECR_HELM"
    elif [[ -n "$IMAGE_PREFIX" ]]; then
        CHART_SOURCE="$(fangorn_chart_repository_for_prefix "$IMAGE_PREFIX")"
    fi
fi

# ---------------------------------------------------------------------------
# Chart-source resolution: CHART_SOURCE (an oci:// repository or a directory of
# <chart>-<version>.tgz), else the chart's source in operator-charts.manifest.
# ---------------------------------------------------------------------------

# The chart's own name, which registries and the operators bundle use for it.
chart_name() {
    case "$1" in
        envoy-gateway)      echo "gateway-helm" ;;
        envoy-gateway-crds) echo "gateway-crds-helm" ;;
        kserve)             echo "kserve-resources" ;;
        *)                  echo "$1" ;;
    esac
}

# chart_url <operator> <version>: the helm chart for a logical operator name.
chart_url() {
    local op="$1" version="$2"
    if [[ "$MODE" == "aws" && "$op" == "valkey-operator" ]]; then
        echo "ERROR: valkey-operator is local-only — AWS uses ElastiCache Serverless" >&2
        return 1
    fi
    case "$CHART_SOURCE" in
        oci://*) echo "${CHART_SOURCE}/$(chart_name "$op")"; return ;;
        ?*)      echo "${CHART_SOURCE}/$(chart_name "$op")-${version}.tgz"; return ;;
    esac
    case "$op" in
        external-secrets|external-dns|metrics-server)
            echo "ERROR: operator $op is AWS-only (not installed locally)" >&2
            return 1
            ;;
    esac
    chart_source "$(chart_name "$op")"
}

# pull_chart <operator> <version> <dir>: unpack the operator's chart into <dir>.
# A manifest row of type https names a classic Helm repository, not a chart
# reference, so it is pulled by name from that repository.
pull_chart() {
    local chart
    chart="$(chart_url "$1" "$2")" || return 1
    if [[ "$chart" == /*.tgz ]]; then
        tar -xzf "$chart" -C "$3"
    elif [[ -z "$CHART_SOURCE" && "$(chart_type "$(chart_name "$1")")" == https ]]; then
        helm pull "$(chart_name "$1")" --repo "$chart" --version "$2" --untar -d "$3"
    else
        helm pull "$chart" --version "$2" --untar -d "$3"
    fi
}

echo "═══════════════════════════════════════════════════════════════════════════════"
echo "  Operator install — MODE=${MODE}"
echo "═══════════════════════════════════════════════════════════════════════════════"
echo "  TARGET            = $TARGET"
echo "  CLUSTER_SPEC      = $CLUSTER_SPEC"
if [[ "$MODE" == "aws" ]]; then
    echo "  AWS_ACCOUNT       = $AWS_ACCOUNT"
    echo "  AWS_DEFAULT_REGION= $AWS_DEFAULT_REGION"
fi
echo "  values            = ${FEATURES_FILES[*]:1}"
[[ -n "$IMAGE_PREFIX" ]] && echo "  images from       = $IMAGE_PREFIX"
[[ -n "$CHART_SOURCE" ]] && echo "  charts from       = $CHART_SOURCE"
[[ -n "$PULL_SECRET" ]] && echo "  pull secret       = $PULL_SECRET"
echo "═══════════════════════════════════════════════════════════════════════════════"

# Every chart and image the mirror pushes, except subsystems the profile turns
# off, must already be in the ECR mirror.
# Checked here, before anything is installed, so a missing pin fails with the
# full list and the mirror command rather than partway through the install.
# Read-only (it never mirrors); skips itself on MODE=local.
AWS_REGION="${AWS_DEFAULT_REGION:-}" FEATURES_OVERLAY="$INFRA_DIR/clusters/${CLUSTER_SPEC}/values.yaml" \
    bash "$SCRIPT_DIR/verify-ecr-mirror.sh" "$TARGET"

if [[ "$MODE" == "aws" && "$CHART_SOURCE" == "$ECR_HELM" ]]; then
    aws ecr get-login-password --region "$AWS_DEFAULT_REGION" | \
        helm registry login --username AWS --password-stdin "$ECR_REGISTRY"
fi

# Fail now rather than after a helm wait on pods stuck in ImagePullBackOff:
# the secret must be in every namespace an operator below installs into.
if [[ -n "$PULL_SECRET" ]]; then
    # fangorn-infrastructure always: cert-manager and the OpenTelemetry, Grafana
    # and Fluent Operators install there in every profile.
    secret_namespaces=(fangorn-gateway fangorn-infrastructure)
    [[ "$IN_CLUSTER_AUTH" == "true" ]] && secret_namespaces+=(fangorn-auth)
    [[ "$MLOPS" == "true" ]] && secret_namespaces+=(fangorn-mlops)
    for ns in "${secret_namespaces[@]}"; do
        if ! found="$(kubectl get secret "$PULL_SECRET" -n "$ns" -o name 2>&1)"; then
            if [[ "$found" != *NotFound* ]]; then
                echo "ERROR: cannot read secret ${PULL_SECRET} in ${ns}: ${found}" >&2
                exit 1
            fi
            echo "ERROR: pull secret ${PULL_SECRET} does not exist in namespace ${ns}. Create it:" >&2
            echo "         kubectl create namespace ${ns} --dry-run=client -o yaml | kubectl apply -f -" >&2
            echo "         kubectl create secret docker-registry ${PULL_SECRET} -n ${ns} \\" >&2
            echo "           --docker-server=<registry host> --docker-username=<user> --docker-password=<password>" >&2
            exit 1
        fi
    done
fi

# ---------------------------------------------------------------------------
# install_operator helper.
#
# Tracks releases applied this run (vs skipped) in a colon-delimited string
# so --force-after can express dependent-chart relationships. Bash 3.2-safe
# (no associative arrays).
#
# Usage: install_operator <release> <namespace> <chart> <version> [opts + helm args]
#
# Options consumed before forwarding to helm:
#   --force-after <release>   Bypass the version-match skip if <release> was
#                             applied (not skipped) earlier in this run.
#                             Use for CRD-controller pairs (kserve-crd → kserve).
#   --pull-secret-key <key>   The chart's own pull-secret value; with
#                             --pull-secret, <key>[0].name is set to it.
#   --pull-secret-list <key>  The same for a chart whose value is a list of
#                             names, not of {name:}: <key>[0] is set to it.
#
# Behavior:
#   - Skips when the release is at <version> AND every value this run would
#     `--set` is already the deployed value (sets OPERATOR_SKIPPED=1)
#   - Otherwise checks that the release's CRDs are still on-cluster
#   - Upgrades in place when the chart version or a `--set` value differs;
#     uninstalls first only when the release is not deployed, a release CRD is
#     missing, or a `--force-after` dependency was applied
#   - Records the release as applied (visible to operator_applied / --force-after)
#   - Dumps pod/event diagnostics on failure
# ---------------------------------------------------------------------------
OPERATOR_APPLIED=":"
operator_applied() { [[ "$OPERATOR_APPLIED" == *":$1:"* ]]; }
_record_applied()  { OPERATOR_APPLIED="${OPERATOR_APPLIED}$1:"; }

# changed_set_value <release> <namespace> [helm args...]
#
# Prints the first `--set` key whose deployed value is not what this run would
# give it, or nothing when the release already carries exactly these values.
# Matching on chart version alone defers every other kind of change — an image
# tag, a flag, a mirrored repository — until some unrelated version bump
# upgrades the release, which then applies all of them at once.
#
# The deployed values are read back from the release, so nothing has to be
# recorded and a release changed out of band is seen too. Anything that cannot be
# compared counts as changed: a needless `helm upgrade` costs one revision, and a
# change that silently fails to reach the cluster costs an outage.
changed_set_value() {
    local release="$1" ns="$2"
    shift 2

    local deployed
    deployed=$(helm get values "$release" -n "$ns" -o json 2>/dev/null || true)
    [[ -z "$deployed" ]] && deployed="null"

    local pair key want answer status value path desired_paths=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --set|--set-string) pair="${2:-}"; shift 2 ;;
            --set=*|--set-string=*) pair="${1#*=}"; shift ;;
            *) shift; continue ;;
        esac
        [[ "$pair" == *=* ]] || { echo "${pair:-a --set with no value}"; return 0; }
        key="${pair%%=*}"
        want="${pair#*=}"
        # `{a,b}` is helm's list syntax; the comparison below joins a deployed
        # list the same way. `\,` and `\\` are helm's escapes, undone so the
        # literal is what the release actually stores.
        [[ "$want" == \{*\} ]] && want="${want:1:${#want}-2}"
        want="${want//\\,/,}"
        want="${want//\\\\/\\}"

        # status, value and resolved path, separated by US (0x1f). Not a tab: bash
        # treats whitespace separators specially and collapses the empty value
        # field that a status carrying no value leaves. The status keeps "the
        # deployed value is the string 'absent'" distinguishable from "there is no
        # deployed value"; the path is reused below.
        answer=$(jq -r --arg k "$key" '
            def unescape: gsub("\\\\(?<c>.)"; "\(.c)");
            def segment:
                ((capture("^(?<n>[^\\[\\]]+)(\\[(?<i>[0-9]+)\\])?$")) // null) as $m
                | if $m == null then null
                  elif $m.i == null then [$m.n]
                  else [$m.n, ($m.i | tonumber)]
                  end;
            ([$k | scan("(?:\\\\.|[^.])+")] | map(unescape | segment)) as $segs
            | if ($segs | any(. == null)) then "unresolved\u001f\u001f"
              else ($segs | add) as $path
              | (try getpath($path) catch null) as $v
              | (if $v == null then "absent\u001f"
                 elif ($v | type) == "array" then "set\u001f" + ($v | map(tostring) | join(","))
                 elif ($v | type) == "object" then "unresolved\u001f"
                 else "set\u001f" + ($v | tostring)
                 end) + "\u001f" + ($path | tojson)
              end
        ' <<< "$deployed" 2>/dev/null || true)
        IFS=$'\x1f' read -r status value path <<< "$answer"
        desired_paths+="${path}"$'\n'

        # An explicit `null` clears a chart default, which reads back as absent.
        [[ "$want" == "null" && "$status" == "absent" ]] && continue
        [[ "$status" == "set" && "$value" == "$want" ]] || { echo "$key"; return 0; }
    done

    # The other direction. `helm upgrade` REPLACES a release's user values rather
    # than merging them, so a `--set` deleted from this script does change the
    # cluster — and a gate that only looked at the values still listed here would
    # skip that too. A deployed value under one of those paths is covered; one
    # under no path at all is a value this run would drop.
    local orphan
    orphan=$(jq -r --arg paths "$desired_paths" '
        ($paths | split("\n") | map(select(length > 0) | fromjson)) as $desired
        # NOT paths(scalars): that uses the leaf VALUE as the condition, so it
        # drops every `false` and `null` — exactly the values a `--set` clears.
        | [paths(type != "object" and type != "array")]
        | map(. as $leaf | select(any($desired[]; . as $d | $leaf[0:($d | length)] == $d) | not))
        | (first // empty)
        | map(tostring)
        | join(".")
    ' <<< "$deployed" 2>/dev/null || true)
    [[ -n "$orphan" ]] && { echo "${orphan} (deployed, no longer set)"; return 0; }
    return 0
}

# Fail unless a Deployment's running containers carry every given flag, naming
# the ones that are missing. The values a release records are not evidence the
# container got them — a chart whose key for a flag changed shape installs
# cleanly without it — so this reads the live pod spec, once, and matches each
# flag as a fixed string.
assert_container_args() {
    local deployment="$1" namespace="$2"
    shift 2
    local args flag
    local missing=()
    args="$(kubectl get deployment "$deployment" -n "$namespace" \
        -o jsonpath='{.spec.template.spec.containers[*].args}' 2>/dev/null)" || args=""
    for flag in "$@"; do
        [[ "$args" == *"$flag"* ]] || missing+=("$flag")
    done
    if [[ ${#missing[@]} -gt 0 ]]; then
        echo "ERROR: deployment/${deployment} in ${namespace} is running without:" >&2
        printf '         %s\n' ${missing[@]+"${missing[@]}"} >&2
        return 1
    fi
    return 0
}

# Print "<hostname> <zone-id>" for the Route 53 zone external-dns manages, from
# the deployment config's edge contract (FANGORN_EDGE, exported by
# _deploy-common.sh). Prints nothing when the edge does not declare Route 53
# DNS; fails when it does but names no hostname or zone, since external-dns
# would then manage no record or be pinned to no zone.
external_dns_zone() {
    local edge="${FANGORN_EDGE:-}"
    local mode host zone
    [[ -n "$edge" ]] || return 0
    if ! mode="$(jq -er '.dnsMode // ""' <<< "$edge" 2>/dev/null)"; then
        echo "ERROR: FANGORN_EDGE is not a valid edge document: $edge" >&2
        return 1
    fi
    [[ "$mode" == "route53" ]] || return 0
    host="$(jq -r '.hostname // ""' <<< "$edge")"
    zone="$(jq -r '.hostedZoneId // ""' <<< "$edge")"
    if [[ -z "$host" || -z "$zone" ]]; then
        echo "ERROR: the edge declares dnsMode=route53 but hostname='${host}'" >&2
        echo "       hostedZoneId='${zone}'. Set both under edge: in" >&2
        echo "       config/deployments/${CLUSTER_SPEC:-$TARGET}.yaml." >&2
        return 1
    fi
    echo "$host $zone"
}

# The CRDs a release's manifest carries, one name per line. A release with no
# CRDs prints nothing and succeeds; a manifest helm cannot read is an error.
release_crds() {
    local manifest
    if ! manifest="$(helm get manifest "$1" -n "$2")"; then
        echo "ERROR: cannot read the manifest of release $1 in $2" >&2
        return 1
    fi
    awk '
        /^---/                               { if (crd && name) print name; crd = 0; name = "" }
        /^kind: CustomResourceDefinition$/   { crd = 1 }
        /^metadata:/                         { meta = 1; next }
        meta && /^  name:/ && name == ""     { name = $2; gsub(/"/, "", name) }
        /^[^ ]/                              { meta = 0 }
        END                                  { if (crd && name) print name }
    ' <<< "$manifest"
}

# Wait until none of the given CRDs is terminating, failing if one never goes.
# A CRD being deleted still reads as present and Established, so an install
# that runs meanwhile "succeeds", and the CRD then vanishes under the new
# release.
wait_crds_settled() {
    local crd
    for crd in "$@"; do
        [[ -n "$(kubectl get crd "$crd" -o jsonpath='{.metadata.deletionTimestamp}' 2>/dev/null)" ]] \
            || continue
        echo "  waiting up to ${CRD_SETTLE_TIMEOUT} for terminating CRD ${crd}"
        if ! kubectl wait --for=delete "crd/${crd}" --timeout="$CRD_SETTLE_TIMEOUT"; then
            echo "ERROR: CRD ${crd} is still terminating after ${CRD_SETTLE_TIMEOUT}" >&2
            return 1
        fi
    done
}

# Uninstall a release, then wait for the CRDs it deleted to finish deleting.
uninstall_release() {
    local crds
    crds="$(release_crds "$1" "$2")" || return 1
    helm uninstall "$1" -n "$2" --no-hooks 2>/dev/null || true
    # shellcheck disable=SC2086
    wait_crds_settled $crds || return 1
}

install_operator() {
    local RELEASE="$1" NS="$2" CHART="$3" VERSION="$4"
    shift 4
    OPERATOR_SKIPPED=0

    local force_after=""
    local helm_args=()
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --force-after) force_after="$2"; shift 2 ;;
            --pull-secret-key)
                [[ -n "${PULL_SECRET:-}" ]] && helm_args+=(--set "$2[0].name=${PULL_SECRET}")
                shift 2
                ;;
            --pull-secret-list)
                [[ -n "${PULL_SECRET:-}" ]] && helm_args+=(--set "$2[0]=${PULL_SECRET}")
                shift 2
                ;;
            *)             helm_args+=("$1"); shift ;;
        esac
    done

    local force_reapply=0
    if [[ -n "$force_after" ]] && operator_applied "$force_after"; then
        force_reapply=1
        echo "↻ ${RELEASE}: --force-after ${force_after} (which was applied this run) — bypassing skip"
    fi

    # -a/--all is load-bearing: a default `helm list` only shows
    # deployed/failed releases and HIDES pending-install / pending-upgrade /
    # uninstalling. A pipeline canceled mid-`helm upgrade` leaves the release
    # wedged in pending-*, and Helm then refuses the next upgrade with
    # "another operation (install/upgrade/rollback) is in progress". Without
    # -a we read CURRENT_STATUS="" (looks uninstalled), skip the recovery
    # branch below, and hit that hard error every run. With -a we see the
    # pending state and clear the lock. (Observed on integ: cert-manager stuck
    # after a canceled pipeline → deploy:operators failed on every mainline run.)
    local CURRENT_JSON CURRENT_STATUS CURRENT_CHART
    CURRENT_JSON=$(helm list -a -n "$NS" -f "^${RELEASE}\$" -o json 2>/dev/null || echo "[]")
    CURRENT_STATUS=$(echo "$CURRENT_JSON" | jq -r '.[0].status // ""')
    CURRENT_CHART=$(echo "$CURRENT_JSON" | jq -r '.[0].chart // ""')

    # A release stuck in a pending-* (or uninstalling) state holds Helm's
    # operation lock; neither the skip nor the plain upgrade path can proceed.
    # Clear it first: roll back to the last deployed revision if one exists,
    # else uninstall. Then fall through to the normal (re)install below with a
    # clean slate.
    case "$CURRENT_STATUS" in
        pending-install | pending-upgrade | pending-rollback | uninstalling)
            echo "⚠ ${RELEASE} stuck in ${CURRENT_STATUS} — clearing Helm operation lock"
            if helm rollback "$RELEASE" -n "$NS" --wait --timeout 2m 2>/dev/null; then
                echo "  rolled ${RELEASE} back to its last deployed revision"
            else
                echo "  no revision to roll back to — uninstalling ${RELEASE}"
                uninstall_release "$RELEASE" "$NS" || return 1
            fi
            # Re-read post-recovery so the branches below act on the true state.
            CURRENT_JSON=$(helm list -a -n "$NS" -f "^${RELEASE}\$" -o json 2>/dev/null || echo "[]")
            CURRENT_STATUS=$(echo "$CURRENT_JSON" | jq -r '.[0].status // ""')
            CURRENT_CHART=$(echo "$CURRENT_JSON" | jq -r '.[0].chart // ""')
            ;;
    esac

    # Why this run has to reach the cluster, decided ONCE — an empty reason is the
    # only thing that permits the skip below, so the gate, the line it logs and
    # the uninstall decision after it all read the same facts.
    local chart_matches=0 reapply_reason="" changed_value=""
    [[ "$CURRENT_CHART" == *"${VERSION}" ]] && chart_matches=1
    if [[ "$force_reapply" -eq 1 ]]; then
        reapply_reason="dependency ${force_after} changed"
    elif [[ "$CURRENT_STATUS" != "deployed" ]]; then
        reapply_reason="release is ${CURRENT_STATUS:-not installed}"
    elif [[ "$chart_matches" -eq 0 ]]; then
        reapply_reason="chart ${CURRENT_CHART} → ${VERSION}"
    else
        changed_value="$(changed_set_value "$RELEASE" "$NS" ${helm_args[@]+"${helm_args[@]}"})"
        [[ -n "$changed_value" ]] && reapply_reason="${changed_value} differs from the deployed value"
    fi

    if [[ -z "$reapply_reason" ]]; then
        local missing_crd="" release_crd_names crd_name
        release_crd_names="$(release_crds "$RELEASE" "$NS")" || return 1
        for crd_name in $release_crd_names; do
            if ! kubectl get crd "$crd_name" &>/dev/null; then
                missing_crd="$crd_name"
                break
            fi
        done
        if [[ -n "$missing_crd" ]]; then
            echo "⚠ ${RELEASE} at ${VERSION} but CRD ${missing_crd} missing — reinstalling"
            uninstall_release "$RELEASE" "$NS" || return 1
        else
            echo "✓ ${RELEASE} already at ${VERSION} — skipping"
            OPERATOR_SKIPPED=1
            return 0
        fi
    else
        echo "${RELEASE}: ${reapply_reason} — applying"
    fi

    # A changed value or chart version is applied by the upgrade below; these
    # two need the release gone first. A version change is never one of them:
    # uninstalling deletes every CRD the chart templates without a keep policy,
    # and with it every custom resource of that type.
    if [[ "$force_reapply" -eq 1 && "$CURRENT_STATUS" == "deployed" ]]; then
        # Wipe it so the controller comes back fully reconciled — e.g. recreating
        # CRs the dependency's CRD upgrade cascade-deleted.
        echo "  uninstalling first so ${RELEASE} comes back fully reconciled"
        uninstall_release "$RELEASE" "$NS" || return 1
    elif [[ -n "$CURRENT_STATUS" && "$CURRENT_STATUS" != "deployed" ]]; then
        echo "  uninstalling the ${CURRENT_STATUS} release first"
        uninstall_release "$RELEASE" "$NS" || return 1
    fi

    if ! helm upgrade --install "$RELEASE" "$CHART" \
        --version "$VERSION" \
        -n "$NS" --create-namespace \
        ${helm_args[@]+"${helm_args[@]}"}; then
        echo "--- ${RELEASE} install failed — diagnosing ---" >&2
        kubectl get pods -n "$NS" -o wide 2>/dev/null || true
        describe_not_ready_pods "$NS" 25
        kubectl get events -n "$NS" --sort-by='.lastTimestamp' 2>/dev/null | tail -20 >&2
        return 1
    fi

    _record_applied "$RELEASE"
}

# ---------------------------------------------------------------------------
# Temp dirs, removed when the script exits however it exits. One EXIT trap for
# the whole run: a second `trap … EXIT` would replace the first and leak every
# dir it was tracking. Under `set -e` a failing step exits the script without
# reaching an `rm -rf` after it, so the trap is what cleans up on failure.
# ---------------------------------------------------------------------------
_TEMP_DIRS=()
_remove_temp_dirs() {
    local dir
    for dir in ${_TEMP_DIRS[@]+"${_TEMP_DIRS[@]}"}; do
        rm -rf "$dir"
    done
}
_track_temp_dir() {
    _TEMP_DIRS+=("$1")
    trap _remove_temp_dirs EXIT
}

# install_operator_with_crds <chart> <namespace> <version> [install_operator args]
#
# Helm installs a chart's crds/ on first install and never upgrades them. This
# pulls the pinned chart once (pull_chart, so from CHART_SOURCE like every
# other chart), applies its crds/ server-side — --force-conflicts because Helm
# owns the fields it first installed — and installs the release <chart> from
# that same pull. <chart> is also the chart_url key and the chart's directory
# in the pull. The pull's temp dir is removed on return, and by the EXIT trap
# if any step fails.
install_operator_with_crds() {
    local chart="$1" ns="$2" version="$3"
    shift 3
    local chart_dir
    chart_dir="$(mktemp -d)"
    _track_temp_dir "$chart_dir"
    pull_chart "$chart" "$version" "$chart_dir"
    kubectl apply --server-side --force-conflicts -f "$chart_dir/$chart/crds/"
    install_operator "$chart" "$ns" "$chart_dir/$chart" "$version" "$@"
    rm -rf "$chart_dir"
}

# ---------------------------------------------------------------------------
# 1. Gateway API CRDs + Envoy Gateway.
#
# EKS applies the Envoy Gateway chart's own crds/: Gateway API's experimental
# channel and Envoy Gateway's CRDs. Every other cluster renders the same two
# sets from the gateway-crds-helm chart of the same version, with Gateway API's
# standard channel: k3s's Traefik and earlier installs put the standard channel
# there, Gateway API's safe-upgrades policy refuses experimental CRDs over it,
# and Fangorn's routes need no experimental kind. Both charts come from
# CHART_SOURCE like the others, so an air-gapped cluster needs nothing else.
# Server-side with --force-conflicts, because Helm never upgrades a CRD.
#
# Only the CRDs are applied. The render also holds the safe-upgrades policy of
# its Gateway API release, which EKS's crds/ leaves out: the envoy-gateway
# release installs one where none exists, and a cluster that has one keeps it.
# A newer policy than the one k3s's Traefik passes would refuse Traefik's CRD
# chart at the next k3s upgrade.
#
# The certgen Job's hook-delete-policy is set via the chart's native
# `certgen.job.annotations` (no post-renderer needed). Images are pinned to
# IMAGE_PREFIX when there is one; AWS also bumps memory limits for production load.
# ---------------------------------------------------------------------------

# Apply one file or directory of CRDs.
apply_chart_crds() {
    local out
    if ! out="$(kubectl apply --server-side --force-conflicts -f "$1" 2>&1)"; then
        echo "$out" >&2
        if [[ "$out" == *"undeclared reference to 'format'"* ]]; then
            echo "ERROR: Envoy Gateway ${ENVOY_GATEWAY_VERSION}'s CRDs need Kubernetes 1.32 or newer:" >&2
            echo "       their validation rules use CEL's format library, which this cluster lacks." >&2
        fi
        return 1
    fi
    echo "$out"
}

# k3s's bundled Traefik takes ports 80 and 443 on every node with its
# LoadBalancer Service, and its traefik-crd chart, which has no value that leaves
# them out, puts its own Gateway API CRDs back over Envoy Gateway's on every k3s
# upgrade.
#
# traefik_crd_state prints "present" while that chart's HelmChart exists,
# "removing" while k3s deletes it, and nothing on a cluster without one.
traefik_crd_state() {
    local out name deleting
    if ! out="$(kubectl get helmcharts.helm.cattle.io traefik-crd -n kube-system --ignore-not-found \
        -o jsonpath='{.metadata.name}{" "}{.metadata.deletionTimestamp}' 2>&1)"; then
        [[ "$out" == *"doesn't have a resource type"* ]] && return 0
        echo "$out" >&2
        return 1
    fi
    read -r name deleting <<< "$out"
    [[ -z "$name" ]] && return 0
    if [[ -n "$deleting" ]]; then echo removing; else echo present; fi
}

if [[ "$MODE" == "local" ]]; then
    case "$(traefik_crd_state 2>/dev/null || true)" in
        present)
            echo "⚠ k3s's bundled Traefik holds ports 80 and 443 on every node, so a LoadBalancer" >&2
            echo "  gateway on those ports stays <pending>, and each k3s upgrade puts its Gateway" >&2
            echo "  API CRDs back over Envoy Gateway's. To stop both, start k3s with" >&2
            echo "  --disable=traefik (or add 'disable: [traefik]' to /etc/rancher/k3s/config.yaml" >&2
            echo "  and restart k3s)." >&2
            ;;
        removing)
            echo "⚠ k3s is still removing Traefik (helmchart/traefik-crd in kube-system)." >&2
            ;;
    esac
fi

EG_TMP="$(mktemp -d)"
_track_temp_dir "$EG_TMP"
if [[ "$MODE" == "aws" ]]; then
    echo "Pulling envoy-gateway chart for CRD extraction..."
    pull_chart envoy-gateway "$ENVOY_GATEWAY_VERSION" "$EG_TMP"
    GATEWAY_API_CRDS="$EG_TMP/gateway-helm/charts/crds/crds/gatewayapi-crds.yaml"
    echo "Applying Gateway API CRDs, experimental channel (server-side, from chart)"
    apply_chart_crds "$GATEWAY_API_CRDS"
    apply_chart_crds "$EG_TMP/gateway-helm/charts/crds/crds/generated/"
else
    echo "Pulling gateway-crds-helm chart..."
    pull_chart envoy-gateway-crds "$ENVOY_GATEWAY_VERSION" "$EG_TMP"
    GATEWAY_API_CRDS="$EG_TMP/crds.yaml"
    helm template envoy-gateway-crds "$EG_TMP/gateway-crds-helm" \
        --set crds.gatewayAPI.enabled=true \
        --set crds.gatewayAPI.channel=standard \
        --set crds.envoyGateway.enabled=true \
        | yq 'select(.kind == "CustomResourceDefinition")' > "$GATEWAY_API_CRDS"
    echo "Applying Gateway API CRDs, standard channel (server-side, from chart)"
    apply_chart_crds "$GATEWAY_API_CRDS"
fi

# Verify the CRDs the envoy-gateway chart depends on actually landed. A
# `kubectl apply -f <multi-doc>` of the big Gateway API bundle can return 0 yet
# silently skip an object (observed on review1: 11 of 12 CRDs present,
# `gatewayclasses` missing) — the envoy-gateway helm install then dies with
# `no matches for kind "GatewayClass"`. Same failure shape as the KServe CRD
# below. `kubectl wait` establishes each; on a miss we re-apply once (the whole
# bundle is idempotent under server-side apply) and re-check, so a partial
# apply self-heals instead of failing the downstream chart install.
_gw_reapplied=0
for gw_crd in gatewayclasses gateways httproutes; do
    fqcrd="${gw_crd}.gateway.networking.k8s.io"
    if kubectl wait --for=condition=Established --timeout=60s "crd/${fqcrd}" 2>/dev/null; then
        continue
    fi
    if [[ "$_gw_reapplied" -eq 0 ]]; then
        echo "⚠ Gateway API CRD ${fqcrd} missing after apply — re-applying the bundle once"
        _gw_reapplied=1
        apply_chart_crds "$GATEWAY_API_CRDS"
    fi
    if ! kubectl wait --for=condition=Established --timeout=60s "crd/${fqcrd}"; then
        echo "ERROR: Gateway API CRD ${fqcrd} not Established after re-apply" >&2
        exit 1
    fi
done

EG_ARGS=(
    --set-string 'certgen.job.annotations.helm\.sh/hook-delete-policy=hook-succeeded\,before-hook-creation'
    --wait --timeout 10m
)
if [[ -n "$IMAGE_PREFIX" ]]; then
    EG_ARGS+=(
        --set "global.images.envoyGateway.image=${IMAGE_PREFIX}/envoyproxy/gateway:${ENVOY_GATEWAY_SHIP_TAG}"
        --set "global.images.envoyProxy.image=${IMAGE_PREFIX}/envoyproxy/envoy:${ENVOY_PROXY_IMAGE_VERSION}"
    )
fi
if [[ "$MODE" == "aws" ]]; then
    EG_ARGS+=(
        --set deployment.envoyGateway.resources.requests.memory=2Gi
        --set deployment.envoyGateway.resources.limits.memory=3Gi
        # HA for the Envoy Gateway controller. The controller
        # reconciles Gateway/HTTPRoute config and programs the Envoy data plane;
        # a single replica whose node is consolidated stalls route programming
        # until it reschedules. Two replicas (leader-elected) keep a standby
        # hot. The chart's own PDB defaults to minAvailable:0 (protects
        # nothing) — flip it to maxUnavailable:1, clearing minAvailable since a
        # PDB can't set both.
        --set deployment.replicas=2
        --set podDisruptionBudget.minAvailable=null
        --set podDisruptionBudget.maxUnavailable=1
    )
fi
install_operator envoy-gateway fangorn-gateway "$(chart_url envoy-gateway "$ENVOY_GATEWAY_VERSION")" "$ENVOY_GATEWAY_VERSION" \
    "${EG_ARGS[@]}" --pull-secret-key global.imagePullSecrets

# ---------------------------------------------------------------------------
# 2. cert-manager — in every profile: the OpenTelemetry Operator's admission
# webhook takes its certificate from it (2f), as KServe's do with mlops.
# ---------------------------------------------------------------------------

CM_ARGS=(
    --set crds.enabled=true
    --wait --timeout 15m
)
if [[ "$MODE" == "aws" ]]; then
    # HA for the admission webhook. The cert-manager webhook
    # gates every Certificate/Issuer admission; when its single pod's node is
    # drained for Karpenter consolidation, admission is refused for the whole
    # reschedule window. Two replicas keep a webhook endpoint up, and the
    # native PDB (maxUnavailable:1) lets consolidation drain one at a time
    # instead of both at once. AWS-only: local k3s is single-node, so a second
    # replica just sits Pending and the PDB protects nothing. controller and
    # cainjector stay single-replica — their downtime is a brief reconcile/
    # renewal pause, not an admission outage.
    CM_ARGS+=(
        --set webhook.replicaCount=2
        --set webhook.podDisruptionBudget.enabled=true
        --set webhook.podDisruptionBudget.maxUnavailable=1
    )
fi
if [[ -n "$IMAGE_PREFIX" ]]; then
    # Point all four cert-manager images at the private registry. Without this
    # the chart pulls from quay.io at install time, which fails outright in an
    # air-gapped region (and in any VPC without public egress). Only the
    # controller is rebuilt; the other three keep the chart's tag, the upstream
    # one they are mirrored under.
    CM_ARGS+=(
        --set "image.repository=${IMAGE_PREFIX}/jetstack/cert-manager-controller"
        --set "image.tag=${CERT_MANAGER_SHIP_TAG}"
        --set "webhook.image.repository=${IMAGE_PREFIX}/jetstack/cert-manager-webhook"
        --set "cainjector.image.repository=${IMAGE_PREFIX}/jetstack/cert-manager-cainjector"
        --set "startupapicheck.image.repository=${IMAGE_PREFIX}/jetstack/cert-manager-startupapicheck"
    )
fi
install_operator cert-manager fangorn-infrastructure "$(chart_url cert-manager "$CERT_MANAGER_VERSION")" "$CERT_MANAGER_VERSION" \
    "${CM_ARGS[@]}" --pull-secret-key global.imagePullSecrets

# ---------------------------------------------------------------------------
# 2b. metrics-server — REQUIRED for HPAs. Without it the metrics API is empty and
# every HorizontalPodAutoscaler reads cpu:<unknown> and never scales. No CRDs /
# no dependency ordering — install early.
#
# AWS-only: local k3s already ships metrics-server in kube-system, so a second
# install would collide; and HPAs are inert locally (autoscaling.enabled is set
# only in AWS overlays). The chart is served from a CLASSIC Helm repo (not OCI),
# so AWS pulls it from the ECR mirror (mirror-charts.sh mirrors it as type
# `https`); there is no local install path to worry about.
#
# --kubelet-insecure-tls: kubelet serving certs on EKS are self-signed and not
# in metrics-server's trust chain; without this the scrape fails with x509
# errors and the metrics API stays empty. Standard for EKS installs.
# ---------------------------------------------------------------------------

if [[ "$MODE" == "aws" ]]; then
    # image.repository → ECR mirror: registry.k8s.io is unreachable air-gapped.
    install_operator metrics-server fangorn-infrastructure "$(chart_url metrics-server "$METRICS_SERVER_VERSION")" "$METRICS_SERVER_VERSION" \
        --set 'args={--kubelet-insecure-tls}' \
        --set "image.repository=${IMAGE_PREFIX}/metrics-server/metrics-server" \
        --set "image.tag=${METRICS_SERVER_SHIP_TAG}" \
        --wait --timeout 5m \
        --pull-secret-key imagePullSecrets
fi

# ---------------------------------------------------------------------------
# 2c. CloudNativePG — the operator behind the in-cluster Postgres instances:
# `postgresql.cnpg.io/v1` Clusters rendered by helm/fangorn-data (the local
# platform database) and helm/auth (Keycloak's database).
#
# MODE=local always installs it. MODE=aws installs it only when the environment
# runs the in-cluster Keycloak — auth_in_cluster_keycloak, the same decision
# helm-deploy-auth.sh makes (_deploy-common.sh). AWS otherwise runs Aurora and
# has nothing for the operator to reconcile; no current AWS environment selects
# the in-cluster Keycloak, so none installs it.
#
# The chart generates its own webhook certificate, so it does not wait on
# cert-manager. The rollout wait IS load-bearing: the Cluster CR is admitted by
# the operator's mutating/validating webhooks, and the next deploy applies one
# right after this — before the Deployment is Available the API server rejects
# it with "failed calling webhook ... connection refused". PodMonitor and the
# Grafana dashboard ConfigMap are off: the stack has no Prometheus Operator
# CRDs, and the dashboard is not wired into helm/observability.
# ---------------------------------------------------------------------------

if [[ "$IN_CLUSTER_AUTH" == "true" ]]; then
    CNPG_ARGS=(
        --set "image.tag=${CNPG_OPERATOR_IMAGE_VERSION}"
        --set monitoring.podMonitorEnabled=false
        --set monitoring.grafanaDashboard.create=false
        --wait --timeout 10m
    )
    if [[ -n "$IMAGE_PREFIX" ]]; then
        # The operator image from the private registry: ghcr.io is unreachable
        # air-gapped.
        CNPG_ARGS+=(--set "image.repository=${IMAGE_PREFIX}/cloudnative-pg/cloudnative-pg")
    fi
    install_operator cloudnative-pg fangorn-infrastructure "$(chart_url cloudnative-pg "$CNPG_VERSION")" "$CNPG_VERSION" \
        "${CNPG_ARGS[@]}" --pull-secret-key imagePullSecrets
    kubectl rollout status deploy/cloudnative-pg -n fangorn-infrastructure --timeout=300s
else
    echo "Skipping CloudNativePG (no in-cluster Postgres: ${AUTH_SKIP_REASON})"
fi

# ---------------------------------------------------------------------------
# 2d. Keycloak Operator — reconciles helm/auth's Keycloak and KeycloakRealmImport
# CRs. Same gate as CloudNativePG above: always on MODE=local, on MODE=aws only
# for an environment that runs the in-cluster Keycloak (none today).
#
# No Helm chart exists upstream, so keycloak-operator.sh applies the official
# keycloak-k8s-resources manifests at KEYCLOAK_OPERATOR_VERSION — the CRDs
# server-side like the Gateway API CRDs above, then the operator into
# fangorn-auth, its image and the Keycloak image it deploys from IMAGE_PREFIX and
# its pod with PULL_SECRET when they are set — and waits for its rollout, so the
# CRs helm-deploy-auth.sh applies next have a controller.
# ---------------------------------------------------------------------------

if [[ "$IN_CLUSTER_AUTH" == "true" ]]; then
    IMAGE_PREFIX="$IMAGE_PREFIX" PULL_SECRET="$PULL_SECRET" \
        "$SCRIPT_DIR/keycloak-operator.sh" install
else
    echo "Skipping Keycloak Operator (no in-cluster Keycloak: ${AUTH_SKIP_REASON})"
fi

# ---------------------------------------------------------------------------
# 2e. Valkey Operator — reconciles helm/fangorn-data's `valkey.io/v1alpha1`
# ValkeyCluster, the local Valkey. MODE=local only: AWS runs ElastiCache
# Serverless, and its chart_url row refuses.
#
# Helm installs a chart's crds/ on first install and never upgrades them, and
# the operator's UPGRADE.md requires the new CRDs before the new controller
# (an old ValkeyNode schema silently drops fields the controller writes). So
# install_operator_with_crds applies the pinned chart's crds/ before the release.
# The operator's metrics endpoint is off: nothing scrapes it locally. The
# rollout wait means the ValkeyCluster `make dev-infra` applies next has a
# controller. The chart's imagePullSecrets is a list of names, not of {name:}.
# ---------------------------------------------------------------------------

if [[ "$MODE" == "local" ]]; then
    VALKEY_OPERATOR_ARGS=(
        --set "image.tag=${VALKEY_OPERATOR_IMAGE_VERSION}"
        --set metrics.enabled=false
        --wait --timeout 5m
    )
    if [[ -n "$IMAGE_PREFIX" ]]; then
        # The chart joins them as <registry>/<repository>:<tag>.
        VALKEY_OPERATOR_ARGS+=(
            --set "image.registry=${IMAGE_PREFIX}"
            --set image.repository=valkey-io/valkey-operator
        )
    fi
    install_operator_with_crds valkey-operator fangorn-infrastructure "$VALKEY_OPERATOR_VERSION" \
        "${VALKEY_OPERATOR_ARGS[@]}" --pull-secret-list imagePullSecrets
    kubectl rollout status deploy/valkey-operator -n fangorn-infrastructure --timeout=300s
else
    echo "Skipping Valkey Operator (AWS uses ElastiCache Serverless)"
fi

# ---------------------------------------------------------------------------
# 2f. cert-manager readiness, then the OpenTelemetry Operator.
#
# Both modes, every profile: wait for the cert-manager webhook to roll out and
# have its CA bundle injected. Everything installed from here on gets its
# webhook certificate from cert-manager — the OpenTelemetry Operator below and
# KServe after it — and without the CA bundle their CRDs cascade-vanish when
# cert-manager reconciles them.
#
# The OpenTelemetry Operator reconciles helm/observability's one
# `opentelemetry.io/v1beta1` OpenTelemetryCollector `otel` (core locally, ADOT
# on AWS) into the otel-collector Deployment and Service. Installed in both
# modes, before helm-deploy-observability.sh applies the CR.
#   - manager.collectorImage: the operator refuses an empty one; it is only the
#     default for a CR with no spec.image (ours always sets one), so it is the
#     core collector image the observability chart already carries (from IMAGE_PREFIX
#     when there is one, else docker.io).
#   - admission webhook certificate from cert-manager (ready above).
#   - the pod-mutation webhook (sidecar / auto-instrumentation injection, which
#     Fangorn does not use) is scoped to fangorn-observability, so pod creation
#     elsewhere never waits on the operator.
#   - the CRDs are templates of this chart, and install_operator uninstalls a
#     release before a chart version change: helm.sh/resource-policy=keep stops
#     that from deleting the CRDs and with them the `otel` CR (a collector
#     outage until the next observability deploy). `make clean-all` and
#     helm-destroy.sh delete the opentelemetry.io CRDs explicitly.
#   - the chart's busybox `helm test` pods have no switch in 0.126.2; they exist
#     only under `helm test`, which nothing runs, so busybox is never pulled and
#     is not mirrored.
# The rollout wait means the CR the observability deploy applies next is
# admitted by a serving webhook.
# ---------------------------------------------------------------------------

echo "Waiting for cert-manager webhook deployment"
kubectl rollout status deployment/cert-manager-webhook -n fangorn-infrastructure --timeout=300s

echo "Waiting for cert-manager webhook CA bundle injection"
ca_ok=0
for i in $(seq 1 60); do
    ca_bundle=$(kubectl get validatingwebhookconfiguration cert-manager-webhook \
        -o jsonpath='{.webhooks[0].clientConfig.caBundle}' 2>/dev/null || true)
    if [[ -n "$ca_bundle" ]]; then
        ca_ok=1
        echo "✓ Webhook CA bundle injected after ${i} attempts"
        break
    fi
    sleep 5
done
if [[ "$ca_ok" -ne 1 ]]; then
    echo "ERROR: cert-manager webhook CA bundle never injected — the OpenTelemetry Operator and KServe CRDs would be broken" >&2
    exit 1
fi

OTEL_OPERATOR_ARGS=(
    --set "manager.image.tag=${OTEL_OPERATOR_IMAGE_VERSION}"
    --set "manager.collectorImage.tag=${OTEL_COLLECTOR_IMAGE_VERSION}"
    --set admissionWebhooks.certManager.enabled=true
    --set 'admissionWebhooks.pods.namespaceSelector.matchLabels.kubernetes\.io/metadata\.name=fangorn-observability'
    --set-string 'crds.annotations.helm\.sh/resource-policy=keep'
    --set manager.resources.requests.cpu=50m
    --set manager.resources.requests.memory=128Mi
    --set manager.resources.limits.cpu=500m
    --set manager.resources.limits.memory=256Mi
    --wait --timeout 10m
)
if [[ -n "$IMAGE_PREFIX" ]]; then
    # Operator and default collector images from the private registry: ghcr.io
    # and docker.io are unreachable air-gapped.
    OTEL_OPERATOR_ARGS+=(
        --set "manager.image.repository=${IMAGE_PREFIX}/open-telemetry/opentelemetry-operator/opentelemetry-operator"
        --set "manager.collectorImage.repository=${IMAGE_PREFIX}/otel/opentelemetry-collector"
    )
else
    OTEL_OPERATOR_ARGS+=(
        --set manager.collectorImage.repository=docker.io/otel/opentelemetry-collector
    )
fi
install_operator opentelemetry-operator fangorn-infrastructure "$(chart_url opentelemetry-operator "$OTEL_OPERATOR_VERSION")" "$OTEL_OPERATOR_VERSION" \
    "${OTEL_OPERATOR_ARGS[@]}" --pull-secret-key imagePullSecrets
kubectl rollout status deploy/opentelemetry-operator -n fangorn-infrastructure --timeout=300s

# ---------------------------------------------------------------------------
# 2g. The Grafana Operator.
#
# Reconciles helm/observability's `grafana.integreatly.org/v1beta1` Grafana CR
# `grafana` and its GrafanaDatasource CRs into the grafana-deployment and
# grafana-service the gateway's /grafana route targets. Installed in both
# modes, before helm-deploy-observability.sh applies the CRs. It has no
# admission webhooks, so it does not wait on cert-manager.
#   - crds.immutable=false: the CRDs are templates of this chart, so they
#     upgrade with it (the default installs them once from crds/ and never
#     again). The chart stamps them helm.sh/resource-policy=keep, so the
#     uninstall install_operator runs before a chart version change cannot
#     cascade-delete the Grafana CR. `make clean-all` and helm-destroy.sh delete
#     the grafana.integreatly.org CRDs explicitly. The first install is mutable
#     already, so no --take-ownership is needed.
#   - watchNamespaces: only fangorn-observability holds Grafana CRs.
#   - plugins: the operator installs only plugins a CR lists in spec.plugins,
#     and none does (test_observability_env_scope.py holds that), so it never
#     downloads one — air-gapped AWS included.
# ---------------------------------------------------------------------------

GRAFANA_OPERATOR_ARGS=(
    --set crds.immutable=false
    --set watchNamespaces=fangorn-observability
    --set "image.tag=${GRAFANA_OPERATOR_IMAGE_VERSION}"
    --set resources.requests.cpu=50m
    --set resources.requests.memory=64Mi
    --set resources.limits.cpu=500m
    --set resources.limits.memory=256Mi
    --wait --timeout 10m
)
if [[ -n "$IMAGE_PREFIX" ]]; then
    # The operator image from the private registry: ghcr.io is unreachable
    # air-gapped. The chart joins them as <registry>/<repository>:<tag>.
    GRAFANA_OPERATOR_ARGS+=(
        --set "image.registry=${IMAGE_PREFIX}"
        --set image.repository=grafana/grafana-operator
    )
fi
install_operator grafana-operator fangorn-infrastructure "$(chart_url grafana-operator "$GRAFANA_OPERATOR_VERSION")" "$GRAFANA_OPERATOR_VERSION" \
    "${GRAFANA_OPERATOR_ARGS[@]}" --pull-secret-key imagePullSecrets
kubectl rollout status deploy/grafana-operator -n fangorn-infrastructure --timeout=300s

# ---------------------------------------------------------------------------
# 2h. The Fluent Operator.
#
# Reconciles helm/observability's `fluentbit.fluent.io/v1alpha2` FluentBit CR and
# its ClusterFluentBitConfig / ClusterInput / ClusterFilter / ClusterParser /
# ClusterOutput CRs into the log-shipping DaemonSet: CloudWatch Logs on AWS, the
# local otel-collector on k3s. Installed in both modes, before
# helm-deploy-observability.sh applies the CRs. No admission webhooks.
#   - Helm installs a chart's crds/ once and never upgrades them, so
#     install_operator_with_crds applies the pinned chart's crds/
#     (fluentbit.fluent.io and fluentd.fluent.io) before the release. CRDs
#     from crds/ are never deleted by an uninstall, so the one install_operator
#     runs before a chart version change cannot cascade-delete the FluentBit CR.
#     `make clean-all` and helm-destroy.sh delete both CRD groups explicitly.
#   - fluentbit.enable=false: the chart renders no FluentBit, pipeline or
#     DaemonSet of its own; the observability chart owns the only one, and its
#     image (the fluent-bit row) and pull secret come from that chart's
#     global.imageRegistry and global.imagePullSecrets.
#     fluentbit.input.systemd.enable=false and containerRuntime=containerd
#     keep its (unrendered) defaults on the EKS shape.
#   - disableComponentControllers=fluentd: Fangorn runs no Fluentd, so the
#     operator reconciles Fluent Bit only.
# ---------------------------------------------------------------------------

FLUENT_OPERATOR_ARGS=(
    --set fluentbit.enable=false
    --set containerRuntime=containerd
    --set fluentbit.input.systemd.enable=false
    --set operator.disableComponentControllers=fluentd
    --set "operator.image.tag=${FLUENT_OPERATOR_IMAGE_VERSION}"
    --set operator.resources.requests.cpu=50m
    --set operator.resources.requests.memory=64Mi
    --set operator.resources.limits.cpu=200m
    --set operator.resources.limits.memory=256Mi
    --wait --timeout 10m
)
if [[ -n "$IMAGE_PREFIX" ]]; then
    # The operator image from the private registry: ghcr.io is unreachable
    # air-gapped. The chart joins them as <registry>/<repository>:<tag>.
    FLUENT_OPERATOR_ARGS+=(
        --set "operator.image.registry=${IMAGE_PREFIX}"
        --set operator.image.repository=fluent/fluent-operator/fluent-operator
    )
fi
install_operator_with_crds fluent-operator fangorn-infrastructure "$FLUENT_OPERATOR_VERSION" \
    "${FLUENT_OPERATOR_ARGS[@]}" --pull-secret-key operator.imagePullSecrets
kubectl rollout status deploy/fluent-operator -n fangorn-infrastructure --timeout=300s

# ---------------------------------------------------------------------------
# 3. KServe — depends on cert-manager webhook readiness.
#
# Skipped entirely when MLOps is off (lite profile / features.mlops=false):
# KServe only ever serves ML capability predictors, so with MLOps disabled it is dead
# weight AND a failure surface — the cert-manager CA-bundle gate, two 15-minute
# helm waits, and the ClusterServingRuntime health gate below all run for a
# subsystem nothing will use. The same features.mlops switch gates the
# roots-mlops-training/roots-mlops-kserve/roots-mlops-capabilities pods in the Helm chart, so a lite
# deploy has nothing that needs KServe. (Mirrors the Flink/Spark overlay skips.)
#
# The cert-manager webhook/CA-bundle wait KServe depends on ran in 2f above.
# ---------------------------------------------------------------------------

if [[ "$MLOPS" != "true" ]]; then
    echo "Skipping KServe (features.mlops disabled — no predictor workloads)"
else

# Wipe stale validating webhook from prior installs.
kubectl delete validatingwebhookconfiguration kserve-validator-webhook-config --ignore-not-found

install_operator kserve-crd fangorn-infrastructure "$(chart_url kserve-crd "${KSERVE_CRD_VERSION:-${KSERVE_VERSION}}")" "${KSERVE_CRD_VERSION:-${KSERVE_VERSION}}"

# Server-side re-apply the KServe CRDs from the chart, independent of the Helm
# release. This is the fix for the v0.18.1 regression where the controller
# crash-loops with "no matches for kind InferenceService" because the
# inferenceservices CRD is MISSING even though the release reports "deployed":
#
#   Helm's default CLIENT-side apply writes a last-applied-configuration
#   annotation, and the v0.18.1 inferenceservices CRD manifest is ~1.06 MB —
#   over the 262144-byte (256 KB) annotation ceiling. Helm fails to create THAT
#   ONE CRD ("metadata.annotations: Too long") while the five smaller CRDs
#   (all < 200 KB) install fine. Result: 5 CRDs present, inferenceservices
#   absent, controller dead, every model deploy 404s — fleet-wide across review
#   envs after the v0.16 -> v0.18.1 bump.
#
# Server-side apply has no annotation-size limit, so it lands the big CRD every
# time and is idempotent (safe on a healthy cluster — no-op / field-manager
# merge). Same pattern the Gateway API CRDs already use above. Do this BEFORE
# the controller install so the type exists when the manager's informers start.
echo "Server-side applying KServe CRDs (client-side apply can't fit the >256KB inferenceservices CRD)"
KSERVE_CRD_TMP="$(mktemp -d)"
if pull_chart kserve-crd "${KSERVE_CRD_VERSION:-${KSERVE_VERSION}}" "$KSERVE_CRD_TMP"; then
    if ! helm template kserve-crd "$KSERVE_CRD_TMP/kserve-crd" \
        | kubectl apply --server-side --force-conflicts -f -; then
        echo "ERROR: server-side apply of KServe CRDs failed" >&2
        rm -rf "$KSERVE_CRD_TMP"
        exit 1
    fi
else
    echo "ERROR: could not pull kserve-crd chart for server-side CRD apply" >&2
    rm -rf "$KSERVE_CRD_TMP"
    exit 1
fi
rm -rf "$KSERVE_CRD_TMP"

# Fail loudly if the primary CRD still isn't established — better a clear error
# here than a downstream controller CrashLoop that reads as a mystery.
if ! kubectl wait --for=condition=Established --timeout=60s \
    crd/inferenceservices.serving.kserve.io; then
    echo "ERROR: inferenceservices.serving.kserve.io CRD not Established after apply" >&2
    exit 1
fi

# Patch the KServe CRD's cert-manager annotation to point to our namespace
# (BEFORE controller install — ordering matters).
kubectl annotate crd inferenceservices.serving.kserve.io \
    cert-manager.io/inject-ca-from=fangorn-infrastructure/serving-cert \
    --overwrite 2>/dev/null || true

# --force-after kserve-crd: when the CRD chart was upgraded this run,
# force-reapply the controller. Upgrading kserve-crd cascade-deletes
# ClusterServingRuntimes; without re-applying the controller, ISVCs get
# stuck at RuntimeNotRecognized.
KSERVE_ARGS=(
    --force-after kserve-crd
    --set kserve.controller.deploymentMode=RawDeployment
    # Disable KServe's per-endpoint Ingress creation in ALL modes. Fangorn
    # fronts everything with Envoy Gateway and invokes predictors in-cluster
    # via their predictor Service (ClusterIP) — it never routes through a
    # KServe-created Ingress. With ingress creation ON, KServe tries to build
    # an Ingress with ingressClassName "istio", which no Fangorn cluster has
    # (review/prod use Envoy Gateway, local has none). The Ingress fails to
    # reconcile ("FailedLoadGroupID: ingressClass 'istio' not found"), the
    # ISVC never reaches IngressReady, and its top-level status is stuck FAILED
    # even though the predictor pod is Running and serving — which fails the
    # capability lifecycle test's endpoint-readiness assertion despite predictions
    # working. Turning ingress creation off makes the ISVC status reflect the
    # predictor's real health.
    --set kserve.controller.gateway.disableIngressCreation=true
    --wait --timeout 15m
)
# The agent and router images are not shipped: KServe runs them only for an
# InferenceService with a logger or batcher, or for an InferenceGraph, and
# Fangorn creates neither.
RBAC_PROXY_IMAGE="$(image_source kube-rbac-proxy):${KUBE_RBAC_PROXY_IMAGE_VERSION}"
if [[ -n "$IMAGE_PREFIX" ]]; then
    RBAC_PROXY_IMAGE="${IMAGE_PREFIX}/$(image_ecr_repo kube-rbac-proxy):${KUBE_RBAC_PROXY_SHIP_TAG}"
    KSERVE_ARGS+=(
        --set "kserve.storage.image=${IMAGE_PREFIX}/kserve/storage-initializer"
        --set "kserve.storage.tag=${KSERVE_STORAGE_SHIP_TAG}"
        --set "kserve.controller.image=${IMAGE_PREFIX}/kserve/kserve-controller"
        --set "kserve.controller.tag=${KSERVE_CONTROLLER_SHIP_TAG}"
    )
fi
# The chart's own kube-rbac-proxy tag is old, so the pinned one is set even
# when the images come from their public registries.
KSERVE_ARGS+=(--set "kserve.controller.rbacProxyImage=${RBAC_PROXY_IMAGE}")
if [[ "$MODE" == "aws" ]]; then
    KSERVE_ARGS+=(
        --set "kserve.storage.s3.region=${AWS_DEFAULT_REGION}"
        --set "kserve.storage.s3.useAnonymousCredential=false"
    )
    # Force reapply when the S3 region is missing from the live config.
    # install_operator skips on version match, so new values won't take effect
    # without this. Once applied, subsequent runs skip as normal.
    S3_REGION="$(kubectl get configmap inferenceservice-config -n fangorn-infrastructure -o jsonpath='{.data.credentials}' 2>/dev/null | jq -r '.s3.s3Region // empty' 2>/dev/null || echo "")"
    if [[ -z "$S3_REGION" ]]; then
        echo "↻ kserve: S3 region not configured in inferenceservice-config — forcing reapply"
        _record_applied kserve-crd
    fi
fi
install_operator kserve fangorn-infrastructure "$(chart_url kserve "$KSERVE_VERSION")" "$KSERVE_VERSION" \
    "${KSERVE_ARGS[@]}" --pull-secret-key kserve.controller.imagePullSecrets

# KServe controller-manager HA. The controller-manager serves
# the InferenceService admission webhook; when its single pod's node is drained
# for Karpenter consolidation, ISVC create/update is refused for the reschedule
# window — every in-flight model deploy fails. Unlike cert-manager/envoy, the
# kserve-resources chart templates NEITHER a replicas field NOR a PDB knob, so
# we scale and add the PDB imperatively (AWS-only; local k3s is single-node).
#
# Scaling out of band is safe precisely because the chart omits spec.replicas:
# Helm's 3-way merge never manages that field, so a later `helm upgrade` won't
# reset our replica count. Leader election gates only the reconcile loop — the
# webhook server answers in every replica, so 2 replicas keep admission up
# through a drain. The PDB (maxUnavailable:1) then lets consolidation take one
# replica at a time. Idempotent: `scale` and `apply` are no-ops when already set.
if [[ "$MODE" == "aws" ]]; then
    echo "Scaling kserve-controller-manager to 2 replicas for admission-webhook HA"
    kubectl scale deployment kserve-controller-manager -n fangorn-infrastructure --replicas=2
    # Derive the PDB selector from the Deployment's OWN spec.selector.matchLabels
    # rather than hardcoding labels. A PDB whose selector matches no pod fails
    # SILENTLY — it still lists in `kubectl get pdb` (so an existence check
    # passes) while protecting nothing — and the controller-manager's pod labels
    # have shifted across KServe versions. A Deployment's selector is immutable
    # and guaranteed to match its pods, so mirroring it verbatim is drift-proof.
    # Read it with jq, not jsonpath: jsonpath emits Go's fmt map format
    # (`map[k:v ...]`), NOT JSON, so splicing it into the manifest below yields
    # invalid JSON and aborts the whole install under `set -euo pipefail`.
    KSERVE_SEL=$(kubectl get deployment kserve-controller-manager -n fangorn-infrastructure \
        -o json 2>/dev/null | jq -c '.spec.selector.matchLabels // empty')
    # Guard the footgun: an empty matchLabels selector ({}) matches EVERY pod in
    # the namespace. If we can't read the real selector, fail loudly rather than
    # apply a namespace-wide PDB.
    if [[ -z "$KSERVE_SEL" || "$KSERVE_SEL" == "{}" ]]; then
        echo "ERROR: could not read kserve-controller-manager selector — refusing to apply a PDB with an empty (match-all) selector" >&2
        exit 1
    fi
    kubectl apply -f - <<KSERVE_PDB
{"apiVersion":"policy/v1","kind":"PodDisruptionBudget","metadata":{"name":"kserve-controller-manager","namespace":"fangorn-infrastructure"},"spec":{"maxUnavailable":1,"selector":{"matchLabels":$KSERVE_SEL}}}
KSERVE_PDB
fi

# ---------------------------------------------------------------------------
# KServe ClusterServingRuntimes (kserve-sklearnserver, etc.).
#
# v0.17+ moved the built-in runtimes OUT of the controller chart into the
# separate `kserve-runtime-configs` chart, gated behind servingruntime.enabled
# (default false). Without this install the controller reconciles every
# InferenceService to "No ClusterServingRuntimes with the name:
# kserve-sklearnserver" and no predictor ever deploys — which hangs every
# build. `--force-after kserve` re-applies whenever the controller changed.
# ---------------------------------------------------------------------------
RUNTIME_ARGS=(
    --force-after kserve
    --set kserve.servingruntime.enabled=true
    --wait --timeout 5m
)
if [[ -n "$IMAGE_PREFIX" ]]; then
    # Point the sklearn runtime (the one capability builds use) at the private registry;
    # nodes in review/integ/prod VPCs can't pull docker.io/kserve directly.
    RUNTIME_ARGS+=(
        --set "kserve.servingruntime.sklearnserver.image=${IMAGE_PREFIX}/kserve/sklearnserver"
        --set "kserve.servingruntime.sklearnserver.tag=${KSERVE_SKLEARN_SHIP_TAG}"
    )
    # Force reapply when the live sklearn runtime image isn't the mirrored one
    # (or the runtime is missing entirely — the exact failure this fixes).
    RUNTIME_IMG="$(kubectl get clusterservingruntime kserve-sklearnserver -o jsonpath='{.spec.containers[0].image}' 2>/dev/null || echo "")"
    if [[ "$RUNTIME_IMG" != *"${IMAGE_PREFIX}"* ]]; then
        echo "↻ kserve-runtime-configs: sklearn runtime image not in ${IMAGE_PREFIX} (${RUNTIME_IMG:-not found}) — forcing reapply"
        _record_applied kserve
    fi
fi
install_operator kserve-runtime-configs fangorn-infrastructure "$(chart_url kserve-runtime-configs "$KSERVE_VERSION")" "$KSERVE_VERSION" \
    "${RUNTIME_ARGS[@]}" --pull-secret-key kserve.servingruntime.sklearnserver.imagePullSecrets

echo "Waiting for KServe ClusterServingRuntimes"
runtime_count=0
for i in $(seq 1 30); do
    runtime_count=$(kubectl get clusterservingruntimes --no-headers 2>/dev/null | wc -l | tr -d ' ')
    if [[ "$runtime_count" -ge 1 ]]; then
        echo "✓ KServe runtimes ready (${runtime_count})"
        break
    fi
    sleep 5
done
if [[ "$runtime_count" -lt 1 ]]; then
    echo "⚠ KServe ClusterServingRuntimes not yet available after 150s — ISVCs may fail"
fi

fi  # end: KServe (features.mlops)

# ---------------------------------------------------------------------------
# 4. External Secrets — AWS only (local has no Secrets Manager / AWS identity)
# ---------------------------------------------------------------------------

if [[ "$MODE" == "aws" ]]; then
    # All three image keys → ECR mirror (ghcr.io is unreachable air-gapped). The
    # webhook/certController pods are disabled below, but pinning their images
    # too keeps the release correct if either is ever re-enabled.
    _ES_IMG="${IMAGE_PREFIX}/external-secrets/external-secrets"
    # Keep the CRDs on uninstall, as cert-manager does: deleting them deletes
    # every ExternalSecret with them. A CRD left terminating by an earlier run
    # must finish going before the install, or the install recreates nothing.
    ESO_CRD_ARGS=(
        --set installCRDs=true
        --set-string 'crds.annotations.helm\.sh/resource-policy=keep'
    )
    # shellcheck disable=SC2046
    wait_crds_settled $(kubectl get crd -o name 2>/dev/null \
        | sed -n 's|^customresourcedefinition.apiextensions.k8s.io/\(.*\.external-secrets\.io\)$|\1|p')
    install_operator external-secrets fangorn-infrastructure "$(chart_url external-secrets "$EXTERNAL_SECRETS_VERSION")" "$EXTERNAL_SECRETS_VERSION" \
        "${ESO_CRD_ARGS[@]}" \
        --set serviceAccount.create=false \
        --set serviceAccount.name=external-secrets-sa \
        --set webhook.create=false \
        --set certController.create=false \
        --set "image.repository=${_ES_IMG}" \
        --set "webhook.image.repository=${_ES_IMG}" \
        --set "certController.image.repository=${_ES_IMG}" \
        --wait --timeout 15m \
        --pull-secret-key global.imagePullSecrets

    # Do NOT trust the chart to have created the CRDs. On the 2.5.0 -> 2.9.0
    # bump the release reported "deployed" while rendering no CRD at all, so the
    # cluster was left with no externalsecrets type. That surfaced a job later
    # (deploy:platform: `customresourcedefinitions ...
    # "externalsecrets.external-secrets.io" not found`) and was UNRECOVERABLE by
    # re-running: install_operator's missing-CRD self-heal derives the names from
    # `helm get manifest`, which is an empty list when the chart rendered none —
    # so every later run said "already at <version> — skipping" and the env
    # stayed broken. Verify the type directly, and repair it from the chart if
    # absent, rather than depending on which values key this chart version
    # honours (`installCRDs` vs `crds.*`).
    #
    # Same server-side pattern as the KServe / Gateway API CRDs above:
    # no annotation-size ceiling, and a no-op on a healthy cluster (this whole
    # block is skipped when the CRD is already present).
    if ! kubectl get crd externalsecrets.external-secrets.io &>/dev/null; then
        echo "⚠ external-secrets CRDs missing after install — applying from the chart (server-side)"
        ESO_CRD_TMP="$(mktemp -d)"
        if pull_chart external-secrets "$EXTERNAL_SECRETS_VERSION" "$ESO_CRD_TMP"; then
            # --include-crds covers a chart that ships CRDs in crds/; the
            # installCRDs flag covers one that templates them. Keep only the
            # CRD documents so this can never create the release's other
            # resources behind Helm's back.
            if ! helm template external-secrets "$ESO_CRD_TMP/external-secrets" \
                --include-crds "${ESO_CRD_ARGS[@]}" \
                | awk 'BEGIN{RS="\n---\n"} /kind: CustomResourceDefinition/{print "---"; print}' \
                | kubectl apply --server-side --force-conflicts -f -; then
                echo "ERROR: server-side apply of External Secrets CRDs failed" >&2
                rm -rf "$ESO_CRD_TMP"
                exit 1
            fi
        else
            echo "ERROR: could not pull external-secrets chart for server-side CRD apply" >&2
            rm -rf "$ESO_CRD_TMP"
            exit 1
        fi
        rm -rf "$ESO_CRD_TMP"
    fi

    # Fail loudly HERE rather than in deploy:platform, where the cause is
    # invisible (every platform ExternalSecret just 404s on an unknown type).
    if ! kubectl wait --for=condition=Established --timeout=60s \
        crd/externalsecrets.external-secrets.io; then
        echo "ERROR: externalsecrets.external-secrets.io CRD not Established — " \
            "platform ExternalSecrets cannot be applied" >&2
        exit 1
    fi
fi

# ---------------------------------------------------------------------------
# 5. Flink and 6. Spark — with features.streaming and the chart's own switch
# for each (flinkStreaming / sparkCompaction, off unless a values file turns
# it on).
# ---------------------------------------------------------------------------

if ! feature_enabled streaming; then
    echo "Skipping flink-kubernetes-operator (features.streaming disabled)"
elif [[ "$FLINK" == "true" ]]; then
    FLINK_ARGS=(
        --set webhook.create=false
        --wait --timeout 15m
    )
    if [[ -n "$IMAGE_PREFIX" ]]; then
        FLINK_ARGS+=(
            --set "image.repository=${IMAGE_PREFIX}/apache/flink-kubernetes-operator"
            --set "image.tag=${FLINK_OPERATOR_SHIP_TAG}"
        )
    fi
    install_operator flink-kubernetes-operator fangorn-infrastructure "$(chart_url flink-kubernetes-operator "$FLINK_OPERATOR_VERSION")" "$FLINK_OPERATOR_VERSION" \
        "${FLINK_ARGS[@]}" --pull-secret-key imagePullSecrets
else
    echo "Skipping flink-kubernetes-operator (flinkStreaming.enabled is not true)"
fi

if ! feature_enabled streaming; then
    echo "Skipping spark-operator (features.streaming disabled)"
elif [[ "$SPARK" == "true" ]]; then
    SPARK_ARGS=(
        --set webhook.enable=false
        --wait --timeout 15m
    )
    if [[ "$MODE" == "aws" ]]; then
        SPARK_ARGS+=(--set controller.replicas=1)
    fi
    SPARK_ARGS+=(--set "spark.jobNamespaces[0]=fangorn-platform")
    if [[ -n "$IMAGE_PREFIX" ]]; then
        SPARK_ARGS+=(
            --set "image.registry=${IMAGE_PREFIX}"
            --set "image.repository=kubeflow/spark-operator/controller"
            --set "image.tag=${SPARK_OPERATOR_SHIP_TAG}"
        )
    fi
    # Its CRDs live in the chart's crds/, which Helm never upgrades, and minor
    # releases add fields to them (2.6.0's env fileKeyRef). An old CRD would
    # prune those fields from every SparkApplication, so apply them first.
    install_operator_with_crds spark-operator fangorn-infrastructure "$SPARK_OPERATOR_VERSION" \
        "${SPARK_ARGS[@]}" --pull-secret-key image.pullSecrets
else
    echo "Skipping spark-operator (sparkCompaction.enabled is not true)"
fi

# ---------------------------------------------------------------------------
# 7. External-DNS — AWS only, and only when the edge declares Route 53 DNS
# ---------------------------------------------------------------------------

if [[ "$MODE" == "aws" ]]; then
    if ! external_dns_target="$(external_dns_zone)"; then
        exit 1
    fi
    if [[ -n "$external_dns_target" ]]; then
        read -r domain zone_id <<< "$external_dns_target"
        echo "Installing external-dns for domain: $domain"
        install_operator external-dns fangorn-infrastructure "$(chart_url external-dns "$EXTERNAL_DNS_VERSION")" "$EXTERNAL_DNS_VERSION" \
            --set serviceAccount.create=false \
            --set serviceAccount.name=external-dns \
            --set "image.repository=${IMAGE_PREFIX}/external-dns/external-dns" \
            --set "image.tag=${EXTERNAL_DNS_SHIP_TAG}" \
            --set provider=aws \
            --set "aws.region=$AWS_DEFAULT_REGION" \
            --set "domainFilters[0]=$domain" \
            --set policy=sync \
            --set "txtOwnerId=fangorn-${TARGET}" \
            --set "txtPrefix=${EXTERNAL_DNS_TXT_PREFIX}" \
            --set "extraArgs[0]=--annotation-prefix=${EXTERNAL_DNS_ANNOTATION_PREFIX}" \
            --set "extraArgs[1]=--zone-id-filter=${zone_id}" \
            --wait --timeout 15m \
            --pull-secret-key imagePullSecrets

        # Both flags fail invisibly when absent: external-dns stays Ready and
        # reports every record up to date. Without --annotation-prefix it reads a
        # prefix nothing annotates with and, under --policy=sync, DELETES the
        # gateway record it owns; without --txt-prefix the zone-apex record's
        # ownership TXT is named outside the zone and skipped, so the record is
        # never owned or updated. --zone-id-filter is the zone pin: it limits the
        # zones external-dns lists, rather than tagging each record with an
        # aws-hosted-zone-id annotation — a property Route 53 never reports back,
        # so a pinned record reads as changed and is re-UPSERTed every interval.
        if ! assert_container_args external-dns fangorn-infrastructure \
            "--annotation-prefix=${EXTERNAL_DNS_ANNOTATION_PREFIX}" \
            "--txt-prefix=${EXTERNAL_DNS_TXT_PREFIX}" \
            "--zone-id-filter=${zone_id}"; then
            echo "       If the deployed values carry them but the container does not," >&2
            echo "       the chart's keys (extraArgs, txtPrefix) changed shape — check" >&2
            echo "       'helm show values' for chart ${EXTERNAL_DNS_VERSION}." >&2
            exit 1
        fi
    else
        echo "Skipping external-dns (the edge for $TARGET does not declare Route 53 DNS)"
    fi
fi

echo ""
echo "✓ All operators installed"
