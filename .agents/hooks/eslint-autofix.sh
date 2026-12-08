#!/usr/bin/env bash
# PostToolUse hook: auto-fix ESLint on edited TS/JS files
set -euo pipefail
FILE="${1:-}"
[ -z "$FILE" ] && exit 0
echo "$FILE" | grep -qE '\.(ts|tsx|js|jsx)$' || exit 0
DIR=""
if echo "$FILE" | grep -q 'packages/ui/app'; then
  DIR="packages/ui/app"
elif echo "$FILE" | grep -q 'packages/infrastructure/aws'; then
  DIR="packages/infrastructure/aws"
fi
[ -n "$DIR" ] && (cd "$DIR" && npx eslint --fix "${FILE#$DIR/}" 2>/dev/null) || true
exit 0
