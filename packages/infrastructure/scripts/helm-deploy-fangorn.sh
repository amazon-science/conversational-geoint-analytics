#!/usr/bin/env bash
# Helm deploy of the fangorn platform chart. One source of truth for both
# local k3s (humans iterating via `make dev-platform`) and AWS deploys
# (review/integ and any new region).
#
# Usage:
#   # AWS (default mode):
#   TARGET=integ CONTENT_HASH_PYTHON=<hash> CONTENT_HASH_UI=<hash> \
#     ./helm-deploy-fangorn.sh
#
#   # Local k3s:
#   MODE=local ./helm-deploy-fangorn.sh
#
# Required env (AWS):
#   TARGET                 — environment name
#   CONTENT_HASH_PYTHON    — image tag for fangorn-python
#   CONTENT_HASH_UI        — image tag for fangorn-ui
#
# Required env (local) — defaults provided:
#   .env file at repo root with S3_BUCKET, S3_REGION (sourced for object storage)
#
# Optional env:
#   CONTENT_HASH_FLINK / CONTENT_HASH_SPARK   — image tags when those services build (AWS)
#   PYTHON_IMAGE_TAG / UI_IMAGE_TAG           — python / ui image tag used as given, no
#                                               ctx- prefix, e.g. a rebuilt image (AWS)
#   CLUSTER_SPEC                              — overlay subdir (default derived from TARGET)
#   GATEWAY_URL                               — override; AWS-only
#   FANGORN_GATEWAY_TUNNEL                    — 1: clients use a port-forward, so
#                                               GATEWAY_URL is http://localhost:3000
#   FANGORN_RELEASE                           — the commit deployed, set on the pods
#                                               (default: git HEAD, -dirty if modified)
#   SKIP_HOOKS                                — true|false (default false). Pass --no-hooks
#                                               to helm so chart hooks (db-init pre-upgrade
#                                               Job) don't run — e.g. redeploying app config
#                                               without touching the database.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_deploy-common.sh
source "$SCRIPT_DIR/_deploy-common.sh"
# shellcheck source=_diagnose-lib.sh
source "$SCRIPT_DIR/_diagnose-lib.sh"

# Stale Helm state recovery (both modes — same problem either side)
# pending-install   → uninstall (nothing serving traffic yet)
# pending-upgrade   → rollback (preserves prior revision; protects live traffic)
# pending-rollback  → rollback (same reason)
# failed            → rollback to last deployed revision, or uninstall if none
STATUS="$(helm status fangorn -n fangorn-platform -o json 2>/dev/null | jq -r '.info.status' || true)"
case "$STATUS" in
    pending-install)
        echo "Stale fangorn (pending-install) — uninstalling"
        helm uninstall fangorn -n fangorn-platform --no-hooks 2>/dev/null || true
        ;;
    pending-upgrade|pending-rollback)
        echo "Stale fangorn (${STATUS}) — rolling back to last good revision"
        helm rollback fangorn -n fangorn-platform --wait --timeout 5m 2>/dev/null || true
        ;;
    failed)
        LAST_GOOD="$(helm history fangorn -n fangorn-platform -o json 2>/dev/null | jq -r '[.[] | select(.status == "deployed")] | last | .revision // empty')"
        if [ -z "$LAST_GOOD" ]; then
            echo "Fangorn in failed state with no successful revision — uninstalling"
            helm uninstall fangorn -n fangorn-platform --no-hooks 2>/dev/null || true
        else
            echo "Fangorn in failed state — rolling back to revision ${LAST_GOOD}"
            helm rollback fangorn "$LAST_GOOD" -n fangorn-platform --wait --timeout 5m 2>/dev/null || true
        fi
        ;;
esac

# Mode-specific values resolution: each mode produces a list of -f files and a
# list of --set args, then a single helm upgrade --install runs below.

VALUES_FILES=()
SET_ARGS=()
HELM_TIMEOUT="10m"

