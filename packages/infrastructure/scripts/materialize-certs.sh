#!/usr/bin/env bash
# Materialize NPE/CA-bundle secrets from files on disk, deterministically.
#
# WHY THIS EXISTS
#   A connector's mTLS client cert (NPE cert) and the platform CA bundle are
#   delivered as Kubernetes secrets that the chart mounts BY NAME. When those
#   secrets are created by hand (`kubectl create secret …`), nothing owns them:
#   a redeploy, a reconcile, or another controller can clobber or reset them to a
#   broken state, and the failure surfaces only later as an opaque TLS error.
#
#   This script makes the secret a deterministic function of files declared in a
#   manifest, so EVERY deploy re-materializes it — a broken secret is healed by
#   the next deploy instead of being caused by it — and stamps each secret
#   `immutable: true` so no controller can silently rewrite its data in place
#   (a rotation must delete first, which is visible and blockable). It is
#   idempotent: a secret whose content already matches is left untouched.
#
#   On a content change the new secret is rendered first, then the old one is
#   deleted and the new one created (immutable data can't be edited in place), so
#   a render failure never deletes the good secret; only a create failure in the
#   narrow window after delete would, and a re-run heals it.
#
# USAGE
#   materialize-certs.sh --manifest <certs.yaml> --certs-dir <dir> \
#       [--namespace fangorn-platform] [--ca-namespace <ns>]... \
#       [--dry-run] [--verify-only]
#
#   --ca-namespace replicates the CA-bundle secret into an ADDITIONAL namespace
#   (repeatable). The CA bundle is mounted cross-namespace (fangorn-mlops mounts
#   it too via mlflow / the reaper), and a Secret is namespace-scoped with no
#   in-cluster replicator, so it must be materialized into each. Client certs are
#   consumed only by Roots pods in --namespace and are never replicated.
#
#   --verify-only asserts that every secret the manifest declares already exists
#   in the namespace and creates nothing (no cert material is read). It is for a
#   runner that has the committed manifest but not the git-ignored PEMs — a
#   second operator machine, a rebuilt workstation, an automated redeploy: a
#   credential-less redeploy of an already-provisioned cluster then proceeds
#   instead of aborting, while a genuine first deploy (secret absent AND no
#   material to create it from) still fails loud.
#
# MANIFEST (YAML) — secretName values MUST match what the chart mounts
# (`trust.caBundleSecretName` / per-server `clientCert.secretName`):
#   caBundle:
#     secretName: npe-ca-bundle
#     file: ca.pem              # relative to --certs-dir
#     key: ca.pem               # optional; must match global.caBundle.key (default ca.pem)
#   clientCerts:
#     - secretName: myapi-npe-cert
#       certFile: myapi.crt     # relative to --certs-dir
#       keyFile: myapi.key
#       certKey: tls.crt        # optional; must match clientCert.certKey (default tls.crt)
#       keyKey: tls.key         # optional; must match clientCert.keyKey  (default tls.key)
#
# The cert FILES live outside git (the --certs-dir is .gitignored). Only the
# manifest — which names files and secrets, never key bytes — is committed.

set -euo pipefail

MANIFEST=""
CERTS_DIR=""
NAMESPACE="fangorn-platform"
CA_NAMESPACES=()
DRY_RUN=false
VERIFY_ONLY=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --manifest)     MANIFEST="$2"; shift ;;
    --certs-dir)    CERTS_DIR="$2"; shift ;;
    --namespace)    NAMESPACE="$2"; shift ;;
    --ca-namespace) CA_NAMESPACES+=("$2"); shift ;;
    --dry-run)      DRY_RUN=true ;;
    --verify-only)  VERIFY_ONLY=true ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
  shift
done

usage() {
  echo "Usage: $0 --manifest <certs.yaml> --certs-dir <dir> [--namespace ns] [--ca-namespace ns]... [--dry-run] [--verify-only]" >&2
  exit 1
}

