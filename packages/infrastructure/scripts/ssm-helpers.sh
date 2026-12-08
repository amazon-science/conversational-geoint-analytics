#!/usr/bin/env bash
# Shared SSM parameter helpers for CI/CD scripts.
# Source this file: . packages/infrastructure/scripts/ssm-helpers.sh

get_ssm() { aws ssm get-parameter --name "$1" --query "Parameter.Value" --output text; }

# Aurora master user — the same value as DATABASE_CONFIG.username in
# aws/lib/config/constants.ts (renaming it would replace the cluster).
DB_ADMIN_USER_DEFAULT="fangorn_admin"

# Export all database and cache SSM parameters for envsubst templates.
# Usage: export_infra_vars /fangorn/<env>
export_infra_vars() {
  local SSM="$1"
  export DB_HOST=$(get_ssm "${SSM}/database/endpoint")
  export DB_PROXY_ENDPOINT=$(get_ssm "${SSM}/database/proxy-endpoint" 2>/dev/null || echo "$DB_HOST")
  export DB_NAME=$(get_ssm "${SSM}/database/name")
  export CACHE_ENDPOINT=$(get_ssm "${SSM}/cache/endpoint" 2>/dev/null || echo "")
  export CACHE_PORT=$(get_ssm "${SSM}/cache/port" 2>/dev/null || echo "6379")
  # IAM database auth toggle (review/integ). CDK publishes this from the same
  # flag it used to configure the RDS Proxy, so pod auth mode can never drift
  # from the proxy's. Absent parameter (older envs) → "false".
  export DB_IAM_AUTH=$(get_ssm "${SSM}/database/iam-auth" 2>/dev/null || echo "false")
  # TLS is enforced at the Aurora engine (rds.force_ssl=1) in EVERY topology —
  # both behind the proxy and connecting to the cluster endpoint directly — so
  # the DSN must ALWAYS require it, regardless of proxy or IAM auth. Do not
  # reintroduce a proxy-vs-direct heuristic: keying sslmode off the host emits a
  # plaintext DSN whenever the proxy is absent.
  export DB_SSL_MODE="require"
}

# Resolve an admin (master user) PostgreSQL DSN for out-of-band maintenance —
# review schema resets, CI row sweeps. Prints the DSN, or nothing and exits 1.
#
# Under IAM database auth there is no password to find: the DSN carries a
# freshly minted IAM token, authorized by whichever role the caller assumed
# (rds-db:connect on the cluster's fangorn_admin dbuser — the CI role has it).
# The host is the CLUSTER endpoint, because the master user is not registered
# with the RDS Proxy. The token is percent-encoded: it is a presigned query
# string, and its `&`/`=`/`%` would otherwise be read as URL structure.
#
# Under password auth it reads the fangorn-db-credentials Secret, exactly as the
# callers used to inline. Secrets Manager is never read here.
# Usage: DSN="$(db_admin_dsn "$TARGET")" || echo "no DSN"
db_admin_dsn() {
  local target="$1" ssm="/fangorn/$1"
  local iam host port name user token encoded dsn

  iam="$(get_ssm "${ssm}/database/iam-auth" 2>/dev/null || echo "${DB_IAM_AUTH:-false}")"
  if [[ "$iam" == "true" ]]; then
    host="$(get_ssm "${ssm}/database/endpoint" 2>/dev/null || echo "")"
    port="$(get_ssm "${ssm}/database/port" 2>/dev/null || echo "5432")"
    name="$(get_ssm "${ssm}/database/name" 2>/dev/null || echo "")"
    user="${DB_ADMIN_USER:-$DB_ADMIN_USER_DEFAULT}"
    [[ -n "$host" && -n "$name" ]] || return 1
    token="$(aws rds generate-db-auth-token \
        --hostname "$host" --port "$port" --username "$user" 2>/dev/null)" || return 1
    [[ -n "$token" ]] || return 1
    encoded="$(jq -rn --arg t "$token" '$t|@uri' 2>/dev/null)" || return 1
    [[ -n "$encoded" ]] || return 1
    printf 'postgresql://%s:%s@%s:%s/%s?sslmode=require' \
      "$user" "$encoded" "$host" "$port" "$name"
    return 0
  fi

  dsn="$(kubectl get secret fangorn-db-credentials -n fangorn-platform \
      -o jsonpath='{.data.POSTGRES_DSN}' 2>/dev/null | base64 -d 2>/dev/null)" || dsn=""
  if [[ -n "$dsn" ]]; then
    printf '%s' "$dsn"
    return 0
  fi
  return 1
}
