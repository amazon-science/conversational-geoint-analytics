#!/usr/bin/env bash
# Watch UI and backend source dirs for file changes and restart the relevant pod.
# Turbopack / uvicorn recompiles quickly so this gives near-instant hot reload.
#
# Usage: ./scripts/ui-watch.sh
# Stop:  Ctrl+C

set -euo pipefail

NAMESPACE="fangorn-platform"
DEBOUNCE=2

# Map: watch_dir -> deployment name
declare -A WATCH_TARGETS=(
  ["packages/ui/app"]="fangorn-ui"
  ["packages/ui/server"]="fangorn-fangorn-api"
)

echo "Watching for changes (${DEBOUNCE}s debounce):"
for dir in "${!WATCH_TARGETS[@]}"; do
  echo "  $dir -> ${WATCH_TARGETS[$dir]}"
done
echo "Press Ctrl+C to stop"
echo ""

if ! command -v fswatch &>/dev/null; then
  echo "Error: fswatch not found. Install with: brew install fswatch"
  exit 1
fi

# Build the list of dirs to watch
WATCH_DIRS=("${!WATCH_TARGETS[@]}")

fswatch -r -l "$DEBOUNCE" \
  --exclude '\.next' \
  --exclude 'node_modules' \
  --exclude '__pycache__' \
  --exclude '\.pyc' \
  --exclude '\.git' \
  "${WATCH_DIRS[@]}" | while read -r file; do
    # Skip non-source files
    case "$file" in
      *.tsx|*.ts|*.css|*.js|*.jsx|*.json|*.py|*.md) ;;
      *) continue ;;
    esac

    # Determine which deployment to restart based on path
    deployment=""
    for dir in "${!WATCH_TARGETS[@]}"; do
      if [[ "$file" == *"$dir"* ]]; then
        deployment="${WATCH_TARGETS[$dir]}"
        break
      fi
    done

    if [[ -z "$deployment" ]]; then
      continue
    fi

    echo "[$(date +%H:%M:%S)] $(basename "$file") changed -> restarting $deployment"
    kubectl rollout restart deployment "$deployment" -n "$NAMESPACE" 2>/dev/null
done
