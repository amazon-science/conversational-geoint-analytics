#!/usr/bin/env bash
# Prove that no database username/password login works in an IAM-auth
# environment. Exits non-zero on any finding, and on any check that could not
# reach a verdict.
#
# Usage: verify-db-passwordless.sh <target>
#
# Checks:
#   1. No database credential Secret or ExternalSecret exists in the cluster.
#   2. Every per-service database password the environment still stores
#      (fangorn-<target>-db-<user>) is refused at the cluster endpoint and at the
#      RDS Proxy. The master user has no password (IAM master-user
#      authentication); check 3 proves it is an rds_iam member, so Postgres
#      refuses every password for it.
#   3. Every login role is an rds_iam member, so no password can work for it,
#      including passwords this scan was never given.
#
# 2 and 3 run in a pod in the target cluster (db_password_scan.py), because only
# the cluster has a route to Aurora. Credentials go to the pod on stdin, never
# in its spec. Password-auth environments are reported as not applicable.
#
# Needs: aws (ssm:GetParameter, secretsmanager:GetSecretValue on the
# fangorn-<target>-db-* names, rds generate-db-auth-token), kubectl, jq.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=ssm-helpers.sh
. "$SCRIPT_DIR/ssm-helpers.sh"

TARGET="${1:?usage: verify-db-passwordless.sh <target>}"
SSM="/fangorn/${TARGET}"
PLATFORM_NS="${PLATFORM_NAMESPACE:-fangorn-platform}"
MLOPS_NS="${MLOPS_NAMESPACE:-fangorn-mlops}"
ADMIN_USER="${DB_ADMIN_USER:-$DB_ADMIN_USER_DEFAULT}"
SERVICE_USERS=(warden_user xylem_user entmoot_user capabilities_user mlflow_user)
SCAN_POD="db-password-scan-${CI_PIPELINE_ID:-$$}-${RANDOM}"
err_file="$(mktemp)"
trap 'rm -f "$err_file"' EXIT

failures=0
fail() { echo "FAIL $*"; failures=$((failures + 1)); }
pass() { echo "PASS $*"; }

iam="$(get_ssm "${SSM}/database/iam-auth" 2>/dev/null || echo "false")"
if [[ "$iam" != "true" ]]; then
    echo "NOT APPLICABLE: ${TARGET} uses password database auth (database/iam-auth=${iam})"
    exit 0
fi

cluster_host="$(get_ssm "${SSM}/database/endpoint")"
proxy_host="$(get_ssm "${SSM}/database/proxy-endpoint")"
port="$(get_ssm "${SSM}/database/port" 2>/dev/null || echo 5432)"
dbname="$(get_ssm "${SSM}/database/name")"

# --- 1. Cluster objects -------------------------------------------------------
# A failed read is its own verdict: an empty result from a failed kubectl call
# must never read as "nothing found".
for ns in "$PLATFORM_NS" "$MLOPS_NS"; do
    if ! secrets="$(kubectl get secrets -n "$ns" -o name 2>"$err_file")"; then
        fail "could not list Secrets in ${ns}; credential objects unchecked: $(head -1 "$err_file")"
        continue
    fi
    found="$(grep -E 'db-credentials' <<<"$secrets" || true)"
    if [[ -n "$found" ]]; then
        fail "database credential Secrets in ${ns}: $(echo "$found" | paste -sd' ' -)"
    else
        pass "no database credential Secrets in ${ns}"
    fi
done
if kubectl get crd externalsecrets.external-secrets.io >/dev/null 2>"$err_file"; then
    if ! externalsecrets="$(kubectl get externalsecrets -A -o json 2>"$err_file")"; then
        fail "could not list ExternalSecrets; unchecked: $(head -1 "$err_file")"
    else
        found="$(jq -r --arg p "fangorn-${TARGET}-db-" \
            '.items[] | select([.spec.data[]?.remoteRef.key, .spec.dataFrom[]?.extract.key]
                | any(. != null and startswith($p)))
              | "\(.metadata.namespace)/\(.metadata.name)"' <<<"$externalsecrets")"
        if [[ -n "$found" ]]; then
            fail "ExternalSecrets still sync database secrets: $(echo "$found" | paste -sd' ' -)"
        else
            pass "no ExternalSecret references a fangorn-${TARGET}-db-* secret"
        fi
    fi
elif grep -q 'NotFound' "$err_file"; then
    pass "External Secrets Operator not installed; no ExternalSecrets can exist"
else
    fail "could not check for the ExternalSecret CRD: $(head -1 "$err_file")"
