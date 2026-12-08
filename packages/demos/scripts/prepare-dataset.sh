#!/usr/bin/env bash
# prepare-dataset.sh — Build a scenario's replay data and register it.
#
# One script for every user story. Everything scenario-specific arrives as
# arguments; there is deliberately no story name anywhere in this file. Each
# story's markdown in docs/demos/ lists the exact arguments to pass.
#
# What it does:
#   1. Builds the replay segments (delegates to build_replay.py)
#   2. Uploads the segments marked publish=immediate — the settled history
#   3. Registers the dataset in the target workspace
#
# Segments marked publish=drip are left on disk for publish-feed.sh. They cover a
# period *after* the history, so publishing them appends rather than restates.
#
# Usage:
#   ./prepare-dataset.sh --dataset-file <json> --workspace-id <ws-id> [BUILD ARGS...]
#
# Options:
#   --dataset-file FILE   Registration definition (dataset id, title, pathPrefix)
#   --workspace VALUE     Target workspace, by name or by id. Names are resolved
#                         against every workspace you can see, so a workspace you
#                         created in the UI works by name.
#   --replay-dir DIR      Where to write segments (default: data/replay/<dataset-id>)
#   --skip-upload         Build only — no S3 upload, no registration.
#   --list-workspaces     Print workspace IDs and names, then exit.
#
# Start each demo run in a FRESH workspace. Datasets are workspace-scoped, so a
# workspace that has been explored in already holds derived datasets from earlier
# runs and the agent may answer from one of those instead of querying the source.
# Starting a new chat does not help — chats do not scope datasets.
#
# Every other argument is passed through to build_replay.py unchanged, so
# --input, --identities, --bbox, --source-start, --source-end, --split-at,
# --modify and friends all work here. Run build_replay.py --help for the full set.
#
# Prerequisites: uv, aws CLI, jq, and S3_BUCKET set (from .env or environment).
#
# Environment:
#   FANGORN_GATEWAY_URL  Gateway base URL (default: http://localhost:3000)
#   KEYCLOAK_URL         Keycloak base URL (default: http://localhost:8080)
#   KEYCLOAK_USERNAME / KEYCLOAK_PASSWORD  (default: admin / admin)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
REGISTER_DATASETS="$PROJECT_ROOT/packages/infrastructure/scripts/register-datasets.sh"
GATEWAY_URL="${FANGORN_GATEWAY_URL:-http://localhost:3000}"

DATASET_FILE=""
WORKSPACE=""
REPLAY_DIR=""
SKIP_UPLOAD=false
LIST_WORKSPACES=false
BUILD_ARGS=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --dataset-file) DATASET_FILE="$2"; shift 2 ;;
        --workspace|--workspace-id|--workspace-name) WORKSPACE="$2"; shift 2 ;;
        --replay-dir) REPLAY_DIR="$2"; shift 2 ;;
        --skip-upload) SKIP_UPLOAD=true; shift ;;
        --list-workspaces) LIST_WORKSPACES=true; shift ;;
        *) BUILD_ARGS+=("$1"); shift ;;
    esac
done

# Load .env for S3_BUCKET and AWS credentials.
#
# .env ALWAYS wins over ambient AWS_* vars: the surrounding shell may carry
# credentials for a different identity, which fails with InvalidToken against
# this project's bucket.
if [[ -f "$PROJECT_ROOT/.env" ]]; then
    if [[ -z "${S3_BUCKET:-}" ]]; then
        S3_BUCKET=$(grep '^S3_BUCKET=' "$PROJECT_ROOT/.env" | cut -d= -f2- || true)
        export S3_BUCKET
    fi
    if grep -q '^AWS_ACCESS_KEY_ID=' "$PROJECT_ROOT/.env"; then
        eval "$(grep '^AWS_' "$PROJECT_ROOT/.env" | sed 's/^/export /')"
    fi
fi

