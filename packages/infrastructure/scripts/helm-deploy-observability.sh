#!/usr/bin/env bash
# Helm deploy of the fangorn-observability chart. Handles local k3s and AWS.
#
# Usage:
#   # AWS (default):
#   TARGET=integ ./helm-deploy-observability.sh
#
#   # Local k3s (uses upstream chart images, no ECR mirror):
#   MODE=local ./helm-deploy-observability.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_deploy-common.sh
source "$SCRIPT_DIR/_deploy-common.sh"
# shellcheck source=_diagnose-lib.sh
source "$SCRIPT_DIR/_diagnose-lib.sh"

# Tempo PVC: vParquet format incompatibilities across major versions —
# delete before upgrade. Must scale down first (PVC can't be deleted while mounted).
kubectl scale deployment/tempo -n fangorn-observability --replicas=0 --timeout=60s 2>/dev/null || true
kubectl delete pvc tempo-data -n fangorn-observability --ignore-not-found --timeout=60s

SET_ARGS=(
    --set grafana.extAuth.enabled=true
    # The FluentBit CR's image has no chart default: the pin, in both modes.
    --set "fluentBit.image.tag=${FLUENT_OPERATOR_FLUENT_BIT_IMAGE_VERSION}"
)

if [[ "$MODE" == "aws" ]]; then
    # Tempo and Grafana are rebuilt (docker/third-party/), so ECR has them under
    # their ship tags (image_ship_tag); the rest under their upstream tags.
    # shellcheck source=_manifest-lib.sh
    source "$SCRIPT_DIR/_manifest-lib.sh"
    _tempo_tag="$(image_ship_tag grafana-tempo)" || exit 1
    _grafana_tag="$(image_ship_tag grafana)" || exit 1
    # global.imageRegistry puts every image at its upstream path under the
    # mirror, as on k3s, so a registry in global.yaml is overridden, not stacked.
    SET_ARGS+=(
        --set track=aws
        --set "aws.region=$AWS_DEFAULT_REGION"
        --set "aws.environment=$TARGET"
        --set tempo.persistence.storageClass=gp3
        --set "global.imageRegistry=$(fangorn_image_prefix "$ECR_REGISTRY" "$TARGET")"
        --set "otelCollector.image.tag=${OTEL_COLLECTOR_IMAGE_VERSION}"
        --set "tempo.image.tag=${_tempo_tag}"
        --set "grafana.image.tag=${_grafana_tag}"
        --set "adotCollector.image.tag=${ADOT_COLLECTOR_IMAGE_VERSION}"
    )
else
    # A local k3s has no registry and pulls the upstream references (replaced
    # by `make build-third-party` when it has run), not the ship tags the
    # chart defaults to.
    SET_ARGS+=(
        --set "tempo.image.tag=${GRAFANA_TEMPO_IMAGE_VERSION}"
        --set "grafana.image.tag=${GRAFANA_IMAGE_VERSION}"
    )
    # Fluent Bit parses the node's log format and must reach the files the
    # /var/log/containers links end at. EKS runs containerd (the chart's
    # default); a local k3s may run docker (k3s --docker), whose json-file logs
    # live under its own root. Read both off the local cluster rather than
    # guess: the guard in _deploy-common.sh has proved it is this host's k3s.
    _runtime="$(kubectl get nodes -o jsonpath='{.items[0].status.nodeInfo.containerRuntimeVersion}')"
    case "$_runtime" in
        containerd://*)
            SET_ARGS+=(--set fluentBit.containerRuntime=containerd)
            ;;
        docker://*)
            if ! _docker_root="$(docker info --format '{{.DockerRootDir}}' 2>/dev/null)" \
                || [[ -z "$_docker_root" ]]; then
                echo "ERROR: the k3s node runs ${_runtime}, but \`docker info\` does not name its" >&2
                echo "       DockerRootDir, which Fluent Bit needs to read container logs." >&2
                exit 1
            fi
            SET_ARGS+=(
                --set fluentBit.containerRuntime=docker
                --set "fluentBit.containerLogRealPath=${_docker_root}/containers"
            )
            ;;
        *)
            echo "ERROR: unsupported container runtime '${_runtime}' on the k3s node:" >&2
            echo "       Fluent Bit reads containerd (CRI) or docker (json-file) logs." >&2
            exit 1
            ;;
    esac
    unset _runtime _docker_root
    # Poll instead of inotify locally: root's inotify instances on a desktop k3s
    # are taken by its container shims (one each), so Fluent Bit's would fail
    # with "too many open files" (values.yaml fluentBit.inotify).
    SET_ARGS+=(--set fluentBit.inotify=false)
fi

