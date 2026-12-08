#!/usr/bin/env bash
# Helm deploy of the fangorn-gateway chart. Handles local k3s and AWS in one flow.
#
# Usage:
#   # AWS (default mode):
#   TARGET=integ ./helm-deploy-gateway.sh
#
#   # Local k3s:
#   MODE=local ./helm-deploy-gateway.sh
#
# Optional:
#   VALUES_FILE — override the auto-resolved values file path
#
# Values resolution (keyed on CLUSTER_SPEC — review1..reviewN share the `review`
# spec's file, so no environment ever inherits another's routes or edge ACL):
#   MODE=local                                    → helm/gateway/values-local.yaml + clusters/local/values.yaml
#   MODE=aws + values-${CLUSTER_SPEC}.yaml        → use it (static, e.g. review)
#   MODE=aws + values-${CLUSTER_SPEC}.yaml.tpl    → envsubst it (e.g. integ)
#   MODE=aws + neither                            → refuse, naming the fix (no fallback)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_deploy-common.sh
source "$SCRIPT_DIR/_deploy-common.sh"
# shellcheck source=_diagnose-lib.sh
source "$SCRIPT_DIR/_diagnose-lib.sh"
# features_block — the one parse of the deployment profile, shared with
# install-operators.sh so the routes this chart renders cannot disagree with the
# controllers that got installed.
# shellcheck source=_features-lib.sh
source "$SCRIPT_DIR/_features-lib.sh"

VALUES_FILES=()
# One accumulator for every `--set` flag this script adds (TLS termination,
# no-egress connectors, …), expanded once at the helm call.
SET_FLAGS=()
HELM_TIMEOUT="2m"