[[ -n "$MANIFEST" ]] || usage
[[ "$VERIFY_ONLY" == "true" || -n "$CERTS_DIR" ]] || usage
if [[ ! -f "$MANIFEST" ]]; then
  echo "Error: manifest not found: $MANIFEST" >&2
  exit 1
fi
required_bins=(yq kubectl)
[[ "$VERIFY_ONLY" == "true" ]] || required_bins+=(sha256sum)
for bin in "${required_bins[@]}"; do
  command -v "$bin" >/dev/null 2>&1 || { echo "Error: '$bin' not found on PATH" >&2; exit 1; }
done

resolve_file() {
  local rel="$1" what="$2" path
  path="$CERTS_DIR/$rel"
  if [[ ! -f "$path" ]]; then
    echo "Error: $what file not found: $path (declared in $MANIFEST)" >&2
    exit 1
  fi
  if [[ ! -s "$path" ]]; then
    echo "Error: $what file is empty: $path" >&2
    exit 1
  fi
  echo "$path"
}

# True when every declared file for a secret is present under --certs-dir. When a
# secret's material is absent (partial material on this runner — a rotation that
# dropped only some PEMs, a second operator machine, a manifest that gained an
# entry before every runner has its file), the caller verifies the existing
# secret instead of aborting the whole platform deploy. A file that is present
# but empty is NOT tolerated here — resolve_file still fails loud on it.
files_present() {
  local f
  for f in "$@"; do [[ -f "$CERTS_DIR/$f" ]] || return 1; done
  return 0
}

# Reject material that is a file and non-empty but not usable TLS material,
# BEFORE it can replace a working secret: a truncated PEM, a CRLF-mangled key,
# or a cert and key from two different rotations would otherwise be applied and
# — being immutable — could not be edited back. Skipped (with a warning) when
# openssl is unavailable, mirroring how the tests skip on missing tooling.
validate_ca_pem() {
  local path="$1"
  command -v openssl >/dev/null 2>&1 || { echo "  (openssl absent — skipping PEM check of $path)" >&2; return 0; }
  openssl x509 -in "$path" -noout >/dev/null 2>&1 \
    || { echo "Error: $path is not a valid PEM certificate" >&2; exit 1; }
}

validate_cert_key_pair() {
  local cert="$1" key="$2"
  command -v openssl >/dev/null 2>&1 || { echo "  (openssl absent — skipping cert/key check)" >&2; return 0; }
  openssl x509 -in "$cert" -noout >/dev/null 2>&1 \
    || { echo "Error: $cert is not a valid PEM certificate" >&2; exit 1; }
  openssl pkey -in "$key" -noout >/dev/null 2>&1 \
    || { echo "Error: $key is not a valid PEM private key" >&2; exit 1; }
  [[ "$(openssl x509 -in "$cert" -noout -pubkey 2>/dev/null)" \
     == "$(openssl pkey -in "$key" -pubout 2>/dev/null)" ]] \
    || { echo "Error: client cert and key do not match ($cert / $key)" >&2; exit 1; }
}

# An extra --ca-namespace that doesn't exist (e.g. fangorn-mlops when MLOps is
# disabled) is skipped rather than failing the deploy; the primary --namespace
# is never skipped.
skip_absent_extra_ns() {
  local ns="$1"
  [[ "$ns" == "$NAMESPACE" ]] && return 1
  kubectl get namespace "$ns" >/dev/null 2>&1 && return 1
  echo "  (namespace $ns absent — skipping CA replication there)" >&2
  return 0
}