# One-time move to the OpenTelemetry Operator. Before it, this chart owned a
# Service named otel-collector (and, locally, a Deployment of that name); now
# the operator creates both under the same names for the `otel` CR. An upgrade
# deletes what the previous release lists and the new one does not by kind and
# name, after applying the new manifest and with no check of who owns the live
# object (Helm's pkg/kube/client.go), so the upgrade that applies the CR over a
# release still listing them deletes the otel-collector the operator has just
# created. While the release lists them, first upgrade without the CR (the
# post-renderer drops it): Helm removes its old objects with nothing of the
# operator's yet under those names, and the release then lists neither. The
# upgrade below applies the CR. A later deploy finds no chart-owned collector in
# the release and skips this; one interrupted between the two resumes at the
# second. The collector is down from here until the operator's rollout below.
release_lists_chart_collector() {
    # The first `  name:` of a document is its metadata.name.
    helm get manifest fangorn-observability -n fangorn-observability 2>/dev/null | awk '
        function check() {
            if ((kind == "Service" || kind == "Deployment") && name == "otel-collector") found = 1
            kind = ""
            name = ""
        }
        /^---/ { check(); next }
        /^kind:/ { kind = $2 }
        /^  name:/ && name == "" { name = $2 }
        END { check(); exit !found }
    '
}

if release_lists_chart_collector; then
    echo "Removing the pre-operator otel-collector (release upgrade without the otel CR)"
    helm upgrade fangorn-observability "$INFRA_DIR/helm/observability" \
        --namespace fangorn-observability \
        --post-renderer "$SCRIPT_DIR/_omit-otel-collector-cr.sh" \
        --timeout 600s \
        "${SET_ARGS[@]}"
    kubectl wait --for=delete deployment/otel-collector service/otel-collector \
        -n fangorn-observability --timeout=120s
fi

VALUES_FILES=()
add_global_values
VALUES_FLAGS=()
for f in ${VALUES_FILES[@]+"${VALUES_FILES[@]}"}; do
    VALUES_FLAGS+=("-f" "$f")
done

echo "Deploying observability → ${TARGET} (MODE=${MODE})"
if ! helm upgrade --install fangorn-observability "$INFRA_DIR/helm/observability" \
    --namespace fangorn-observability --create-namespace \
    --wait --timeout 600s \
    ${VALUES_FLAGS[@]+"${VALUES_FLAGS[@]}"} \
    "${SET_ARGS[@]}"; then

    echo "--- Observability deploy failed. Diagnosing ---" >&2
    kubectl get pods -n fangorn-observability -o wide 2>/dev/null || true
    describe_not_ready_pods fangorn-observability 30
    kubectl get events -n fangorn-observability --sort-by='.lastTimestamp' 2>/dev/null | tail -20 >&2
    exit 1
fi

# helm --wait does not cover what the operator creates from the `otel` CR, so
# wait for the collector itself: first for the operator to create the
# Deployment, then for it to roll out. It is the otel-collector every platform
# overlay's otelEndpoint names.
if ! kubectl wait --for=create deployment/otel-collector -n fangorn-observability --timeout=180s \
    || ! kubectl rollout status deployment/otel-collector -n fangorn-observability --timeout=300s; then
    echo "--- The OpenTelemetry Operator did not roll out otel-collector ---" >&2
    kubectl get opentelemetrycollector otel -n fangorn-observability -o yaml 2>/dev/null | tail -30 >&2 || true
    kubectl logs deploy/opentelemetry-operator -n fangorn-infrastructure --tail=40 2>/dev/null >&2 || true
    exit 1
fi

# Likewise for Grafana: the Grafana Operator runs the `grafana` CR as
# deployment/grafana-deployment behind service/grafana-service, the backend the
# gateway's /grafana route names. The chart's own grafana Deployment and Service
# (before the operator) carry other names, so Helm simply deletes them.
# Then for the operator to have applied every GrafanaDatasource to that Grafana
# (it retries until Grafana answers), so the deploy ends with Tempo provisioned.
if ! kubectl wait --for=create deployment/grafana-deployment -n fangorn-observability --timeout=180s \
    || ! kubectl rollout status deployment/grafana-deployment -n fangorn-observability --timeout=300s \
    || ! kubectl wait --for=condition=DatasourceSynchronized grafanadatasource --all \
        -n fangorn-observability --timeout=180s; then
    echo "--- The Grafana Operator did not roll out grafana-deployment with its datasources ---" >&2
    kubectl get grafanadatasource -n fangorn-observability 2>/dev/null >&2 || true
    kubectl get grafana grafana -n fangorn-observability -o yaml 2>/dev/null | tail -30 >&2 || true
    kubectl logs deploy/grafana-operator -n fangorn-infrastructure --tail=40 2>/dev/null >&2 || true
    exit 1
fi

# And for Fluent Bit: the Fluent Operator runs the FluentBit CR as a DaemonSet of
# the same name (fangorn-fluent-bit, under its own ServiceAccount). The chart's own
# fluent-bit DaemonSet and fluent-bit-config ConfigMap (before the operator)
# carry other names, so Helm simply deletes them.
if ! kubectl wait --for=create daemonset/fangorn-fluent-bit -n fangorn-observability --timeout=180s \
    || ! kubectl rollout status daemonset/fangorn-fluent-bit -n fangorn-observability --timeout=300s; then
    echo "--- The Fluent Operator did not roll out the fangorn-fluent-bit DaemonSet ---" >&2
    kubectl get fluentbit -n fangorn-observability -o wide 2>/dev/null >&2 || true
    kubectl logs deploy/fluent-operator -n fangorn-infrastructure --tail=40 2>/dev/null >&2 || true
    exit 1
fi

echo "✓ Observability deploy complete"