if [[ "$MODE" == "aws" ]]; then
    HELM_TIMEOUT="300s"
    # shellcheck source=ssm-helpers.sh
    source "$SCRIPT_DIR/ssm-helpers.sh"

    INSTALLED_443="$(kubectl get gateway fangorn -n fangorn-gateway -o jsonpath='{.spec.listeners[?(@.port==443)].name}' 2>/dev/null || true)"
    INSTALLED_VALUES="$(helm get values fangorn-gateway -n fangorn-gateway -a -o json 2>/dev/null || true)"
    [[ -z "$INSTALLED_VALUES" ]] && INSTALLED_VALUES='{}'
    INSTALLED_RANGES="$(jq -r '(.envoyService.loadBalancerSourceRanges // []) | join(",")' <<< "$INSTALLED_VALUES" 2>/dev/null || true)"

    # ---------------------------------------------------------------------
    # The edge contract: one JSON document naming where TLS terminates, on
    # which port, which certificate is presented, and where the load balancer
    # sits (its scheme and any addresses pinned to it).
    #
    # The deployment config is authoritative — it is where the operator
    # DECLARES the edge, and _deploy-common.sh has already exported it as
    # FANGORN_EDGE. The SSM parameter the CDK ingress stack publishes is the
    # fallback for a run with no config resolved (FANGORN_SKIP_CONFIG, or a
    # target that has none). Neither uses a "none" sentinel: a field that is
    # unset is an empty string, and an absent document means no edge TLS.
    # ---------------------------------------------------------------------
    EDGE_JSON="${FANGORN_EDGE:-}"
    EDGE_SOURCE="deployment config"
    if [[ -z "$EDGE_JSON" ]]; then
        EDGE_JSON="$(get_ssm "/fangorn/${TARGET}/gateway/edge" 2>/dev/null || true)"
        EDGE_SOURCE="/fangorn/${TARGET}/gateway/edge"
    fi
    if [[ -z "$EDGE_JSON" ]]; then
        # No contract anywhere. "No contract published" is not "no TLS wanted":
        # the ingress stack publishes the edge document, so its absence on an
        # environment that was terminating TLS means the stack has not run yet
        # (SKIP_CDK, FANGORN_SKIP_CONFIG, a target with no config file).
        # Defaulting to none there would strip the 443 listener from a healthy
        # environment, so refuse when the legacy termination parameter says TLS
        # was on. (That lookup is removable one release after every environment
        # publishes the edge document.)
        LEGACY_TERMINATION="$(get_ssm "/fangorn/${TARGET}/gateway/tls-termination" 2>/dev/null || true)"
        if [[ -n "$LEGACY_TERMINATION" && "$LEGACY_TERMINATION" != "none" ]]; then
            echo "ERROR: no edge contract at /fangorn/${TARGET}/gateway/edge, but this" >&2
            echo "       environment previously terminated TLS (${LEGACY_TERMINATION})." >&2
            echo "       Deploy the CDK ingress stack first, or export FANGORN_EDGE —" >&2
            echo "       defaulting to no TLS would remove its 443 listener." >&2
            exit 1
        fi
        # No contract and no history of one: no edge TLS. The review posture (no
        # certificate, reached on the load balancer's own address over HTTP).
        EDGE_JSON='{"termination":"none"}'
        EDGE_SOURCE="default (no edge contract published)"
    fi
    if ! jq -e . >/dev/null 2>&1 <<< "$EDGE_JSON"; then
        echo "ERROR: edge contract from ${EDGE_SOURCE} is not valid JSON:" >&2
        echo "       $EDGE_JSON" >&2
        echo "       Re-run the CDK ingress stack, or fix edge: in" >&2
        echo "       config/deployments/${CLUSTER_SPEC}.yaml." >&2
        exit 1
    fi
    edge_field() { jq -r --arg k "$1" '.[$k] // "" | tostring' <<< "$EDGE_JSON"; }
    EDGE_TERMINATION="$(edge_field termination)"
    if [[ "$EDGE_TERMINATION" == "none" && -n "$INSTALLED_443" ]]; then
        echo "ERROR: the resolved edge terminates no TLS, but the installed gateway" >&2
        echo "       serves a 443 listener. Proceeding would remove it. Set edge.tls" >&2
        echo "       in config/deployments/${CLUSTER_SPEC}.yaml, or export FANGORN_EDGE." >&2
        exit 1
    fi
    EDGE_HOSTNAME="$(edge_field hostname)"
    EDGE_TLS_SECRET="$(edge_field tlsSecretName)"
    EDGE_TLS_POLICY="$(edge_field tlsPolicy)"
    echo "Edge (${EDGE_SOURCE}): termination=${EDGE_TERMINATION:-none}" \
         "port=$(edge_field port)" \
         "host=${EDGE_HOSTNAME:-<load balancer address>}" \
         "cert=$(edge_field certificateSource)" \
         "scheme=$(edge_field scheme)"

    SPEC="${CLUSTER_SPEC:-$TARGET}"
    ENV_FILE="$INFRA_DIR/helm/gateway/values-${SPEC}.yaml"
    TPL_FILE="$INFRA_DIR/helm/gateway/values-${SPEC}.yaml.tpl"

    # Both temporary values files, removed on every exit path. Declared and
    # trapped here, before either exists, so neither the resolved template (set
    # only for a .tpl spec) nor the profile overlay can leak on the other's path.
    RESOLVED=""
    FEATURES_ONLY=""
    trap 'rm -f "$RESOLVED" "$FEATURES_ONLY"' EXIT

    # components.yaml FIRST, so the per-env file below can override it — the same
    # order helm-deploy-fangorn.sh uses.
    VALUES_FILES+=("$INFRA_DIR/config/components.yaml")
    add_global_values

    if [[ -n "${VALUES_FILE:-}" ]]; then
        VALUES_FILES+=("$VALUES_FILE")
    elif [[ -f "$ENV_FILE" ]]; then
        VALUES_FILES+=("$ENV_FILE")
    elif [[ -f "$TPL_FILE" ]]; then
        # Templated values file → envsubst. Both values are CloudFormation
        # outputs, published only when they exist — an absent parameter must not
        # abort the deploy (there is no certificate ARN at all when Envoy
        # terminates).
        EIP_ALLOCATIONS="$(get_ssm "/fangorn/${TARGET}/gateway/eip-allocations" 2>/dev/null || true)"
        ACM_CERTIFICATE_ARN="$(get_ssm "/fangorn/${TARGET}/gateway/acm-certificate-arn" 2>/dev/null || true)"
        export EIP_ALLOCATIONS ACM_CERTIFICATE_ARN
        RESOLVED="$(mktemp)"
        envsubst < "$TPL_FILE" > "$RESOLVED"
        # An SSM-derived load-balancer annotation that rendered empty is worse
        # than one left out: the controller reconciles "" as a request with no
        # value and wedges Service reconciliation while every pod stays healthy.
        # Refuse rather than ship one — the source parameter is absent for this
        # edge shape, not the intent to set it.
        EMPTY_LB_ANNOTATIONS="$(grep -oE 'aws-load-balancer-[a-z0-9-]+: *""' "$RESOLVED" || true)"
        if [[ -n "$EMPTY_LB_ANNOTATIONS" ]]; then
            echo "ERROR: ${TPL_FILE##*/} rendered a load-balancer annotation with an" >&2
            echo "       empty value — its SSM source is not published for '${TARGET}':" >&2
            printf '         %s\n' "$EMPTY_LB_ANNOTATIONS" >&2
            echo "       Deploy the CDK ingress stack for '${TARGET}' so the parameter" >&2
            echo "       exists, or drop the annotation from the values template for" >&2
            echo "       this edge shape." >&2
            exit 1
        fi
        VALUES_FILES+=("$RESOLVED")
    else
        echo "ERROR: no gateway values file for spec '${SPEC}'." >&2
        echo "       Expected helm/gateway/values-${SPEC}.yaml or" >&2
        echo "       helm/gateway/values-${SPEC}.yaml.tpl." >&2
        echo "       There is no fallback to another environment's file: inheriting" >&2
        echo "       one hands this environment that one's MCP routes and edge ACL." >&2
        echo "       Scaffold from values-template.yaml with 'make new-env TARGET=${TARGET}'," >&2
        echo "       or pass VALUES_FILE=<path>." >&2
        exit 1
    fi

    # The deployment profile, LAST — which heavy subsystems this environment runs
    # is a platform-wide decision, and the fangorn chart already takes it from
    # clusters/<spec>/values.yaml. Layering it after this chart's per-env file
    # leaves exactly one source for it: a gateway values file that disagreed would
    # render routes for a subsystem the platform never deployed, or none for one it
    # did, and requests to it fall through to the UI catch-all as 307s, not 404s.
    #
    # Only the `features` block is taken. The rest of that file is platform-shaped
    # and several of its keys (mlops, observability, global) mean different things
    # to this chart.
    CLUSTER_VALUES="$INFRA_DIR/clusters/${SPEC}/values.yaml"
    FEATURES_ONLY="$(mktemp)"
    features_block "$CLUSTER_VALUES" > "$FEATURES_ONLY"
    if [[ -s "$FEATURES_ONLY" ]]; then
        echo "Deployment profile: clusters/${SPEC}/values.yaml"
        VALUES_FILES+=("$FEATURES_ONLY")
    elif [[ -f "$CLUSTER_VALUES" ]]; then
        # Said out loud: silence here is indistinguishable from an overlay that
        # applied, and the difference is whether this environment's mlops routes
        # exist at all. A file with no block and no file at all are different
        # things — the second usually means CLUSTER_SPEC names an env that was
        # never scaffolded.
        echo "Deployment profile: clusters/${SPEC}/values.yaml declares no features" \
             "block — using the config/components.yaml defaults"
    else
        echo "Deployment profile: no clusters/${SPEC}/values.yaml — using the" \
             "config/components.yaml defaults"
    fi

    # Data-plane image → the ECR mirror. The chart's EnvoyProxy CR overrides the
    # controller's config, so without this the proxy pulls envoy from docker.io
    # no matter what install-operators.sh pinned — the mirrored image goes unused
    # and the gateway cannot start where there is no public egress.
    SET_FLAGS+=("--set" "envoyProxy.image=$(fangorn_image_prefix "$ECR_REGISTRY" "$TARGET")/envoyproxy/envoy:${ENVOY_PROXY_IMAGE_VERSION}")

    # Tell the chart where TLS terminates, so the Gateway's 443 listener matches
    # the load balancer the ingress stack built. The chart defaults to `none`
    # (HTTP only) — correct for local k3s — so every terminating edge must say so
    # here. There is deliberately no `gateway.hostname` override: the 443
    # listener does not depend on knowing a hostname, and injecting one would
    # mask a regression of that rule.
    case "$EDGE_TERMINATION" in
        none)
            ;;
        nlb)
            SET_FLAGS+=("--set" "gateway.tlsTermination=nlb")
            if [[ -n "$EDGE_TLS_POLICY" ]]; then
                SET_FLAGS+=("--set" "envoyService.annotations.service\.beta\.kubernetes\.io/aws-load-balancer-ssl-negotiation-policy=${EDGE_TLS_POLICY}")
            fi
            ;;
        envoy)
            if [[ -z "$EDGE_TLS_SECRET" ]]; then # pragma: allowlist secret
                echo "ERROR: the edge terminates TLS at Envoy but names no TLS secret." >&2
                echo "       Set edge.tlsSecretName in config/deployments/${CLUSTER_SPEC}.yaml" >&2
                echo "       to a kubernetes.io/tls secret in the fangorn-gateway namespace." >&2
                exit 1
            fi
            SET_FLAGS+=("--set" "gateway.tlsTermination=envoy")
            SET_FLAGS+=("--set" "gateway.tlsSecretName=${EDGE_TLS_SECRET}")
            ;;
        *)
            echo "ERROR: unrecognised edge termination '${EDGE_TERMINATION}'." >&2
            echo "       Expected none, nlb, or envoy (from ${EDGE_SOURCE})." >&2
            exit 1
            ;;
    esac

    # Both ends must not terminate. A values file carrying the load balancer's
    # ssl-cert annotation while the edge says Envoy terminates means the load
    # balancer decrypts and re-sends plain HTTP into a listener expecting TLS —
    # every request fails, and the cause is invisible from either side alone.
    if [[ "$EDGE_TERMINATION" == "envoy" ]]; then
        for f in "${VALUES_FILES[@]}"; do
            if grep -q "aws-load-balancer-ssl-cert" "$f" 2>/dev/null; then
                src="$f"
                [[ "$f" == "${RESOLVED:-}" ]] && src="$TPL_FILE"
                echo "WARNING: ${src##*/} sets the load balancer's aws-load-balancer-ssl-cert" >&2
                echo "         annotation, but this edge terminates TLS at Envoy. Remove the" >&2
                echo "         ssl-* annotations so the load balancer passes TLS through." >&2
            fi
        done
    fi

    # Load balancer scheme + static addresses — fields of the same edge contract
    # read above, because where the load balancer sits is part of the edge, not a
    # second thing to look up. `internet-facing` is today's behavior: the per-env
    # values file already carries the scheme and the eip-allocations annotation,
    # so nothing is overridden. `internal` has no public address, so the scheme
    # and the pinned private addresses are set here — the values files predate the
    # internal path and carry neither.
    EDGE_SCHEME="$(edge_field scheme)"
    if [[ "${EDGE_SCHEME:-internet-facing}" == "internal" ]]; then
        LB_ANNOTATION_PREFIX='service\.beta\.kubernetes\.io/aws-load-balancer'
        SET_FLAGS+=("--set" "envoyService.annotations.${LB_ANNOTATION_PREFIX}-scheme=internal")
        EDGE_PRIVATE_IPS="$(jq -r '(.privateIps // []) | join(",")' <<< "$EDGE_JSON")"
        if [[ -n "$EDGE_PRIVATE_IPS" ]]; then
            # Commas separate list members in `helm --set`, so escape them to keep
            # the whole list as one annotation value.
            SET_FLAGS+=("--set" "envoyService.annotations.${LB_ANNOTATION_PREFIX}-private-ipv4-addresses=${EDGE_PRIVATE_IPS//,/\\,}")
            echo "Internal load balancer pinned to private addresses: ${EDGE_PRIVATE_IPS}"
        else
            echo "Internal load balancer; addresses chosen by it (none pinned)."
        fi
    fi

    EDGE_SOURCE_RANGES="$(jq -r '(.sourceRanges // []) | join(",")' <<< "$EDGE_JSON")"
    if [[ -z "$EDGE_SOURCE_RANGES" && -n "$INSTALLED_RANGES" ]]; then
        echo "ERROR: the resolved edge declares no sourceRanges, but the installed" >&2
        echo "       gateway restricts the load balancer to ${INSTALLED_RANGES}." >&2
        echo "       Proceeding would drop that ACL and open it to every admitted" >&2
        echo "       source. Set edge.sourceRanges in config/deployments/${CLUSTER_SPEC}.yaml," >&2
        echo "       or declare 0.0.0.0/0 to widen it deliberately." >&2
        exit 1
    fi
    if [[ -n "$EDGE_SOURCE_RANGES" ]]; then
        # `--set list={a,b,c}` REPLACES the chart default rather than unioning, so
        # no gateway values file may declare an allowlist (it would be silently
        # overridden here) — test_no_gateway_values_file_declares_source_ranges.
        SET_FLAGS+=("--set" "envoyService.loadBalancerSourceRanges={${EDGE_SOURCE_RANGES}}")
        if [[ ",${EDGE_SOURCE_RANGES}," == *",0.0.0.0/0,"* ]]; then
            echo "Edge ACL: ${EDGE_SOURCE_RANGES} — includes 0.0.0.0/0, open to every source."
        else
            echo "Edge ACL restricted to: ${EDGE_SOURCE_RANGES}"
        fi
    else
        echo "Edge ACL: no restriction (load balancer answers any admitted source)."
    fi
