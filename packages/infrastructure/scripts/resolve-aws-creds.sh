#!/usr/bin/env bash
# Resolve AWS credentials for the local `aws-credentials` k8s secret. It only
# reads: push-aws-credentials.sh writes the Secret and `.env`.
#
# THE single source of truth for credential resolution. There is deliberately
# ONE resolver and ONE way to pick a source, so `.env` can never silently
# masquerade as a fresh credential (the failure mode that motivated this).
#
# Source selection (never guesses a "default" profile):
#   --source env             static creds already in .env
#   --source imds            EC2 instance role via IMDSv2
#   --source <profile-name>  an AWS CLI profile (static / SSO / credential_process)
#
# If --source is omitted:
#   --reuse         non-interactive: the keys in .env unless STS rejects them
#                   or they are a copy of this instance's role, then IMDS,
#                   else fail loudly. Keys STS cannot check are used with a
#                   warning. (Used by `make aws-secret` / `make dev` — never
#                   prompts.)
#   otherwise       interactive: prompt to choose .env / IMDS / a profile from
#                   `aws configure list-profiles`. Fails if no TTY is available.
#
# The Makefile does NOT inject a source — the human (or a runtime `SOURCE=...`)
# chooses. That is the whole point: rotation forces a live choice.
#
# Options:
#   -s, --source <env|imds|profile>   explicit source (skips the prompt)
#       --reuse                       non-interactive .env -> IMDS -> fail
#       --validate                    fail if the resolved creds are expired
#                                     (sts get-caller-identity)
#   -h, --help                        show this help
#
# Region (no default): .env and IMDS use their own; a profile source takes the
# shell (AWS_REGION / AWS_DEFAULT_REGION), then .env, then the profile's region.
#
# Output: eval-able `export …` lines on stdout; all human output on stderr.
# AWS_CREDENTIAL_SOURCE is `imds` for the EC2 instance role and `static` for
# keys. AWS_ENV_KEYS_STALE is `true` when --reuse passed over keys in .env that
# a successful push should clear (see push-aws-credentials.sh).
#
# Usage:
#   eval "$(./resolve-aws-creds.sh --reuse)"                 # make dev path
#   eval "$(./resolve-aws-creds.sh --source my-profile --validate)"
#   eval "$(./resolve-aws-creds.sh --validate)"              # interactive prompt

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
ENV_FILE="$REPO_ROOT/.env"

SOURCE=""
REUSE=false
VALIDATE=false
STALE_ENV_KEYS=false

log() { echo "$@" >&2; }

die() {
    log "ERROR: $*"
    exit 1
}

usage() {
    sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//; /^set -euo/d' >&2
    exit "${1:-0}"
}

# The ARN STS gives the keys; fails when STS rejects them or cannot answer
# within the timeouts, so an unreachable STS cannot stall `make dev`.
caller_arn() {
    AWS_ACCESS_KEY_ID="$1" AWS_SECRET_ACCESS_KEY="$2" AWS_SESSION_TOKEN="$3" \
        AWS_DEFAULT_REGION="$4" AWS_MAX_ATTEMPTS=1 \
        aws sts get-caller-identity --query Arn --output text \
        --cli-connect-timeout 5 --cli-read-timeout 10
}

is_live() {
    caller_arn "$@" >/dev/null 2>&1
}

# The value at an IMDSv2 meta-data path; empty off EC2.
imds_get() {
    local token
    token="$(curl -s --connect-timeout 1 -X PUT \
        "http://169.254.169.254/latest/api/token" \
        -H "X-aws-ec2-metadata-token-ttl-seconds: 60" 2>/dev/null || true)"
    [[ -n "$token" ]] || return 0
    curl -s --connect-timeout 1 -H "X-aws-ec2-metadata-token: $token" \
        "http://169.254.169.254/latest/meta-data/$1" 2>/dev/null || true
}

# AWS_DEFAULT_REGION as .env sets it; empty when it does not.
env_file_region() {
    [[ -f "$ENV_FILE" ]] || return 0
    # shellcheck disable=SC1090
    (unset AWS_DEFAULT_REGION; set -a; source "$ENV_FILE"; echo "${AWS_DEFAULT_REGION:-}")
}