HOOK_ARGS=()
if [[ "${SKIP_HOOKS:-false}" == "true" ]]; then
    HOOK_ARGS+=(--no-hooks)
fi

# FANGORN_SKIP_CONFIG skips value/config resolution and the deploy summary — a
# LOCAL test seam so the cert-materialization step and the helm invocation can
# be exercised offline (VALUES_FILES/SET_ARGS stay empty). Fenced to MODE=local:
# with it set against a real deploy the release below would be rewritten to bare
# chart defaults (no image tags, no auth, no bucket), a full-platform outage.
if [[ "${FANGORN_SKIP_CONFIG:-false}" == "true" && "$MODE" != "local" ]]; then
    echo "ERROR: FANGORN_SKIP_CONFIG is a local test seam; refused for MODE=$MODE" >&2
    exit 1
fi
if [[ "${FANGORN_SKIP_CONFIG:-false}" != "true" ]]; then

if [[ "$MODE" == "aws" ]]; then
    if [[ -z "${CONTENT_HASH_PYTHON:-}" ]]; then
        echo "ERROR: CONTENT_HASH_PYTHON is required for MODE=aws (run image build first)" >&2
        exit 1
    fi
    if [[ -z "${CONTENT_HASH_UI:-}" ]]; then
        echo "ERROR: CONTENT_HASH_UI is required for MODE=aws (run image build first)" >&2
        exit 1
    fi

    # shellcheck source=ssm-helpers.sh
    source "$SCRIPT_DIR/ssm-helpers.sh"

    # Which identity provider this environment runs. The auth stack publishes it
    # from the deployment config's `identity.provider`, so SSM is the transport and the
    # config file stays the single source. Absent parameter (environments
    # deployed before the toggle existed) → cognito.
    export AUTH_PROVIDER="$(get_ssm "/fangorn/${TARGET}/auth/provider" 2>/dev/null || echo "cognito")"

    # Both providers' vars are declared empty first: envsubst substitutes every
    # ${VAR} in the template, so the unused provider's keys must exist (as empty)
    # or its placeholders would render literally.
    export COGNITO_REGION="" COGNITO_USER_POOL_ID="" COGNITO_CLIENT_ID="" COGNITO_MACHINE_CLIENT_ID="" COGNITO_DOMAIN="" COGNITO_ISSUER=""
    export KEYCLOAK_URL="" KEYCLOAK_ISSUER_URL="" KEYCLOAK_REALM="" KEYCLOAK_CLIENT_ID="" KEYCLOAK_INTERNAL_URL=""

    if [[ "$AUTH_PROVIDER" == "cognito" ]]; then
        export COGNITO_REGION="$(get_ssm "/fangorn/${TARGET}/cognito/region")"
        export COGNITO_USER_POOL_ID="$(get_ssm "/fangorn/${TARGET}/cognito/user-pool-id")"
        export COGNITO_CLIENT_ID="$(get_ssm "/fangorn/${TARGET}/cognito/client-id")"
        export COGNITO_MACHINE_CLIENT_ID="$(get_ssm "/fangorn/${TARGET}/cognito/machine-client-id")"
        export COGNITO_DOMAIN="$(get_ssm "/fangorn/${TARGET}/cognito/domain")"
        # Issuer URL comes from SSM (written by the auth stack with the partition-
        # correct DNS suffix) rather than being rebuilt from region + a hardcoded
        # amazonaws.com in the template — the two would disagree in China/ISO
        # partitions and Warden would reject every token.
        export COGNITO_ISSUER="$(get_ssm "/fangorn/${TARGET}/cognito/issuer-url")"
    elif [[ "$AUTH_PROVIDER" == "keycloak" ]]; then
        export KEYCLOAK_URL="$(get_ssm "/fangorn/${TARGET}/keycloak/url")"
        export KEYCLOAK_REALM="$(get_ssm "/fangorn/${TARGET}/keycloak/realm")"
        export KEYCLOAK_CLIENT_ID="$(get_ssm "/fangorn/${TARGET}/keycloak/client-id")"
        export KEYCLOAK_ISSUER_URL="${KEYCLOAK_URL}"
        export KEYCLOAK_INTERNAL_URL="${KEYCLOAK_URL}"
        export COGNITO_MACHINE_CLIENT_ID="fangorn-api"
    else
        echo "ERROR: Unknown auth provider: $AUTH_PROVIDER" >&2
        exit 1
    fi


    export TOKEN_KEY_ARN="$(get_ssm "/fangorn/${TARGET}/kms/token-encryption-key-arn")"
    # Bucket name comes from SSM (written by the storage stack), like every other
    # CDK output here, rather than being rebuilt as fangorn-${TARGET}-data: a
    # second copy of the naming rule drifts silently, and a wrong guess points
    # pods at a bucket another account may own (S3 names are global).
    export S3_DATA_BUCKET="$(get_ssm "/fangorn/${TARGET}/s3/data-bucket")"
    # Workspace reader role (eks stack). Absent on a stack that
    # predates it → empty, and the chart renders no ARN; nothing reads it unless
    # FANGORN_STORAGE_SCOPED_CREDENTIALS (env contract) is true. This also hides
    # SSM auth/throttle errors: before the flag can be on, fail when it is true
    # and this ARN is empty, rather than fall back to the platform role.
    export STORAGE_READER_ROLE_ARN="$(get_ssm "/fangorn/${TARGET}/iam/workspace-reader-role-arn" 2>/dev/null || echo "")"
    # Also exports DB_IAM_AUTH, published by CDK.
    export_infra_vars "/fangorn/${TARGET}"

    # Resolve the gateway URL. The host has ONE source — the deployment config's
    # edge.hostname (FANGORN_DOMAIN_NAME, sourced above) — with a cdk.json fallback
    # for envs that predate the deployment config, matching discover-endpoint.sh. NLB
    # fallback is a single non-blocking check (the gateway's LB may not exist yet
    # at this point in the deploy; discover-endpoint.sh does the real waiting in
    # the register phase).
    if [[ -z "${GATEWAY_URL:-}" ]]; then
        DOMAIN="${FANGORN_DOMAIN_NAME:-}"
        if [[ -z "$DOMAIN" ]]; then
            DOMAIN="$(jq -r --arg env "$TARGET" '.context[$env].domainName // empty' \
                "$INFRA_DIR/aws/cdk.json" 2>/dev/null || true)"
        fi
        if [[ -n "$DOMAIN" ]]; then
            export GATEWAY_URL="https://${DOMAIN}"
        elif [[ "${FANGORN_GATEWAY_TUNNEL:-}" == "1" ]]; then
            # Clients reach the gateway through a port-forward
            # (gateway-tunnel.sh), so the UI's auth origin is the tunnel's
            # local end, the same as local development.
            export GATEWAY_URL="http://localhost:3000"
        else
            # Select the Envoy gateway's LB by its owning-gateway label, never
            # by type=LoadBalancer across namespaces: other LoadBalancer
            # services (Keycloak in fangorn-auth) would match too and jsonpath
            # concatenates every hit into one space-joined, invalid URL.
            NLB_HOST="$(kubectl get svc -n fangorn-gateway \
                -l gateway.envoyproxy.io/owning-gateway-name=fangorn \
                -o jsonpath='{.items[0].status.loadBalancer.ingress[0].hostname}' 2>/dev/null || true)"
            export GATEWAY_URL="${NLB_HOST:+http://${NLB_HOST}:3000}"
        fi
    fi

    export FANGORN_DB_PROXY_ENABLED="${FANGORN_DB_PROXY_ENABLED:-true}"

    VALUES_TPL="$INFRA_DIR/helm/fangorn/values.yaml.tpl"
    VALUES_OUT="$(mktemp)"
    trap 'rm -f "$VALUES_OUT"' EXIT
    envsubst < "$VALUES_TPL" > "$VALUES_OUT"
    while IFS= read -r file; do VALUES_FILES+=("$file"); done < <(platform_values_files "$VALUES_OUT")

    ECR_PREFIX="$(fangorn_image_prefix "$ECR_REGISTRY" "$TARGET")"

    # The predictor keeps the python hash tag when PYTHON_IMAGE_TAG names a
    # rebuilt image.
    _predictor_tag="$(deployed_image_tag "" "$CONTENT_HASH_PYTHON")"
    _python_tag="$(deployed_image_tag "${PYTHON_IMAGE_TAG:-}" "$CONTENT_HASH_PYTHON")"
    _ui_tag="$(deployed_image_tag "${UI_IMAGE_TAG:-}" "$CONTENT_HASH_UI")"

    # The third-party images Fangorn rebuilds are in ECR under their ship tags
    # (image_ship_tag), which change whenever a build input does.
    # shellcheck source=_manifest-lib.sh
    source "$SCRIPT_DIR/_manifest-lib.sh"
    _kubectl_tag="$(image_ship_tag kubectl)" || exit 1
    _postgres_tag="$(image_ship_tag postgres)" || exit 1
    _dbmate_tag="$(image_ship_tag dbmate)" || exit 1
    _litellm_tag="$(image_ship_tag litellm)" || exit 1
    _ollama_tag="$(image_ship_tag ollama)" || exit 1

    SET_ARGS+=(
        --set "global.imageRegistry=${ECR_PREFIX}"
        --set "global.pythonRepository=$(fangorn_first_party_image "$ECR_REGISTRY" "$TARGET" python)"
        --set "global.pythonImageTag=${_python_tag}"
        --set "global.predictorRepository=$(fangorn_first_party_image "$ECR_REGISTRY" "$TARGET" predictor)"
        --set "global.predictorImageTag=${_predictor_tag}"
        --set "global.uiRepository=$(fangorn_first_party_image "$ECR_REGISTRY" "$TARGET" ui)"
        --set "global.uiImageTag=${_ui_tag}"
        --set "sparkCompaction.image.repository=$(fangorn_first_party_image "$ECR_REGISTRY" "$TARGET" spark)"
        --set "dbInit.kubectlTag=${_kubectl_tag}"
        --set "dbInit.postgresTag=${_postgres_tag}"
        --set "dbInit.dbmateTag=${_dbmate_tag}"
        --set "litellm.image.tag=${_litellm_tag}"
        --set "ollama.image.tag=${_ollama_tag}"
    )
    [[ -n "${CONTENT_HASH_FLINK:-}" ]] && SET_ARGS+=(--set "flinkStreaming.image.tag=ctx-${CONTENT_HASH_FLINK}")
    [[ -n "${CONTENT_HASH_SPARK:-}" ]] && SET_ARGS+=(--set "sparkCompaction.image.tag=ctx-${CONTENT_HASH_SPARK}")

    HELM_TIMEOUT="1200s"