else
    # MODE=local
    VALUES_FILES+=("$INFRA_DIR/config/components.yaml")
    add_global_values
    VALUES_FILES+=("$INFRA_DIR/helm/gateway/values-local.yaml")
    VALUES_FILES+=("$INFRA_DIR/clusters/local/values.yaml")
fi

# No-egress mode: the gateway must drop HTTPRoutes for external connectors too,
# not just the fangorn chart dropping their Deployments. FANGORN_CONNECTORS_EXTERNAL
# comes from the deployment config via _deploy-common.sh; when it
# is explicitly false, tell the gateway chart so gateway.componentEnabled agrees
# with the platform chart. Unset → chart default (connectors on), unchanged.
if [[ "${FANGORN_CONNECTORS_EXTERNAL:-}" == "false" ]]; then
    SET_FLAGS+=("--set" "connectors.externalDataEnabled=false")
fi

VALUES_FLAGS=()
for f in "${VALUES_FILES[@]}"; do
    VALUES_FLAGS+=("-f" "$f")
done
# Length-checked so the expansion is empty-array-safe under `set -u`.
if [[ ${#SET_FLAGS[@]} -gt 0 ]]; then
    VALUES_FLAGS+=("${SET_FLAGS[@]}")
fi

echo "Deploying gateway → ${TARGET} (MODE=${MODE})"
if ! helm upgrade --install fangorn-gateway "$INFRA_DIR/helm/gateway" \
    "${VALUES_FLAGS[@]}" \
    --namespace fangorn-gateway --create-namespace \
    --wait --timeout "$HELM_TIMEOUT"; then

    echo "--- Gateway deploy failed. Diagnosing ---" >&2
    kubectl get pods -n fangorn-gateway -o wide 2>/dev/null || true
    describe_not_ready_pods fangorn-gateway 30
    kubectl get events -n fangorn-gateway --sort-by='.lastTimestamp' 2>/dev/null | tail -20 >&2
    exit 1
fi

# Local mode: also wait for the Gateway resource to be Programmed.
# (AWS path's --wait covers this via HelmRelease readiness; local doesn't.)
if [[ "$MODE" == "local" ]]; then
    echo "Waiting for Gateway to be programmed..."
    kubectl wait --for=condition=Programmed gateway/fangorn -n fangorn-gateway --timeout=120s \
        || echo "Warning: Gateway not programmed yet"
fi

echo "✓ Gateway deploy complete"