keycloak_token() {
    local url="${KEYCLOAK_URL:-http://localhost:8080}"
    curl -sf -X POST "${url}/realms/fangorn/protocol/openid-connect/token" \
        -H "Content-Type: application/x-www-form-urlencoded" \
        -d "grant_type=password&client_id=fangorn-api&client_secret=fangorn-api-secret&username=${KEYCLOAK_USERNAME:-admin}&password=${KEYCLOAK_PASSWORD:-admin}" \
        2>/dev/null | jq -r '.access_token // empty'
}

if [[ "$LIST_WORKSPACES" == "true" ]]; then
    TOKEN=$(keycloak_token)
    if [[ -z "$TOKEN" ]]; then
        echo "Error: could not get a token — is the cluster running?" >&2
        exit 1
    fi
    curl -sf "${GATEWAY_URL}/warden/api/v1/workspaces?limit=100" \
        -H "Authorization: Bearer $TOKEN" \
        | jq -r '.items[] | "\(.id)  \(.name)"'
    exit 0
fi

if [[ -z "$DATASET_FILE" ]]; then
    echo "Error: --dataset-file is required." >&2
    exit 1
fi
if [[ ! -f "$DATASET_FILE" ]]; then
    echo "Error: dataset file not found: $DATASET_FILE" >&2
    exit 1
fi

DATASET_ID=$(jq -r '.[0].datasets[0].dataset_id' "$DATASET_FILE")
PATH_PREFIX=$(jq -r '.[0].datasets[0].pathPrefix' "$DATASET_FILE")
if [[ -z "$DATASET_ID" || "$DATASET_ID" == "null" ]]; then
    echo "Error: $DATASET_FILE has no .[0].datasets[0].dataset_id" >&2
    exit 1
fi
REPLAY_DIR="${REPLAY_DIR:-$PROJECT_ROOT/data/replay/$DATASET_ID}"

echo "=== Preparing '$DATASET_ID' ==="
echo "  Dataset file: $DATASET_FILE"
echo "  Path prefix:  $PATH_PREFIX"
echo "  Replay dir:   $REPLAY_DIR"
echo "  S3 bucket:    ${S3_BUCKET:-<not set>}"
echo

# ─────────────────────────────────────────────────────────────────────────────
# Step 1: Build the segments
# ─────────────────────────────────────────────────────────────────────────────
echo "→ Building replay segments..."
rm -rf "$REPLAY_DIR"
cd "$PROJECT_ROOT"
uv run python3 "$SCRIPT_DIR/build_replay.py" \
    --output "$REPLAY_DIR" "${BUILD_ARGS[@]}"
echo

MANIFEST="$REPLAY_DIR/manifest.json"
if [[ ! -f "$MANIFEST" ]]; then
    # --suggest and --help exit before writing anything; that is not an error.
    echo "No manifest written — nothing to upload."
    exit 0
fi

if [[ "$SKIP_UPLOAD" == "true" ]]; then
    echo "→ Skipping upload and registration (--skip-upload)"
    echo
    echo "=== Done (local only): $REPLAY_DIR ==="
    exit 0
fi

if [[ -z "${S3_BUCKET:-}" ]]; then
    echo "ERROR: S3_BUCKET is not set. Put it in .env or the environment." >&2
    exit 1
fi

# ─────────────────────────────────────────────────────────────────────────────
# Step 2: Resolve the workspace
# ─────────────────────────────────────────────────────────────────────────────
# Xylem rejects a dataset location outside the caller's workspace prefix, so the
# upload path has to carry the workspace id.
if [[ -z "$WORKSPACE" ]]; then
    echo "ERROR: --workspace is required (name or id)." >&2
    echo "  Run with --list-workspaces to see what exists." >&2
    exit 1
fi

if [[ "$WORKSPACE" == ws-* ]]; then
    WS_ID="$WORKSPACE"
    echo "→ Workspace: $WS_ID"