else
    # MODE=local
    if [[ -f "$REPO_ROOT/.env" ]]; then
        set -a
        # shellcheck disable=SC1091
        source "$REPO_ROOT/.env"
        set +a
    fi

    if [[ -z "${S3_BUCKET:-}" ]]; then
        echo "ERROR: S3_BUCKET not set (expected in $REPO_ROOT/.env)" >&2
        exit 1
    fi
    : "${S3_REGION:="$AWS_DEFAULT_REGION"}"

    # JWT_SECRET signs UI (better-auth) sessions. Not committed to any values
    # file — pin it in .env to keep sessions stable across redeploys, or leave it
    # unset and get a fresh random one each deploy (you re-login; fine for local).
    : "${JWT_SECRET:=$(openssl rand -base64 32)}"

    while IFS= read -r file; do VALUES_FILES+=("$file"); done < <(platform_values_files)

    SET_ARGS+=(
        --set "ui.env.JWT_SECRET=${JWT_SECRET}"
        --set "global.hostSourcePath=$REPO_ROOT"
        --set "global.hostSourceUid=$(id -u)"
        --set "global.hostSourceGid=$(id -g)"
        --set "objectStorage.bucket=$S3_BUCKET"
        --set "objectStorage.region=$S3_REGION"
        --set "mlflow.env.MLFLOW_S3_ARTIFACT_ROOT=s3://${S3_BUCKET}/mlflow"
        # A local k3s has no registry: it pulls the upstream references, which
        # `make build-third-party` replaces with the rebuilds when it has run.
        # So the upstream tags here, not the ship tags the chart defaults to.
        --set "dbInit.kubectlTag=${KUBECTL_VERSION}"
        --set "dbInit.postgresTag=${POSTGRES_VERSION}"
        --set "dbInit.dbmateTag=${DBMATE_VERSION}"
        --set "litellm.image.tag=${LITELLM_IMAGE_VERSION}"
        --set "ollama.image.tag=${OLLAMA_IMAGE_VERSION}"
    )
