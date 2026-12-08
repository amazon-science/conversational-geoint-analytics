#!/usr/bin/env bash
# The operator's package sources, for the scripts that build the python and ui
# images (bundle.sh, dev-push.sh) and for the deploy's CDK npm install
# (bootstrap-env.sh, deploy-aws.sh).
#
# Provides:
#   load_source_args       — fills the SOURCE_ARGS array with the --build-arg
#                            list build-sources-args.sh prints for
#                            docker/build-sources.local.env (empty when there is
#                            none); returns non-zero on a bad file
#   install_repo_npm_deps  — `npm ci` in the repo root, the CDK app's workspace,
#                            against those sources: NPM_REGISTRY as --registry,
#                            and the CA certificates in docker/ca/ added to any
#                            NODE_EXTRA_CA_CERTS already set. With neither, npm's
#                            own registry and CA config apply.
#
# Expand it as ${SOURCE_ARGS[@]+"${SOURCE_ARGS[@]}"} so an empty list is safe
# under set -u on bash 3.2.

_BUILD_SOURCES_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

SOURCE_ARGS=()
load_source_args() {
  local args_text
  args_text=$(sh "$_BUILD_SOURCES_LIB_DIR/build-sources-args.sh") || return 1
  SOURCE_ARGS=()
  while IFS= read -r arg; do
    [[ -n "$arg" ]] && SOURCE_ARGS+=("$arg")
  done <<< "$args_text"
  return 0
}

install_repo_npm_deps() {
  local infra_dir repo_root arg cert registry="" ca_bundle="" status=0
  infra_dir="$(cd "$_BUILD_SOURCES_LIB_DIR/.." && pwd)"
  repo_root="$(cd "$infra_dir/../.." && pwd)"
  load_source_args || return 1
  for arg in ${SOURCE_ARGS[@]+"${SOURCE_ARGS[@]}"}; do
    case "$arg" in
      --build-arg=NPM_REGISTRY=*) registry="${arg#--build-arg=NPM_REGISTRY=}" ;;
    esac
  done
  local -a npm_args=(ci --silent) npm_env=()
  if [[ -n "$registry" ]]; then
    npm_args+=(--registry "$registry")
  fi
  for cert in "$infra_dir"/docker/ca/*.pem "$infra_dir"/docker/ca/*.crt; do
    if [[ -f "$cert" ]]; then
      if [[ -z "$ca_bundle" ]]; then
        ca_bundle=$(mktemp)
        if [[ -f "${NODE_EXTRA_CA_CERTS:-}" ]]; then
          cat "$NODE_EXTRA_CA_CERTS" >> "$ca_bundle"
        fi
        npm_env=("NODE_EXTRA_CA_CERTS=$ca_bundle")
      fi
      cat "$cert" >> "$ca_bundle"
    fi
  done
  (cd "$repo_root" && env ${npm_env[@]+"${npm_env[@]}"} npm "${npm_args[@]}") || status=$?
  [[ -z "$ca_bundle" ]] || rm -f "$ca_bundle"
  if [[ $status -ne 0 ]]; then
    echo "ERROR: npm ci failed in $repo_root." >&2
    echo "  Without public internet access, npm needs your registry mirror. Set" >&2
    echo "  NPM_REGISTRY in ${BUILD_SOURCES:-$infra_dir/docker/build-sources.local.env}" >&2
    echo "  (the file the image builds read), or npm's own npm_config_registry or .npmrc." >&2
    echo "  A mirror behind a private CA also needs that CA in $infra_dir/docker/ca/." >&2
    return 1
  fi
}