upsert_secret() {
  local ns="$1" name="$2"; shift 2
  local -a pairs=("$@")

  local -a paths=()
  local -a fromfile=()
  local p
  for p in "${pairs[@]}"; do
    paths+=("${p#*=}")
    fromfile+=(--from-file="$p")
  done

  # Hash the key NAMES as well as the file bytes: the secret's keys
  # (certKey/keyKey/ca key) must match what the chart mounts, so a key-name fix
  # in the manifest has to force a recreate — otherwise it is a silent, and
  # (given immutability) unhealable, no-op.
  local hash
  hash="$( { for p in "${pairs[@]}"; do printf '%s\n' "${p%%=*}"; done
            cat "${paths[@]}"; } | sha256sum | cut -d' ' -f1)"

  # Stamp in two steps: the HASH assignment must prefix `yq` (which reads it via
  # strenv), not the `kubectl` upstream of the pipe — a prefix on a pipeline's
  # first command never reaches the second, which would leave the content-hash
  # annotation empty and defeat the idempotence check below.
  local base rendered
  base="$(kubectl create secret generic "$name" -n "$ns" \
      "${fromfile[@]}" --dry-run=client -o yaml)"
  rendered="$(HASH="$hash" yq '.immutable = true
          | .metadata.labels["app.kubernetes.io/managed-by"] = "fangorn"
          | .metadata.annotations["fangorn.io/content-hash"] = strenv(HASH)' <<<"$base")"
  if [[ -z "$rendered" ]]; then
    echo "Error: failed to render secret $name" >&2
    exit 1
  fi

  # --dry-run renders the COMPOSED secret to stdout (no cluster calls), so the
  # exact immutability / label / annotation / data it would apply is inspectable
  # rather than described in prose.
  if [[ "$DRY_RUN" == "true" ]]; then
    echo "  + $name (dry-run, ns=$ns)" >&2
    printf -- '---\n%s\n' "$rendered"
    return
  fi

  local existing
  existing="$(kubectl get secret "$name" -n "$ns" --request-timeout=10s \
    -o "jsonpath={.metadata.annotations.fangorn\.io/content-hash}" 2>/dev/null || true)"
  if [[ "$existing" == "$hash" ]]; then
    echo "  ✓ $name unchanged (content-hash matches, ns=$ns)"
    return
  fi

  if kubectl get secret "$name" -n "$ns" --request-timeout=10s >/dev/null 2>&1; then
    echo "  ↻ $name changed — replacing (ns=$ns)"
  else
    echo "  + $name creating (ns=$ns)"
  fi
  # `replace --force` is client-side delete-then-create (immutable data can't be
  # edited in place): it collapses the old scripted `delete && create` into one
  # invocation, so the window in which the secret is absent is much shorter — but
  # it is NOT atomic. A failed create leg can still leave the secret briefly gone;
  # the next deploy re-materializes it, so the state is self-healing, not durable.
  printf '%s\n' "$rendered" | kubectl replace --force -n "$ns" --request-timeout=10s -f -
}

verify_secret() {
  local ns="$1" name="$2" stamps
  # Assert provenance, not mere existence: a secret this script materialized
  # carries app.kubernetes.io/managed-by=fangorn AND a fangorn.io/content-hash.
  # Verify-only can't compare bytes without the material, but it can refuse a
  # secret that was clobbered out of band (stamps gone) instead of reporting it
  # healthy. Missing object → empty (kubectl errors); present-but-unstamped →
  # "|" with an empty side.
  stamps="$(kubectl get secret "$name" -n "$ns" --request-timeout=10s \
    -o "jsonpath={.metadata.labels.app\.kubernetes\.io/managed-by}|{.metadata.annotations.fangorn\.io/content-hash}" \
    2>/dev/null || true)"
  if [[ -z "$stamps" ]]; then
    echo "Error: secret '$name' not found in namespace $ns, and no cert" >&2
    echo "       material is present to create it (declared in $MANIFEST)." >&2
    echo "       Run without --verify-only on a runner that has the PEM files" >&2
    echo "       under --certs-dir to materialize it first." >&2
    exit 1
  fi
  if [[ "$stamps" != fangorn\|?* ]]; then
    echo "Error: secret '$name' in $ns exists but is not fangorn-managed" >&2
    echo "       (missing app.kubernetes.io/managed-by=fangorn or fangorn.io/content-hash)" >&2
    echo "       — it may have been clobbered out of band. Re-materialize it on a" >&2
    echo "       runner that has the PEM files under --certs-dir." >&2
    exit 1
  fi
  echo "  ✓ $name present + fangorn-managed (verify-only; material not on this runner, ns=$ns)"
}

