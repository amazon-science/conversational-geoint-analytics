# =============================================================================
# Fangorn Dev Image — Self-Configuring Init Script
#
# Solves: the image serves two consumers with opposite working-directory layouts:
#   1. CI jobs   — repo at $CI_PROJECT_DIR (/builds/…), deps baked at /app
#   2. Airgapped — /app IS the workspace (no separate checkout)
#
# Wiring (covers every shell type):
#   ENV BASH_ENV=/etc/fangorn-init.sh   → non-interactive shells (GitLab script:)
#   /etc/profile.d/fangorn-init.sh      → login shells (kiro-cli, bash -l)
#   ENV PATH/NODE_PATH/UV_PROJECT_ENV   → non-bash entrypoints
#
# Safety constraints (BASH_ENV is sourced into EVERY bash in this image):
#   - Must tolerate `set -euo pipefail` (all infrastructure scripts use it)
#   - Every variable access uses ${VAR:-} (set -u safe)
#   - Never exits / returns non-zero (|| true on risky ops)
#   - Silent on stdout — all diagnostics to stderr
#   - Never sets PYTHONPATH (namespace-package shadow bug; see Dockerfile comment)
#   - Idempotent — re-entry guard via exported FANGORN_INIT_DONE
# =============================================================================

# --- Re-entry guard (subshells inherit the export and skip) ---
[[ -n "${FANGORN_INIT_DONE:-}" ]] && return 0 2>/dev/null || true
export FANGORN_INIT_DONE=1

# App root (overridable for testing — always /app in the real image)
_app="${FANGORN_APP_ROOT:-/app}"
# Sync sentinel (overridable for testing — isolates parallel test runs; always
# /tmp/.fangorn-python-synced in the real image, one per container)
_sync_sentinel="${FANGORN_SYNC_SENTINEL:-/tmp/.fangorn-python-synced}"

# =============================================================================
# 1. Toolchain resolution (always — CI + airgapped)
# =============================================================================
# Prepend the project venv so python/ruff/pytest/uv-installed entry points
# resolve in every shell flavor. Login shells need this because /etc/profile
# unconditionally resets PATH to the system default before sourcing profile.d.
export PATH="${_app}/.venv/bin:${PATH:-}"
export NODE_PATH="${_app}/node_modules"

# =============================================================================
# 2. CI checkout bridging (only when a GitLab checkout exists elsewhere)
# =============================================================================
# Detection: CI_PROJECT_DIR is set by GitLab Runner, points at the checked-out
# repo (/builds/<group>/<project>), and differs from /app. When unset (airgapped
# setup.sh, plain docker run), this entire block is a no-op.

_ci_dir="${CI_PROJECT_DIR:-}"

if [[ -n "$_ci_dir" && -d "$_ci_dir" && "$_ci_dir" != "$_app" ]]; then

  # --- 2a. Symlink baked node_modules into the checkout root ---
  # npm-workspace .bin resolution (jest, eslint, tsc) requires node_modules
  # physically present relative to the project root. NODE_PATH only covers
  # runtime require(), not .bin lookup — proven: jest fails code 127 without this.
  ln -sfn "${_app}/node_modules" "${_ci_dir}/node_modules" 2>/dev/null || true

  # --- 2b. Re-point @fangorn/* SDK symlinks at the checked-out source ---
  # The baked node_modules has @fangorn/* symlinks pointing at $_app/packages/…
  # (stale vs the commit under test). Re-aim them at the checkout so first-party
  # TS code resolves the version being tested, not the baked snapshot.
  for _link in "${_app}"/node_modules/@fangorn/*; do
    [[ -L "$_link" ]] || continue
    _target="$(readlink "$_link" 2>/dev/null)" || continue
    # Targets are relative like ../../packages/ui/core — strip the ../../ prefix
    _base="${_target#../../}"
    if [[ -d "${_ci_dir}/${_base}" ]]; then
      ln -sfn "${_ci_dir}/${_base}" "$_link" 2>/dev/null || true
    fi
  done

  # --- 2c. Opt-in Python sync (FANGORN_PYTHON_SYNC=1) ---
  # Re-syncs the baked venv against the checked-out source so first-party
  # packages resolve the commit under test, not the baked snapshot. Gated by
  # explicit opt-in because it costs 5-15s and most jobs (node-only, helm,
  # kubectl) don't need it. Sentinel file prevents re-running in nested shells.
  #
  # ``--project "$_ci_dir"`` anchors uv at the CHECKOUT, not the image's
  # ``WORKDIR /app`` (the baked source). Without it, ``uv sync`` — run from
  # /app — rebuilds the workspace packages from ``/app/src`` (the baked, often
  # stale snapshot), so anything that imports a first-party package from the
  # *venv* (e.g. ``scripts/generate-*-openapi-schema.py`` in lint:api-contracts)
  # sees the OLD code even though the checkout is correct. pytest masked this by
  # putting the checkout's ``src/`` on sys.path directly; the OpenAPI generators
  # import from the installed package, so they regressed to the baked source and
  # the codegen drift-check failed on a clean branch.
  #
  # Failure handling: BASH_ENV forbids a non-zero return, so a failed sync must
  # not kill the shell — but it MUST stay diagnosable. uv writes its output to
  # stderr, which we deliberately leave attached so the failure is visible in
  # the job log. The sentinel is only set on SUCCESS, so a later shell in the
  # same job retries rather than silently proceeding with a stale venv.
  # (The `if` form is set -e safe: command failures inside `if` don't errexit.)
  if [[ "${FANGORN_PYTHON_SYNC:-}" == "1" \
     && -f "${_ci_dir}/pyproject.toml" \
     && ! -f "$_sync_sentinel" ]]; then
    if uv sync --project "$_ci_dir" --no-editable --all-packages --all-groups \
         --no-install-package pyspark >&2; then
      touch "$_sync_sentinel"
    else
      echo "fangorn-init: uv sync failed (see output above) — venv may be stale" >&2
    fi
  fi

fi

unset _app _ci_dir _sync_sentinel _link _target _base
