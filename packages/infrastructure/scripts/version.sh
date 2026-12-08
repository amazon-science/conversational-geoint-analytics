#!/usr/bin/env bash
# Compute the current version from git state.
#
# Version derivation:
#   - At a tag v0.2.0         → 0.2.0
#   - 5 commits after v0.2.0  → 0.2.5
#   - No tags exist           → 0.0.0-g{sha} (pre-release)
#
# Major/minor bumps: create a git tag (e.g., v0.3.0, v1.0.0).
# Patch versions auto-increment from the commit count since the last tag.
#
# Usage:
#   ./version.sh              # prints version to stdout
#   ./version.sh --helm       # prints Helm-compatible version
#   ./version.sh --sha        # prints short commit SHA only
#   ./version.sh --full       # prints version+sha (e.g., 0.2.5+a1b2c3d)
#
# Environment variables:
#   VERSION_OVERRIDE  - Skip derivation and use this value directly

set -euo pipefail

if [[ -n "${VERSION_OVERRIDE:-}" ]]; then
  echo "$VERSION_OVERRIDE"
  exit 0
fi

MODE="${1:-}"

if git_describe=$(git describe --tags --match 'v[0-9]*' 2>/dev/null); then
  # Parse: v0.2.0 or v0.2.0-15-ga1b2c3d
  tag_version="${git_describe%%-*}"         # v0.2.0
  tag_version="${tag_version#v}"            # 0.2.0

  if [[ "$git_describe" == *-*-* ]]; then
    # N commits after tag: v0.2.0-15-ga1b2c3d
    commits_since=$(echo "$git_describe" | sed 's/.*-\([0-9]*\)-g.*/\1/')
    sha=$(echo "$git_describe" | sed 's/.*-g//')

    # Add commit count to tag patch: v0.2.3 + 5 commits → 0.2.8
    major=$(echo "$tag_version" | cut -d. -f1)
    minor=$(echo "$tag_version" | cut -d. -f2)
    tag_patch=$(echo "$tag_version" | cut -d. -f3)
    patch=$((tag_patch + commits_since))
    version="${major}.${minor}.${patch}"
  else
    # Exactly at the tag: v0.2.0
    version="$tag_version"
    sha=$(git rev-parse --short HEAD 2>/dev/null || echo "unknown")
  fi
else
  # No version tags exist — use pre-release format. The sha is prefixed with
  # `g` (git-describe's convention) because SemVer forbids a leading zero in an
  # all-digit pre-release identifier, and a short sha such as 0860788 is exactly
  # that: `helm package` rejected `0.0.0-0860788` with "version segment starts
  # with 0". The prefix keeps the identifier alphanumeric for every sha.
  if sha=$(git rev-parse --short HEAD 2>/dev/null); then
    version="0.0.0-g${sha}"
  else
    sha="unknown"
    version="0.0.0-unknown"
  fi
fi

case "$MODE" in
  --full)
    echo "${version}+${sha}"
    ;;
  --helm)
    echo "$version"
    ;;
  --sha)
    echo "$sha"
    ;;
  *)
    echo "$version"
    ;;
esac