fi
# db-init's password-auth Secrets RBAC. Nothing under IAM auth may write a
# Secret for the database, and Helm never prunes this hook resource itself.
for ns in "$PLATFORM_NS" "$MLOPS_NS"; do
    if ! rbac="$(kubectl get role,rolebinding -n "$ns" -o name 2>"$err_file")"; then
        fail "could not list RBAC in ${ns}; db-init Secrets grant unchecked: $(head -1 "$err_file")"
        continue
    fi
    found="$(grep -E '/fangorn-db-init$' <<<"$rbac" || true)"
    if [[ -n "$found" ]]; then
        fail "db-init still holds a Secrets grant in ${ns}: $(echo "$found" | paste -sd' ' -)"
    else
        pass "no db-init Secrets grant in ${ns}"
    fi
done

# --- 2 and 3. Stored passwords and the role catalogue, from inside the cluster -
# One secret per service user (`fangorn-<env>-db-<user with - for _>`), which
# password-auth topologies still use and IAM-auth ones deleted. Named rather
# than listed so the CI role needs no account-wide secretsmanager:ListSecrets.
# The master secret is left out on purpose (see check 2 above); a password this
# list misses is still covered by check 3.
candidates="[]"
secret_ids=""
for user in "${SERVICE_USERS[@]}"; do
    secret_ids+="${secret_ids:+$'\n'}fangorn-${TARGET}-db-${user//_/-}"
done
while IFS= read -r arn; do
    name="${arn##*:secret:}"
    if ! payload="$(aws secretsmanager get-secret-value --secret-id "$arn" \
            --query SecretString --output text 2>"$err_file")"; then
        if grep -q -E 'ResourceNotFoundException|marked for deletion' "$err_file"; then
            pass "${name}: not stored"
        else
            fail "could not read ${name} (its password stays untested): $(head -1 "$err_file")"
        fi
        continue
    fi
    if ! updated="$(jq -c --argjson s "$payload" --arg src "$name" \
            '. + [ $s | select(.username and .password)
                   | {user: .username, password: .password, source: $src} ]' \
            <<<"$candidates" 2>/dev/null)"; then
        fail "${name} is not a JSON username/password secret; not tested"
        continue
    fi
    candidates="$updated"
done <<<"$secret_ids"
echo "Collected $(jq length <<<"$candidates") stored database password(s) to test"

admin_token="$(aws rds generate-db-auth-token \
    --hostname "$cluster_host" --port "$port" --username "$ADMIN_USER")"

payload="$(jq -n \
    --arg cluster_host "$cluster_host" --arg proxy_host "$proxy_host" \
    --arg port "$port" --arg dbname "$dbname" \
    --arg admin_user "$ADMIN_USER" --arg admin_token "$admin_token" \
    --argjson candidates "$candidates" \
    --argjson service_users "$(printf '%s\n' "${SERVICE_USERS[@]}" | jq -R . | jq -s .)" \
    '{cluster_host: $cluster_host, proxy_host: $proxy_host, port: ($port | tonumber),
      dbname: $dbname, admin_user: $admin_user, admin_token: $admin_token,
      candidates: $candidates, service_users: $service_users}')"

# The platform Python image carries psycopg2; take it from a running workload so
# the scan uses whatever registry and tag this environment deployed. ECR names it
# fangorn-<env>-python; a local registry names it fangorn-python.
image="$(kubectl get deploy -n "$PLATFORM_NS" \
    -o jsonpath='{range .items[*]}{.spec.template.spec.containers[*].image}{"\n"}{end}' \
    | tr ' ' '\n' | grep -m1 -E "(^|/)fangorn(-${TARGET})?-python[:@]" || true)"
if [[ -z "$image" ]]; then
    fail "no platform Python image found in ${PLATFORM_NS} to run the in-cluster scan"
    echo "SUMMARY: ${failures} failure(s)"
    exit 1
fi

# No pre-delete: the name is unique per run, so overlapping runs against one
# environment never touch each other's pod.
scan_status=0
scan_output="$(printf '%s' "$payload" | kubectl run "$SCAN_POD" -i --rm --quiet \
    --restart=Never -n "$PLATFORM_NS" --image="$image" \
    --pod-running-timeout=5m --command -- \
    python -c "$(cat "$SCRIPT_DIR/db_password_scan.py")" 2>&1)" || scan_status=$?
echo "$scan_output"
if grep -q '^SCAN-RESULT: PASS$' <<<"$scan_output"; then
    :
elif grep -q '^SCAN-RESULT: FAIL$' <<<"$scan_output"; then
    fail "in-cluster login scan found a password-capable login (see FAIL lines above)"
else
    fail "in-cluster scan never reported a verdict (kubectl run exit ${scan_status}); this is a launch problem, not a finding"
fi

echo "SUMMARY: ${failures} failure(s)"
[[ "$failures" -eq 0 ]]
