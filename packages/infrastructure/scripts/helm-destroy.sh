#!/usr/bin/env bash
# Tears down a review environment to bare EKS. Safe to invoke from CI or by
# hand.
#
# Usage:
#   TARGET=review2 ./helm-destroy.sh
#
# Required env:
#   TARGET                — environment name (kubeconfig must already point at fangorn-${TARGET})
#
# Optional env:
#   NAMESPACE_TIMEOUT     — per-namespace delete timeout (default: 3m)
#   GLOBAL_TIMEOUT_S      — overall wall-clock budget in seconds; warn if
#                            exceeded (default: 720, i.e. 12m). The script
#                            does NOT abort on overrun — just emits a clear
#                            line at the end so CI logs make slow runs
#                            visible before the GitLab 15m hard timeout.
#
# See also: cleanup-orphan-crds.sh — sweeps the same operator CRDs on their own
# (invoked as the on_failure job after destroy:helm so a timed-out teardown
# can never leave CRDs accumulating across deploys).
#
# Invariants (each re-stated at the step that depends on it):
#   - Order: workloads → CRs → operators → CRDs → namespaces. Custom resources
#     MUST be deleted while their controller is still running, or finalizers
#     wedge them; strip finalizers as a backstop when it is already gone.
#   - Every step is explicitly bounded (kubectl/helm --timeout, no unbounded
#     `--wait`) so the whole script fits in the CI job's 15min budget.

set -euo pipefail

: "${TARGET:?TARGET required (e.g. review2)}"
NAMESPACE_TIMEOUT="${NAMESPACE_TIMEOUT:-3m}"
GLOBAL_TIMEOUT_S="${GLOBAL_TIMEOUT_S:-720}"

# fangorn-auth exists only on an environment that runs the in-cluster Keycloak
# (auth_in_cluster_keycloak); every step below is a no-op where it is absent.
NAMESPACES=(fangorn-platform fangorn-mlops fangorn-observability fangorn-infrastructure fangorn-gateway fangorn-auth)

step() { echo; echo "=== $* ==="; }
ks() { kubectl "$@" 2>/dev/null || true; }

# shellcheck source=./ssm-helpers.sh
. "$(dirname "${BASH_SOURCE[0]}")/ssm-helpers.sh"
# shellcheck source=./_keycloak-operator-lib.sh
. "$(dirname "${BASH_SOURCE[0]}")/_keycloak-operator-lib.sh"
hu() { helm uninstall "$@" --ignore-not-found --timeout=2m 2>/dev/null || true; }

# Strip finalizers from every instance of $kind in $namespace, then delete.
# Use this for any CRD whose controller may not be running.
strip_and_delete() {
    local kind="$1" ns="$2"
    local items
    items="$(ks get "$kind" -n "$ns" -o name)"
    [[ -z "$items" ]] && return 0
    while IFS= read -r item; do
        ks patch "$item" -n "$ns" --type=merge -p '{"metadata":{"finalizers":null}}'
    done <<<"$items"
    ks delete "$kind" --all -n "$ns" --timeout=60s
}

# Same, but cluster-scoped.
strip_and_delete_cluster() {
    local kind="$1"
    local items
    items="$(ks get "$kind" -o name)"
    [[ -z "$items" ]] && return 0
    while IFS= read -r item; do
        ks patch "$item" --type=merge -p '{"metadata":{"finalizers":null}}'
    done <<<"$items"
    ks delete "$kind" --all --timeout=60s
}

# Pre-mint ONE EKS token and bake it into a throwaway static-token kubeconfig,
# so every kubectl/helm call below skips the `aws eks get-token` exec-credential
# plugin. `aws eks update-kubeconfig` (in .review-eks-base) wires auth through
# that plugin, and client-go re-invokes it on EVERY process it spawns — there is
# no cross-process credential cache — with each invocation paying ~2.5s of
# AWS-CLI / botocore cold-start. This script makes ~80 serial kubectl/helm
# calls, so the plugin alone burns ~3min of the 15min job budget. One token is
# valid ~15min (the whole budget). Best-effort: on any failure we leave the
# original kubeconfig in place (auth still works, just slower).
TEARDOWN_TMP_KUBECONFIG=""
cleanup_tmp_kubeconfig() { [[ -n "$TEARDOWN_TMP_KUBECONFIG" ]] && rm -f "$TEARDOWN_TMP_KUBECONFIG"; }
trap cleanup_tmp_kubeconfig EXIT