fi

# The commit this deploy came from, which the platform's own pods get as
# FANGORN_RELEASE. A FANGORN_RELEASE in the environment (CI: CI_COMMIT_SHA) or in
# .env wins; otherwise the checkout's HEAD, with -dirty for uncommitted changes.
# A REPO_ROOT that is not itself a git checkout (a synced copy without .git)
# sets nothing rather than the commit of some repository above it.
if [[ -z "${FANGORN_RELEASE:-}" ]]; then
    _toplevel="$(git -C "$REPO_ROOT" rev-parse --show-toplevel 2>/dev/null || true)"
    if [[ -n "$_toplevel" && "$_toplevel" == "$(cd "$REPO_ROOT" && pwd -P)" ]]; then
        FANGORN_RELEASE="$(git -C "$REPO_ROOT" rev-parse HEAD)"
        git -C "$REPO_ROOT" diff --quiet HEAD -- || FANGORN_RELEASE+="-dirty"
    fi
fi
# --set-string: a SHA of digits alone would otherwise become a number.
[[ -n "${FANGORN_RELEASE:-}" ]] && SET_ARGS+=(--set-string "global.release=${FANGORN_RELEASE}")

# Ad-hoc --set passthrough (space-separated key=value pairs). Applied last, so it
# overrides values files — e.g. `make dev-mlops` sets features.mlops.enabled=true.
if [[ -n "${EXTRA_HELM_SET:-}" ]]; then
    for _kv in $EXTRA_HELM_SET; do
        SET_ARGS+=(--set "$_kv")
    done
