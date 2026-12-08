#!/usr/bin/env bash
# Write the resolved AWS credentials into the local `aws-credentials` Secret
# and KServe's storage-initializer (the ClusterStorageContainer): keys and
# region for a static source, the region only for imds once a probe pod shows
# pods reach IMDS. See
# docs/deployment/local-development.md#aws-credentials-on-an-ec2-host.
#
# The keys reach kubectl through files only this user can read, never on a
# command line. `.env` changes only after everything else has succeeded.
#
# Options (every other argument goes to resolve-aws-creds.sh):
#   --write-env   save a static source's keys to .env (clear them for imds)
#
# Environment (the Makefile passes both):
#   AWS_CREDENTIALS_NAMESPACES   space-separated namespaces to write the Secret in
#   IMDS_PROBE_IMAGE             an image the cluster already has, with Python,
#                                for the probe pod (imds only)
#
# Usage:
#   push-aws-credentials.sh --reuse                                # make aws-secret
#   push-aws-credentials.sh --source imds --write-env --validate   # make refresh-creds

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="$(cd "$SCRIPT_DIR/../../.." && pwd)/.env"
SECRET=aws-credentials
HOP_LIMIT_DOC=docs/deployment/local-development.md#aws-credentials-on-an-ec2-host
read -r -a NAMESPACES <<< "${AWS_CREDENTIALS_NAMESPACES:?set AWS_CREDENTIALS_NAMESPACES (make aws-secret and make refresh-creds pass it)}"

IMDS_PROBE='
import urllib.request

token = urllib.request.Request(
    "http://169.254.169.254/latest/api/token",
    method="PUT",
    headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"},
)
try:
    urllib.request.urlopen(token, timeout=2)
    print("IMDS-PROBE: reachable")
except OSError:
    print("IMDS-PROBE: unreachable")
'

die() {
    echo "✗ $*" >&2
    exit 1
}

PROBE_POD=""
cleanup() {
    rm -rf "$WORK"
    if [[ -n "$PROBE_POD" ]]; then
        kubectl delete pod "$PROBE_POD" -n "${NAMESPACES[0]}" --ignore-not-found \
            --wait=false >/dev/null 2>&1 || true
    fi
}

# Runs IMDS_PROBE in a pod: the IMDSv2 token request answers a pod only when
# the instance's metadata hop limit is 2 or more. The pod runs detached and
# its verdict is read from its log, because an attached `kubectl run -i` that
# starts after a fast container exits reads nothing.
check_pods_reach_imds() {
    local ns="${NAMESPACES[0]}" phase verdict=""
    PROBE_POD="imds-probe-$$"
    if kubectl run "$PROBE_POD" -n "$ns" --restart=Never \
            --image="${IMDS_PROBE_IMAGE:?set IMDS_PROBE_IMAGE (the Makefile passes it)}" \
            --image-pull-policy=Never --command -- python -c "$IMDS_PROBE" >/dev/null 2>&1 \
        && kubectl wait "pod/$PROBE_POD" -n "$ns" --timeout=60s \
            --for=jsonpath='{.status.phase}'=Succeeded >/dev/null 2>&1; then
        verdict="$(kubectl logs "$PROBE_POD" -n "$ns" 2>/dev/null || true)"
    fi
    if grep -q '^IMDS-PROBE: reachable$' <<< "$verdict"; then
        return 0
    elif grep -q '^IMDS-PROBE: unreachable$' <<< "$verdict"; then
        die "pods cannot reach the EC2 instance metadata service, so on the instance role they would get no AWS credentials. Raise the instance's metadata hop limit to 2 ('aws ec2 modify-instance-metadata-options --instance-id <id> --http-put-response-hop-limit 2', see $HOP_LIMIT_DOC) and rerun. The $SECRET Secret is unchanged."
    fi
    phase="$(kubectl get pod "$PROBE_POD" -n "$ns" -o jsonpath='{.status.phase}' 2>/dev/null || true)"
    echo "  ⚠ the probe pod ($IMDS_PROBE_IMAGE) did not run (phase: ${phase:-none}), so whether pods reach the instance metadata service is unchecked. If they report NoCredentialsError, raise the instance's metadata hop limit to 2 (see $HOP_LIMIT_DOC)." >&2
}