# Emit resolved credentials as eval-able exports (stdout).
emit() {
    local ak="$1" sk="$2" tk="$3" region="$4" src="$5" kind="${6:-static}"
    [[ -z "$ak" || -z "$sk" ]] && die "resolved empty credentials from $src"
    [[ -z "$region" ]] && die "no AWS region resolved from $src — set AWS_DEFAULT_REGION in .env, or configure 'region' on the profile (no default region)"

    if [[ "$VALIDATE" == true ]]; then
        log "Validating credentials from $src …"
        if ! is_live "$ak" "$sk" "$tk" "$region"; then
            die "credentials from $src are invalid or EXPIRED. Refresh the source (e.g. 'aws sso login' / 'aws sso login') and retry."
        fi
        log "  ✓ credentials are live"
    fi

    echo "export AWS_ACCESS_KEY_ID='${ak}'"
    echo "export AWS_SECRET_ACCESS_KEY='${sk}'"
    echo "export AWS_SESSION_TOKEN='${tk:-}'"
    echo "export AWS_DEFAULT_REGION='${region}'"
    echo "export AWS_CREDENTIAL_SOURCE='${kind}'"
    echo "export AWS_ENV_KEYS_STALE='${STALE_ENV_KEYS}'"
    log "# source: $src"
}

# Whether --reuse may use these keys: `dead` when STS proves them expired or
# invalid, `role-copy` for a session of this instance's own role, else
# `usable`, including when STS could not answer (unreachable, throttled, a
# clock skew), since only proof that they are dead may set them aside. Warns
# on stderr for all but a clean `usable`.
env_keys_verdict() {
    local arn error error_file instance_id
    error_file="$(mktemp)"
    if arn="$(caller_arn "$@" 2>"$error_file")"; then
        rm -f "$error_file"
        if [[ "$arn" == *":assumed-role/"* ]]; then
            instance_id="$(imds_get instance-id)"
            if [[ -n "$instance_id" && "$arn" == *"/$instance_id" ]]; then
                log "  ⚠ .env holds a copy of this instance's role ($arn); using the role itself"
                echo role-copy
                return
            fi
        fi
        echo usable
        return
    fi
    error="$(cat "$error_file")"
    rm -f "$error_file"
    if ! grep -q 'Signature expired' <<< "$error" \
        && grep -Eq '\((ExpiredToken|InvalidClientTokenId|SignatureDoesNotMatch)\)' <<< "$error"; then
        log "  ⚠ STS rejects the keys in .env as expired or invalid; trying the EC2 instance role"
        echo dead
    else
        log "  ⚠ the keys in .env could not be checked (STS: ${error:-no answer}); pushing them as they are"
        echo usable
    fi
}

# With `live`, keys --reuse must pass over are skipped and marked stale, so a
# successful push clears them from .env.
resolve_env() {
    local need="${1:-}"
    [[ -f "$ENV_FILE" ]] || return 1
    local AK SK TK REGION
    set -a
    # shellcheck disable=SC1090
    source "$ENV_FILE"
    set +a
    AK="${AWS_ACCESS_KEY_ID:-}"; SK="${AWS_SECRET_ACCESS_KEY:-}"
    TK="${AWS_SESSION_TOKEN:-}"; REGION="${AWS_DEFAULT_REGION:-}"
    [[ -z "$AK" || -z "$SK" ]] && return 1
    if [[ "$need" == live && "$(env_keys_verdict "$AK" "$SK" "$TK" "$REGION")" != usable ]]; then
        STALE_ENV_KEYS=true
        return 1
    fi
    emit "$AK" "$SK" "$TK" "$REGION" ".env"
}

resolve_imds() {
    local ROLE CREDS_JSON AK SK TK REGION
    ROLE="$(imds_get iam/security-credentials/)"
    [[ -z "$ROLE" ]] && return 1

    CREDS_JSON="$(imds_get "iam/security-credentials/$ROLE")"

    AK="$(echo "$CREDS_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin)['AccessKeyId'])" 2>/dev/null || true)"
    SK="$(echo "$CREDS_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin)['SecretAccessKey'])" 2>/dev/null || true)"
    TK="$(echo "$CREDS_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin)['Token'])" 2>/dev/null || true)"
    [[ -z "$AK" || -z "$SK" ]] && return 1

    REGION="$(env_file_region)"
    [[ -n "$REGION" ]] || REGION="$(imds_get placement/region)"

    emit "$AK" "$SK" "$TK" "$REGION" "EC2 instance role ($ROLE)" imds
}

# Region for a profile source, first match wins: the shell (AWS_REGION, then
# AWS_DEFAULT_REGION, the AWS CLI's own precedence), then .env (same two keys),
# then the profile's `region`. Prints nothing when none is set — no default.
# .env is sourced in a subshell so its credential lines never leak into the
# profile's credentials.
profile_region() {
    local profile="$1" region
    region="${AWS_REGION:-${AWS_DEFAULT_REGION:-}}"
    if [[ -z "$region" && -f "$ENV_FILE" ]]; then
        region="$(
            unset AWS_REGION AWS_DEFAULT_REGION
            set -a
            # shellcheck disable=SC1090
            source "$ENV_FILE"
            set +a
            printf '%s' "${AWS_REGION:-${AWS_DEFAULT_REGION:-}}"
        )"
    fi
    if [[ -z "$region" ]]; then
        region="$(aws configure get region --profile "$profile" 2>/dev/null || true)"
    fi
    printf '%s' "$region"
}