fi

echo "═══════════════════════════════════════════════════════════════════════════════"
echo "  Helm deploy fangorn → ${TARGET} (MODE=${MODE})"
echo "═══════════════════════════════════════════════════════════════════════════════"
echo "  CLUSTER_SPEC          = $CLUSTER_SPEC"
echo "  FANGORN_RELEASE       = ${FANGORN_RELEASE:-(unset)}"
[[ "${SKIP_HOOKS:-false}" == "true" ]] && echo "  SKIP_HOOKS            = true (--no-hooks: db-init will NOT run)"
[[ "$MODE" == "aws" ]] && echo "  ECR_PREFIX            = $ECR_PREFIX"
[[ -n "${GATEWAY_URL:-}" ]] && echo "  GATEWAY_URL           = $GATEWAY_URL"
if [[ "$MODE" == "aws" ]]; then
    echo "  Image tags:"
    echo "    python    = ${_python_tag}"
    echo "    predictor = ${_predictor_tag}"
    echo "    ui        = ${_ui_tag}"
    echo "    flink     = ${CONTENT_HASH_FLINK:+ctx-${CONTENT_HASH_FLINK}}${CONTENT_HASH_FLINK:-(skipped)}"
    echo "    spark     = ${CONTENT_HASH_SPARK:+ctx-${CONTENT_HASH_SPARK}}${CONTENT_HASH_SPARK:-(skipped)}"