# Saves a static source's keys to .env in place of any there, or clears them
# for the instance role. AWS_DEFAULT_REGION and S3_REGION stay as they are.
save_env_file() {
    sed -i.bak '/^AWS_ACCESS_KEY_ID=/d;/^AWS_SECRET_ACCESS_KEY=/d;/^AWS_SESSION_TOKEN=/d' "$ENV_FILE"
    rm -f "$ENV_FILE.bak"
    if [[ "$AWS_CREDENTIAL_SOURCE" == imds ]]; then
        echo "  ✓ cleared static credentials from .env (the instance role is fetched live)"
        return
    fi
    {
        echo "AWS_ACCESS_KEY_ID=$AWS_ACCESS_KEY_ID"
        echo "AWS_SECRET_ACCESS_KEY=$AWS_SECRET_ACCESS_KEY"
        if [[ -n "$AWS_SESSION_TOKEN" ]]; then
            echo "AWS_SESSION_TOKEN=$AWS_SESSION_TOKEN"
        fi
    } >> "$ENV_FILE"
    echo "  ✓ wrote credentials to .env"
}

WRITE_ENV=false
RESOLVER_ARGS=()
for arg in "$@"; do
    if [[ "$arg" == "--write-env" ]]; then
        WRITE_ENV=true
    else
        RESOLVER_ARGS+=("$arg")
    fi
done
if [[ "$WRITE_ENV" == true && ! -f "$ENV_FILE" ]]; then
    die ".env not found at $ENV_FILE (run 'make setup-env' first)"
fi

CREDS="$("$SCRIPT_DIR/resolve-aws-creds.sh" ${RESOLVER_ARGS[@]+"${RESOLVER_ARGS[@]}"})"
eval "$CREDS"

umask 077
WORK="$(mktemp -d)"
trap cleanup EXIT
{
    printf 'AWS_DEFAULT_REGION=%s\n' "$AWS_DEFAULT_REGION"
    if [[ "$AWS_CREDENTIAL_SOURCE" != imds ]]; then
        printf 'AWS_ACCESS_KEY_ID=%s\n' "$AWS_ACCESS_KEY_ID"
        printf 'AWS_SECRET_ACCESS_KEY=%s\n' "$AWS_SECRET_ACCESS_KEY"
        printf 'AWS_SESSION_TOKEN=%s\n' "$AWS_SESSION_TOKEN"
    fi
} > "$WORK/credentials.env"

for NS in "${NAMESPACES[@]}"; do
    kubectl create namespace "$NS" 2>/dev/null || true
done

if [[ "$AWS_CREDENTIAL_SOURCE" == imds ]]; then
    check_pods_reach_imds
fi

for NS in "${NAMESPACES[@]}"; do
    kubectl create secret generic "$SECRET" -n "$NS" \
        --from-env-file="$WORK/credentials.env" \
        --dry-run=client -o yaml > "$WORK/secret.yaml"
    if kubectl get secret "$SECRET" -n "$NS" >/dev/null 2>&1; then
        kubectl replace -f "$WORK/secret.yaml" >/dev/null
    else
        kubectl create -f "$WORK/secret.yaml" >/dev/null
    fi
done

if kubectl get ClusterStorageContainer default >/dev/null 2>&1; then
    jq -cRn '[inputs | capture("^(?<name>[^=]+)=(?<value>.*)$")]
            | [{op: "add", path: "/spec/container/env", value: .}]' \
        < "$WORK/credentials.env" > "$WORK/storage-initializer-patch.json"
    kubectl patch ClusterStorageContainer default --type=json \
        --patch-file="$WORK/storage-initializer-patch.json" >/dev/null \
        || die "could not patch the ClusterStorageContainer, so KServe's storage-initializer keeps its old credentials"
    echo "  ✓ ClusterStorageContainer patched with AWS credentials"
else
    echo "  ⚠ no ClusterStorageContainer yet (KServe is not installed), so the storage-initializer was not patched" >&2
fi

if [[ "$WRITE_ENV" == true || "$AWS_ENV_KEYS_STALE" == true ]]; then
    save_env_file
fi

if [[ "$AWS_CREDENTIAL_SOURCE" == imds ]]; then
    echo "✓ AWS credentials: the EC2 instance role, fetched by each pod (no static keys)"
else
    echo "✓ AWS credentials: static keys in the $SECRET Secret (they expire with their session)"
fi