else
    # Resolve by name across the workspaces the caller is a member of — the only
    # ones it can register into or read from.
    echo "→ Resolving workspace '$WORKSPACE'..."
    TOKEN=$(keycloak_token)
    if [[ -z "$TOKEN" ]]; then
        echo "  ERROR: could not get a token — is the cluster running?" >&2
        exit 1
    fi
    MATCHES=$(curl -sf "${GATEWAY_URL}/warden/api/v1/workspaces?limit=100" \
        -H "Authorization: Bearer $TOKEN" 2>/dev/null \
        | jq -r --arg n "$WORKSPACE" '.items[]? | select(.name == $n) | .id') || true
    COUNT=$(printf '%s' "$MATCHES" | grep -c . || true)
    if [[ "$COUNT" -eq 0 ]]; then
        echo "  ERROR: no workspace named '$WORKSPACE'." >&2
        echo "  Create it in the UI first, then re-run. --list-workspaces shows" >&2
        echo "  what exists." >&2
        exit 1
    fi
    if [[ "$COUNT" -gt 1 ]]; then
        echo "  ERROR: $COUNT workspaces are named '$WORKSPACE':" >&2
        printf '    %s\n' $MATCHES >&2
        echo "  Pass the id you want instead of the name." >&2
        exit 1
    fi
    WS_ID="$MATCHES"
    echo "  Resolved to: $WS_ID"
fi

S3_PREFIX="s3://$S3_BUCKET/$WS_ID/$PATH_PREFIX"

# ─────────────────────────────────────────────────────────────────────────────
# Step 3: Upload the immediate segments
# ─────────────────────────────────────────────────────────────────────────────
# Clear the prefix first: segments left from an earlier rehearsal would make the
# history look like it already contains what the feed is about to deliver.
echo "→ Clearing $S3_PREFIX/ ..."
aws s3 rm "$S3_PREFIX/" --recursive --only-show-errors 2>/dev/null || true

while IFS=$'\t' read -r seg_name seg_file seg_key seg_rows; do
    echo "→ Uploading '$seg_name' ($seg_rows rows) -> $seg_key"
    if ! aws s3 cp "$REPLAY_DIR/$seg_file" "$S3_PREFIX/$seg_key" \
            --only-show-errors; then
        echo "  ERROR: upload failed." >&2
        echo "  Most likely expired AWS credentials — run 'make refresh-creds'." >&2
        exit 1
    fi
done < <(jq -r '.segments[] | select(.publish=="immediate")
    | [.name, .file, .key, (.rows|tostring)] | @tsv' "$MANIFEST")

# Record where the feed should publish to.
jq --arg p "$S3_PREFIX" --arg w "$WS_ID" \
    '. + {s3_prefix: $p, workspace_id: $w}' "$MANIFEST" > "$MANIFEST.tmp" \
    && mv "$MANIFEST.tmp" "$MANIFEST"

# ─────────────────────────────────────────────────────────────────────────────
# Step 4: Register the dataset
# ─────────────────────────────────────────────────────────────────────────────
echo "→ Registering '$DATASET_ID' in xylem..."
WORKSPACE_ID="$WS_ID" DATASETS_FILE="$DATASET_FILE" "$REGISTER_DATASETS" || {
    echo "  Warning: registration failed. Re-run once the cluster is up." >&2
}
echo

echo "=== Prepared ==="
echo "  workspace:    $WS_ID"
jq -r '"  demo start:   \(.demo_start)",
       "  history:      \(.segments[0].wall_start) .. \(.segments[0].wall_end)",
       (.metrics // empty | "  alert metric: \(.metric_label)"),
       (.metrics // empty | "  natural drift \(.natural_drift)  induced \(.induced_change)"),
       (.gap_report // empty | "  first gap crosses \(.threshold_hours)h at \(.threshold_crossed_wall)")' \
    "$MANIFEST"
echo
PENDING=$(jq -r '[.segments[] | select(.publish=="drip")] | length' "$MANIFEST")
if [[ "$PENDING" -gt 0 ]]; then
    echo "Next: start the feed when you are ready for new data to arrive —"
    echo "  ./packages/demos/scripts/publish-feed.sh --replay-dir $REPLAY_DIR"
fi