# Resolve a named CLI profile via `aws configure export-credentials`, which
# fully resolves ANY profile type — static keys, SSO, credential_process
# (credential_process helpers). Falls back to `aws configure get` on older CLIs.
resolve_profile() {
    local profile="$1" CREDS_JSON AK SK TK REGION
    [[ -n "$profile" ]] || return 1

    CREDS_JSON="$(aws configure export-credentials --profile "$profile" --format process 2>/dev/null || true)"
    if [[ -n "$CREDS_JSON" ]]; then
        AK="$(echo "$CREDS_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin).get('AccessKeyId',''))" 2>/dev/null || true)"
        SK="$(echo "$CREDS_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin).get('SecretAccessKey',''))" 2>/dev/null || true)"
        TK="$(echo "$CREDS_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin).get('SessionToken',''))" 2>/dev/null || true)"
    else
        AK="$(aws configure get aws_access_key_id --profile "$profile" 2>/dev/null || true)"
        SK="$(aws configure get aws_secret_access_key --profile "$profile" 2>/dev/null || true)"
        TK="$(aws configure get aws_session_token --profile "$profile" 2>/dev/null || true)"
    fi
    if [[ -z "$AK" || -z "$SK" ]]; then
        log "Could not export credentials for profile '$profile'."
        log "  If it's an SSO profile, log in first (e.g. 'aws sso login --profile $profile')."
        return 1
    fi

    REGION="$(profile_region "$profile")"
    [[ -n "$REGION" ]] || die "no AWS region resolved for AWS CLI profile '$profile' — looked in the shell (AWS_REGION / AWS_DEFAULT_REGION), .env (AWS_REGION / AWS_DEFAULT_REGION) and 'region' on profile '$profile'. Set one of them (no default region)"
    emit "$AK" "$SK" "$TK" "$REGION" "AWS CLI profile '$profile'"
}

# Dispatch an explicit source name (env | imds | <profile>).
resolve_named() {
    case "$1" in
        env)  resolve_env  || die "no static credentials found in .env" ;;
        imds) resolve_imds || die "EC2 instance metadata (IMDS) not reachable" ;;
        *)    resolve_profile "$1" || die "could not resolve AWS profile '$1'" ;;
    esac
}

# Interactive picker: .env / IMDS / each configured profile. Reads from the
# terminal (/dev/tty) so it works even when stdout is captured by `eval $(…)`.
prompt_for_source() {
    # -r checks mode bits only; actually try to open the controlling terminal.
    if ! { : < /dev/tty; } 2>/dev/null; then
        die "no source given and no terminal to prompt on. Pass --source <env|imds|profile> or --reuse."
    fi

    local -a menu=("env" "imds")
    local -a profiles=()
    local p
    while IFS= read -r p; do
        [[ -n "$p" ]] && profiles+=("$p")
    done < <(aws configure list-profiles 2>/dev/null || true)
    menu+=(${profiles[@]+"${profiles[@]}"})

    {
        echo ""
        echo "Select AWS credential source:"
        echo "  1) env    — static credentials already in .env"
        echo "  2) imds   — EC2 instance role"
        local i=3
        for p in ${profiles[@]+"${profiles[@]}"}; do
            echo "  $i) $p"
            i=$((i + 1))
        done
        echo ""
    } >&2

    local choice
    printf "  Choice [1-%d]: " "${#menu[@]}" >&2
    read -r choice < /dev/tty
    [[ "$choice" =~ ^[0-9]+$ ]] || die "invalid choice '$choice'"
    (( choice >= 1 && choice <= ${#menu[@]} )) || die "choice out of range"
    SOURCE="${menu[$((choice - 1))]}"
    log "  → selected: $SOURCE"
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        -s|--source) SOURCE="${2:-}"; shift 2 ;;
        --source=*)  SOURCE="${1#*=}"; shift ;;
        --reuse)     REUSE=true; shift ;;
        --validate)  VALIDATE=true; shift ;;
        -h|--help)   usage 0 ;;
        *)           die "unknown argument: $1 (see --help)" ;;
    esac
done

if [[ -n "$SOURCE" ]]; then
    resolve_named "$SOURCE"
elif [[ "$REUSE" == true ]]; then
    if resolve_env live; then :; elif resolve_imds; then :; else
        die "no usable credentials in .env and no EC2 instance role. Run 'make refresh-creds' to pick a source (a profile / .env / IMDS)."
    fi
else
    prompt_for_source
    resolve_named "$SOURCE"
fi