else
    echo "  hostSourcePath        = $REPO_ROOT"
    echo "  S3_BUCKET             = $S3_BUCKET"
fi
echo "═══════════════════════════════════════════════════════════════════════════════"
fi  # end FANGORN_SKIP_CONFIG guard

# A real (non-skip) deploy that resolved zero values files would roll the release
# to bare chart defaults — refuse it BEFORE any cluster-mutating step (SA
# adoption, cert materialization) below, not just before helm. Only the local
# test seam above legitimately runs with an empty set.
if [[ "${FANGORN_SKIP_CONFIG:-false}" != "true" && ${#VALUES_FILES[@]} -eq 0 ]]; then
    echo "ERROR: no values files resolved for TARGET=$TARGET — refusing to deploy chart defaults" >&2
    exit 1
fi

# An EKS environment can already have these SAs without Helm's ownership
# metadata, and Helm refuses to install over them ("resource already exists").
# Adopt them with the chart's keep policy, so a rollback that runs before an
# upgrade has applied the chart's copy still leaves them in place.
if [[ "$MODE" == "aws" ]]; then
    for NS_SA in fangorn-platform:fangorn-platform fangorn-mlops:fangorn-platform fangorn-mlops:fangorn-predictor; do
        NS="${NS_SA%%:*}"; SA="${NS_SA##*:}"
        if kubectl get sa "$SA" -n "$NS" &>/dev/null; then
            kubectl annotate sa "$SA" -n "$NS" \
                meta.helm.sh/release-name=fangorn \
                meta.helm.sh/release-namespace=fangorn-platform \
                helm.sh/resource-policy=keep --overwrite
            kubectl label sa "$SA" -n "$NS" \
                app.kubernetes.io/managed-by=Helm --overwrite
        fi
    done
fi

# Resolve the certs manifest from the CLUSTER_SPEC (with a TARGET override), the
# same way every other config/deployments lookup keys off the spec. The review
# fleet's interchangeable slots (review1..N) share ONE spec (review), so a shared
# review-certs.yaml resolves; CLUSTER_SPEC==TARGET everywhere else makes this a
# no-op. TARGET is tried first so a per-slot override stays possible.
CERTS_MANIFEST="${FANGORN_CERTS_MANIFEST:-}"
if [[ -z "$CERTS_MANIFEST" ]]; then
    for _candidate in "$INFRA_DIR/config/deployments/${TARGET}-certs.yaml" \
                      "$INFRA_DIR/config/deployments/${CLUSTER_SPEC}-certs.yaml"; do
        [[ -f "$_candidate" ]] && { CERTS_MANIFEST="$_candidate"; break; }
    done
fi
MATERIALIZE_CERTS="${FANGORN_MATERIALIZE_CERTS:-$SCRIPT_DIR/materialize-certs.sh}"
if [[ -n "$CERTS_MANIFEST" && -f "$CERTS_MANIFEST" ]]; then
    CERTS_DIR="${FANGORN_CERTS_DIR:-$(dirname "$CERTS_MANIFEST")/certs}"
    # The CA bundle is mounted in fangorn-mlops too (mlflow, the reaper), so
    # replicate it there; the script skips the extra namespace when it is absent
    # (MLOps disabled), and never replicates the platform-only client certs.
    if [[ -d "$CERTS_DIR" ]]; then
        "$MATERIALIZE_CERTS" \
            --manifest "$CERTS_MANIFEST" \
            --certs-dir "$CERTS_DIR" \
            --namespace fangorn-platform \
            --ca-namespace fangorn-mlops
    else
        echo "WARNING: $CERTS_MANIFEST declares cert secrets but $CERTS_DIR is absent" >&2
        echo "         (cert material is git-ignored) — verifying the declared secrets" >&2
        echo "         already exist rather than materializing them." >&2
        "$MATERIALIZE_CERTS" \
            --manifest "$CERTS_MANIFEST" \
            --certs-dir "$CERTS_DIR" \
            --namespace fangorn-platform \
            --ca-namespace fangorn-mlops \
            --verify-only
    fi
fi

VALUES_FLAGS=()
for f in ${VALUES_FILES[@]+"${VALUES_FILES[@]}"}; do
    VALUES_FLAGS+=("-f" "$f")
done

diagnose_and_exit() {
    echo "--- Helm deploy failed. Diagnosing ---" >&2

    # The pre-install hooks run BEFORE any workload, so when one of them fails
    # the release never reaches a state the pod sweep below can describe — it
    # prints a healthy-looking cluster and nothing about the actual failure.
    # Report the hook jobs first, and by job rather than by pod, so a job whose
    # pod was already replaced by a backoff retry still yields its logs.
    echo "=== Jobs (fangorn-platform) ===" >&2
    kubectl get jobs -n fangorn-platform 2>/dev/null || true
    # Query each job's fields separately rather than in one jsonpath row: an
    # absent `.status.succeeded` (any job still in flight) makes kubectl emit
    # fewer columns than asked for, which silently shifts every later field.
    for JOB in $(kubectl get jobs -n fangorn-platform \
        -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' 2>/dev/null); do
        SUCCEEDED=$(kubectl get job "$JOB" -n fangorn-platform \
            -o jsonpath='{.status.succeeded}' 2>/dev/null)
        [[ "$SUCCEEDED" == "1" ]] && continue
        # Skip the recurring CronJob children (schedulers, reapers): one is
        # usually mid-flight and has nothing to do with the deploy.
        OWNER=$(kubectl get job "$JOB" -n fangorn-platform \
            -o jsonpath='{.metadata.ownerReferences[0].kind}' 2>/dev/null)
        [[ "$OWNER" == "CronJob" ]] && continue
        echo "--- Job ${JOB} (not succeeded) ---" >&2
        kubectl describe job "$JOB" -n fangorn-platform 2>/dev/null | tail -25 >&2
        echo "--- Logs job/${JOB} ---" >&2
        kubectl logs "job/${JOB}" -n fangorn-platform \
            --all-containers --tail=200 2>/dev/null >&2 || true
    done

    for NS in fangorn-platform fangorn-mlops; do
        echo "=== Namespace: ${NS} ===" >&2
        kubectl get pods -n "$NS" -o wide 2>/dev/null || true
        # Not-ready pods, not just non-Running ones (see _diagnose-lib.sh).
        not_ready_pods "$NS" | while read -r pod; do
            [[ -z "$pod" ]] && continue
            echo "--- Describe ${NS}/${pod} ---" >&2
            kubectl describe pod "$pod" -n "$NS" 2>/dev/null | tail -20
            # 200, not 30: db-init runs four containers, and --all-containers
            # splits the budget across them — a 30-line tail truncated the
            # migration error that caused the failure.
            echo "--- Logs ${NS}/${pod} ---" >&2
            kubectl logs "$pod" -n "$NS" --all-containers --tail=200 2>/dev/null || true
        done
        kubectl get events -n "$NS" --sort-by='.lastTimestamp' 2>/dev/null | tail -20 >&2
    done
    exit 1
}

require_mikefarah_yq() {
    yq --version 2>/dev/null | grep -q 'mikefarah' || {
        echo "ERROR: yq (mikefarah v4) is required to read the deployed release" >&2
        exit 1
    }
}

RELEASE_NAMESPACE=fangorn-platform
CONTAINERS_EXPR='[.spec.template.spec, .spec.jobTemplate.spec.template.spec] | .[] | select(.) | ((.initContainers // []) + (.containers // []))[]'
WORKLOAD_KINDS_EXPR='select(.kind == "Deployment" or .kind == "StatefulSet" or .kind == "DaemonSet" or .kind == "CronJob")'

# Exit 0 when the deployed release renders a container that lists an env name twice.
release_repeats_an_env_name() {
    helm get manifest fangorn -n "$RELEASE_NAMESPACE" 2>/dev/null \
        | yq -N "$CONTAINERS_EXPR | [.env[]?.name] | join(\" \")" \
        | awk '{delete seen; for (i = 1; i <= NF; i++) if (seen[$i]++) found = 1} END {exit !found}'
}

# One "<kind>/<namespace>/<name> <container> <env name>" line per env entry, read
# from workload manifests or from a kubectl List of them.
workload_env_names() {
    yq -N "(.items[]? // .) | $WORKLOAD_KINDS_EXPR | (.kind + \"/\" + (.metadata.namespace // \"$RELEASE_NAMESPACE\") + \"/\" + .metadata.name) as \$w | $CONTAINERS_EXPR | .name as \$c | .env[]?.name | \$w + \" \" + \$c + \" \" + ." \
        | LC_ALL=C sort -u
}

# Fail when a live workload lacks an env name the release renders for it.
verify_live_env_matches_release() {
    local manifest rendered live missing
    manifest=$(helm get manifest fangorn -n "$RELEASE_NAMESPACE")
    rendered=$(workload_env_names <<<"$manifest")
    live=$(yq "$WORKLOAD_KINDS_EXPR | .metadata.namespace = (.metadata.namespace // \"$RELEASE_NAMESPACE\")" <<<"$manifest" \
        | kubectl get -f - -o yaml | workload_env_names)
    missing=$(LC_ALL=C comm -23 <(echo "$rendered") <(echo "$live"))
    if [[ -n "$missing" ]]; then
        echo "ERROR: live workloads lack env vars the release renders:" >&2
        echo "$missing" >&2
        exit 1
    fi
    echo "✓ Every live workload carries the env vars the release renders"
}

UPGRADE_ARGS=(
    upgrade --install fangorn "$INFRA_DIR/helm/fangorn"
    ${VALUES_FLAGS[@]+"${VALUES_FLAGS[@]}"}
    --namespace "$RELEASE_NAMESPACE"
    --create-namespace
    --timeout "$HELM_TIMEOUT"
    ${HOOK_ARGS[@]+"${HOOK_ARGS[@]}"}
    ${SET_ARGS[@]+"${SET_ARGS[@]}"}
)

# Upgrading from a release that lists an env name twice to one that lists it
# once deletes every entry with that name. One unwaited upgrade drops the name;
# the upgrade below adds it back. See docs/deployment/verification-and-teardown.md.
require_mikefarah_yq
if release_repeats_an_env_name; then
    echo "The deployed release lists an env name twice; upgrading once without --wait"
    helm "${UPGRADE_ARGS[@]}" || diagnose_and_exit
fi

helm "${UPGRADE_ARGS[@]}" --wait || diagnose_and_exit
verify_live_env_matches_release

# Enforcement starts only once the release carries this deploy's policies.
NETWORK_POLICY_FILE="$INFRA_DIR/clusters/${CLUSTER_SPEC}/network-policy.yaml"
if [[ -f "$NETWORK_POLICY_FILE" ]]; then
    echo "Enabling NetworkPolicy enforcement ($NETWORK_POLICY_FILE)"
    kubectl apply -f "$NETWORK_POLICY_FILE"
fi

if [[ "$MODE" == "aws" ]]; then
    "$SCRIPT_DIR/verify-network-policy-enforcement.sh"
fi

echo ""
echo "✓ Helm deploy fangorn complete"