cache_eks_token() {
    command -v jq >/dev/null 2>&1 || { echo "  jq unavailable — skipping token cache."; return 0; }
    local raw cmd token cred
    raw="$(kubectl config view --minify --raw -o json 2>/dev/null)" || return 0
    # Only meaningful when the current context authenticates via an exec plugin.
    jq -e '.users[0].user.exec' >/dev/null 2>&1 <<<"$raw" || {
        echo "  current context has no exec-credential plugin — nothing to cache."
        return 0
    }
    # Replay the plugin exactly as client-go would: same command, args, and env.
    cmd="$(jq -r '.users[0].user.exec.command' <<<"$raw")"
    local args=() envs=()
    while IFS= read -r a; do args+=("$a"); done \
        < <(jq -r '.users[0].user.exec.args[]?' <<<"$raw")
    while IFS= read -r e; do envs+=("$e"); done \
        < <(jq -r '.users[0].user.exec.env[]? | "\(.name)=\(.value)"' <<<"$raw")
    if ((${#envs[@]})); then
        cred="$(env "${envs[@]}" "$cmd" "${args[@]}" 2>/dev/null)" || return 0
    else
        cred="$("$cmd" "${args[@]}" 2>/dev/null)" || return 0
    fi
    token="$(jq -r '.status.token // empty' <<<"$cred")"
    [[ -z "$token" ]] && { echo "  WARN: could not pre-mint token — keeping exec-plugin kubeconfig."; return 0; }
    TEARDOWN_TMP_KUBECONFIG="$(mktemp)"
    jq --arg tok "$token" '.users[0].user = {"token": $tok}' <<<"$raw" > "$TEARDOWN_TMP_KUBECONFIG"
    export KUBECONFIG="$TEARDOWN_TMP_KUBECONFIG"
    echo "  pre-minted one EKS token; kubectl/helm now skip the per-call exec plugin."
}

START=$(date +%s)
step "Targeting fangorn-${TARGET}"
cache_eks_token
kubectl config current-context
kubectl get ns

# ---------------------------------------------------------------------------
# 0. Reset review-env DB schemas.
#    Review Postgres (RDS) is NOT torn down with the env — it's a persistent
#    RDS instance. db-init only ever runs `CREATE SCHEMA IF NOT EXISTS` +
#    `dbmate up` (unapplied migrations only), so without an explicit reset a
#    long-lived review env accumulates rows across every pipeline run
#    (cross-test dataset debris that pollutes ListWorkspaceDatasets and confuses
#    debugging). Drop the per-service schemas + migration bookkeeping so the
#    NEXT deploy's db-init recreates everything fresh and idempotently.
#
#    This MUST run FIRST — later steps tear down the namespace the psql pod runs
#    in (and, under password auth, the k8s Secret the fallback reads).
step "Resetting review-env DB schemas"
reset_review_schemas() {
    # The admin DSN comes from db_admin_dsn: an IAM token against the cluster
    # endpoint under IAM database auth, the fangorn-db-credentials Secret under
    # password auth. The master user's privileges are what db-init uses for
    # CREATE SCHEMA, so it can DROP them too. A missing DSN is reported loudly —
    # a skipped reset leaves cross-pipeline debris and stale migration
    # bookkeeping in the persistent review RDS, which must never look like a
    # clean teardown.
    local dsn db_name
    if ! dsn="$(db_admin_dsn "$TARGET")"; then
        echo "  WARN: schema reset SKIPPED — could not resolve an admin DSN for" >&2
        echo "        ${TARGET} (IAM token for fangorn_admin, or the" >&2
        echo "        fangorn-db-credentials Secret). The next deploy inherits this" >&2
        echo "        env's schemas and rows; reset them by hand before relying on it." >&2
        return 0
    fi
    # SCOPE GUARD: only reset THIS env's own DB. Refuse to run against a
    # shared/unknown database name so a sibling env sharing the RDS instance is
    # never wiped.
    db_name="$(printf '%s' "$dsn" | sed -E 's#.*/([^/?]+).*#\1#')"
    echo "  target DB: ${db_name}"
    if [[ -z "$db_name" || "$db_name" == "postgres" ]]; then
        echo "  refusing to reset shared/unknown DB '${db_name}' — skipping (scope guard)."
        return 0
    fi
    # Drop per-service schemas AND migration bookkeeping. Without dropping
    # public.schema_migrations, the next deploy's backfill + dbmate treat the
    # baseline migrations as already-applied and skip recreating the dropped
    # tables (see db-init-job.yaml).
    ks run --rm -i "schema-reset-$$" \
        --image=public.ecr.aws/docker/library/postgres:17-alpine \
        --restart=Never -n fangorn-platform -- \
        psql "$dsn" -v ON_ERROR_STOP=1 -c "
            DROP SCHEMA IF EXISTS warden, xylem, entmoot, capabilities CASCADE;
            DROP TABLE IF EXISTS public.schema_migrations;
        "
    echo "  schemas + migration bookkeeping dropped; next deploy recreates them fresh."
}
reset_review_schemas

# ---------------------------------------------------------------------------
# 1. Helm releases that own application workloads (no CRDs of their own).
#    These can go first — they only own Deployments/Services/ConfigMaps.
# ---------------------------------------------------------------------------
step "Uninstalling application Helm releases"
hu fangorn -n fangorn-platform
hu fangorn-gateway -n fangorn-gateway
hu fangorn-observability -n fangorn-observability
# The in-cluster Keycloak: removes the Keycloak and KeycloakRealmImport CRs while
# the Keycloak Operator still runs. Its CNPG Cluster and Secrets are kept
# (helm.sh/resource-policy: keep) — step 2 deletes the Cluster.
hu fangorn-auth -n fangorn-auth

# ---------------------------------------------------------------------------
# 2. Custom resources owned by operators we're about to remove.
#    Delete CRs FIRST while controllers are still up, so finalizers process.
#    Strip finalizers as a backstop — controllers may already be gone if a
#    prior teardown attempt partially completed.
# ---------------------------------------------------------------------------
step "Deleting MLOps custom resources"
for ns in fangorn-mlops fangorn-platform; do
    strip_and_delete jobs.batch "$ns"
    strip_and_delete inferenceservices.serving.kserve.io "$ns"
    strip_and_delete flinkdeployments.flink.apache.org "$ns"
    strip_and_delete sparkapplications.sparkoperator.k8s.io "$ns"
done

# The in-cluster Keycloak's CRs: any the fangorn-auth uninstall left, and the
# kept CNPG Cluster (its instance pods and PVC are owned by it, so they go too).
step "Deleting in-cluster Keycloak custom resources"
strip_and_delete keycloakrealmimports.k8s.keycloak.org fangorn-auth
strip_and_delete keycloaks.k8s.keycloak.org fangorn-auth
strip_and_delete clusters.postgresql.cnpg.io fangorn-auth

step "Deleting ExternalSecrets (must run before ESO uninstall)"
for ns in "${NAMESPACES[@]}"; do
    strip_and_delete externalsecrets.external-secrets.io "$ns"
done
strip_and_delete_cluster clustersecretstores.external-secrets.io
strip_and_delete_cluster clusterexternalsecrets.external-secrets.io

# ---------------------------------------------------------------------------
# 3. Operator Helm releases. Reverse install order. Each release's CRDs
#    survive the uninstall (helm doesn't delete CRDs by default) — we sweep
#    them in step 5.
# ---------------------------------------------------------------------------
step "Uninstalling operator Helm releases"
hu external-dns -n fangorn-infrastructure
hu spark-operator -n fangorn-infrastructure
hu flink-kubernetes-operator -n fangorn-infrastructure
hu external-secrets -n fangorn-infrastructure
hu kserve -n fangorn-infrastructure
hu kserve-crd -n fangorn-infrastructure
# After fangorn-observability (step 1) removed the `otel` CR while it still ran.
hu opentelemetry-operator -n fangorn-infrastructure
# Likewise after the release removed the Grafana and GrafanaDatasource CRs.
hu grafana-operator -n fangorn-infrastructure
# And after it removed the FluentBit and Cluster* CRs (the FluentBit finalizer
# needs the operator running).
hu fluent-operator -n fangorn-infrastructure
# After step 2 removed the CNPG Cluster. The uninstall takes its webhook
# configurations; its CRDs are kept (helm.sh/resource-policy: keep) — step 5.
hu cloudnative-pg -n fangorn-infrastructure
# The Keycloak Operator is not a Helm release. keycloak_operator_teardown
# (_keycloak-operator-lib.sh, the same path `make clean-all` takes) deletes its
# objects by label and then its CRDs; step 2 already removed its CRs.
keycloak_operator_teardown 2>/dev/null \
    || echo "  WARN: Keycloak Operator teardown incomplete — step 5 sweeps its CRDs."
hu cert-manager -n fangorn-infrastructure
hu envoy-gateway -n fangorn-gateway
# metrics-server's Deployment goes with this uninstall, but the cluster-scoped
# APIService it registers does NOT — step 3b sweeps it.
hu metrics-server -n fangorn-infrastructure

# ---------------------------------------------------------------------------
# 3b. Orphaned aggregated APIServices. metrics-server registers a CLUSTER-scoped
#     APIService (v1beta1.metrics.k8s.io) backed by a Service in
#     fangorn-infrastructure. Uninstalling the chart / deleting the namespace
#     removes that backend but NOT the APIService — it has no ownerReference to
#     anything namespaced. A dangling aggregated APIService then makes the
#     kube-apiserver's group discovery return an error, and the namespace
#     controller does a FULL discovery to finalize ANY terminating namespace.
#     Result: every namespace below wedges in Terminating with
#     NamespaceDeletionDiscoveryFailure until the APIService is gone — the
#     review-env teardown timeout.
#
#     Delete any aggregated APIService whose backing Service we're about to
#     remove (or already have). Enumerate by backing-service namespace so we
#     only ever touch APIServices this platform owns — never core/EKS ones like
#     v1.metrics.eks.amazonaws.com (kube-system). Idempotent + self-healing:
#     also clears APIServices left dangling by a PRIOR timed-out teardown.
step "Deleting orphaned aggregated APIServices"
orphan_apiservices() {
    command -v jq >/dev/null 2>&1 || { ks delete apiservice v1beta1.metrics.k8s.io --ignore-not-found --timeout=30s; return 0; }
    local names
    names="$(ks get apiservices -o json | jq -r --argjson ns "$(printf '%s\n' "${NAMESPACES[@]}" | jq -R . | jq -s .)" '
        .items[]
        | select(.spec.service != null)
        | select(.spec.service.namespace as $n | $ns | index($n))
        | .metadata.name
    ')"
    [[ -z "$names" ]] && { echo "  none."; return 0; }
    while IFS= read -r name; do
        [[ -z "$name" ]] && continue
        echo "  deleting APIService/$name (backend in a fangorn namespace)"
        ks delete apiservice "$name" --ignore-not-found --timeout=30s
    done <<<"$names"
}
orphan_apiservices

# ---------------------------------------------------------------------------
# 4. Persistent state. PVC delete can hang if the EBS volume hasn't detached;
#    strip finalizers first to make delete instant. The PVs go away with the
#    PVCs because the gp3 StorageClass uses reclaimPolicy: Delete.
# ---------------------------------------------------------------------------
step "Deleting PVCs"
for ns in "${NAMESPACES[@]}"; do
    strip_and_delete persistentvolumeclaims "$ns"
done

# ---------------------------------------------------------------------------
# 5. CRDs from operators. Delete by API group, not label — operator charts
#    don't reliably stamp app.kubernetes.io/* labels on CRDs, so a label-based
#    delete is a no-op for most of them.
# ---------------------------------------------------------------------------
step "Deleting operator CRDs"
CRD_GROUPS=(
    external-secrets.io
    generators.external-secrets.io
    cert-manager.io
    acme.cert-manager.io
    serving.kserve.io
    flink.apache.org
    sparkoperator.k8s.io
    gateway.envoyproxy.io
    gateway.networking.k8s.io
    gateway.networking.x-k8s.io
    opentelemetry.io
    grafana.integreatly.org
    fluentbit.fluent.io
    fluentd.fluent.io
    postgresql.cnpg.io
    k8s.keycloak.org
)
for grp in "${CRD_GROUPS[@]}"; do
    crds="$(ks get crd -o name | grep "\.${grp}$" || true)"
    [[ -z "$crds" ]] && continue
    # shellcheck disable=SC2086
    ks delete --timeout=60s $crds
done

# ---------------------------------------------------------------------------
# 6. Sweep leftover Secrets / ConfigMaps / SAs that aren't Helm-managed
#    (e.g. ExternalSecret target Secrets, manually-injected aws-credentials).
# ---------------------------------------------------------------------------
step "Sweeping leftover non-Helm resources"
for ns in "${NAMESPACES[@]}"; do
    ks delete secrets --all -n "$ns" --timeout=60s
    ks delete configmaps --all -n "$ns" --timeout=60s
    ks delete serviceaccount --all -n "$ns" --field-selector=metadata.name!=default --timeout=60s
done
ks delete clusterrolebinding -l app.kubernetes.io/managed-by=Helm --timeout=60s
ks delete clusterrole -l app.kubernetes.io/managed-by=Helm --timeout=60s
# The Fluent Operator creates the Fluent Bit DaemonSet's ClusterRole and
# ClusterRoleBinding itself (fluent-operator-fluent-bit[-<FluentBit CR>], no Helm
# label) and its FluentBit finalizer never deletes them.
fluent_rbac="$(ks get clusterrolebinding,clusterrole -o name | grep '/fluent-operator-fluent-bit' || true)"
# shellcheck disable=SC2086
[[ -n "$fluent_rbac" ]] && ks delete --timeout=60s $fluent_rbac

# ---------------------------------------------------------------------------
# 7. Namespaces. With every finalizer-bearing resource cleared above (and the
#    orphaned APIServices gone in step 3b, so discovery succeeds), these should
#    terminate within seconds.
#
#    Fire all deletes NON-blocking, then wait once with a shared budget. A
#    per-namespace `--wait --timeout=3m` loop serializes the waits — 5 stuck
#    namespaces would burn 15m and the job would hit GitLab's hard timeout
#    BEFORE the step-8 force-finalize fallback ever runs. One bounded wait
#    guarantees step 8 always gets a turn to self-heal any straggler.
# ---------------------------------------------------------------------------
step "Deleting namespaces"
ns_refs=()
for ns in "${NAMESPACES[@]}"; do
    ks delete namespace "$ns" --ignore-not-found --wait=false
    ns_refs+=("namespace/$ns")
done
echo "  waiting up to ${NAMESPACE_TIMEOUT} for namespaces to terminate..."
# Use kubectl (not ks) so a wait timeout is observable — ks swallows non-zero.
kubectl wait --for=delete "${ns_refs[@]}" --timeout="$NAMESPACE_TIMEOUT" 2>/dev/null \
    || echo "  some namespaces still Terminating — step 8 will force-finalize them."

# ---------------------------------------------------------------------------
# 8. Final defense: any namespace stuck Terminating means a finalizer slipped
#    through. Strip it from every remaining resource and force the namespace
#    out via the /finalize subresource.
# ---------------------------------------------------------------------------
step "Force-finalize any namespace still Terminating"
for ns in "${NAMESPACES[@]}"; do
    phase="$(ks get ns "$ns" -o jsonpath='{.status.phase}')"
    [[ "$phase" != "Terminating" ]] && continue
    echo "  $ns is stuck Terminating — stripping resource finalizers"
    while IFS= read -r line; do
        [[ -z "$line" ]] && continue
        kind="${line%%/*}"
        name="${line##*/}"
        ks patch "$kind" "$name" -n "$ns" --type=merge -p '{"metadata":{"finalizers":null}}'
    done < <(ks api-resources --verbs=list --namespaced -o name | xargs -I {} kubectl get {} -n "$ns" --ignore-not-found -o name 2>/dev/null)
    ks get ns "$ns" -o json | jq '.spec.finalizers = []' \
        | ks replace --raw "/api/v1/namespaces/${ns}/finalize" -f -
done

ELAPSED=$(($(date +%s) - START))
echo
if (( ELAPSED > GLOBAL_TIMEOUT_S )); then
    echo "=== Done in ${ELAPSED}s — exceeded GLOBAL_TIMEOUT_S=${GLOBAL_TIMEOUT_S}s ==="
    echo "WARN: teardown ran long. Recent EBS detach delays or finalizer" \
         "races may be the cause. Investigate before the next run risks" \
         "the GitLab 15m hard timeout."
else
    echo "=== Done in ${ELAPSED}s (budget ${GLOBAL_TIMEOUT_S}s) ==="
fi
kubectl get ns