if [[ "$VERIFY_ONLY" == "true" ]]; then
  echo "── Verifying declared cert secrets exist in $NAMESPACE (from $MANIFEST) ──" >&2
else
  echo "── Materializing cert secrets from $MANIFEST (ns=$NAMESPACE) ──" >&2
fi

if [[ "$(yq 'has("caBundle")' "$MANIFEST")" == "true" ]]; then
  ca_name="$(yq -r '.caBundle.secretName // ""' "$MANIFEST")"
  [[ -n "$ca_name" ]] || { echo "Error: caBundle.secretName missing in $MANIFEST" >&2; exit 1; }
  # A namespace-scoped Secret can't be mounted from another namespace, so the CA
  # bundle is materialized into --namespace AND every --ca-namespace.
  ca_targets=("$NAMESPACE")
  ca_targets+=(${CA_NAMESPACES[@]+"${CA_NAMESPACES[@]}"})
  if [[ "$VERIFY_ONLY" == "true" ]]; then
    for _ns in "${ca_targets[@]}"; do
      skip_absent_extra_ns "$_ns" && continue
      verify_secret "$_ns" "$ca_name"
    done
  else
    ca_file="$(yq -r '.caBundle.file // ""' "$MANIFEST")"
    [[ -n "$ca_file" ]] || { echo "Error: caBundle.file missing in $MANIFEST" >&2; exit 1; }
    ca_key="$(yq -r '.caBundle.key // "ca.pem"' "$MANIFEST")"
    if files_present "$ca_file"; then
      ca_path="$(resolve_file "$ca_file" "CA bundle")"
      validate_ca_pem "$ca_path"
      for _ns in "${ca_targets[@]}"; do
        skip_absent_extra_ns "$_ns" && continue
        upsert_secret "$_ns" "$ca_name" "${ca_key}=${ca_path}"
      done
    else
      echo "  ($ca_file absent under $CERTS_DIR — verifying $ca_name already exists)" >&2
      for _ns in "${ca_targets[@]}"; do
        skip_absent_extra_ns "$_ns" && continue
        verify_secret "$_ns" "$ca_name"
      done
    fi
  fi
fi

n_clients="$(yq -r '.clientCerts | length' "$MANIFEST" 2>/dev/null || echo 0)"
for i in $(seq 0 $((n_clients - 1))); do
  [[ "$n_clients" -gt 0 ]] || break
  cc_name="$(yq -r ".clientCerts[$i].secretName // \"\"" "$MANIFEST")"
  [[ -n "$cc_name" ]] || { echo "Error: clientCerts[$i].secretName missing in $MANIFEST" >&2; exit 1; }
  if [[ "$VERIFY_ONLY" == "true" ]]; then
    verify_secret "$NAMESPACE" "$cc_name"
    continue
  fi
  cc_cert="$(yq -r ".clientCerts[$i].certFile // \"\"" "$MANIFEST")"
  cc_key="$(yq -r ".clientCerts[$i].keyFile // \"\"" "$MANIFEST")"
  [[ -n "$cc_cert" && -n "$cc_key" ]] || { echo "Error: clientCerts[$i].certFile/keyFile missing in $MANIFEST" >&2; exit 1; }
  cc_certkey="$(yq -r ".clientCerts[$i].certKey // \"tls.crt\"" "$MANIFEST")"
  cc_keykey="$(yq -r ".clientCerts[$i].keyKey // \"tls.key\"" "$MANIFEST")"
  if files_present "$cc_cert" "$cc_key"; then
    cert_path="$(resolve_file "$cc_cert" "client certificate")"
    key_path="$(resolve_file "$cc_key" "client key")"
    validate_cert_key_pair "$cert_path" "$key_path"
    upsert_secret "$NAMESPACE" "$cc_name" "${cc_certkey}=${cert_path}" "${cc_keykey}=${key_path}"
  else
    echo "  (material for $cc_name absent under $CERTS_DIR — verifying it already exists)" >&2
    verify_secret "$NAMESPACE" "$cc_name"
  fi
done

echo "── Cert materialization complete ──" >&2
