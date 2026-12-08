"""Unit tests for the fangorn-dev image init script (docker/dev/init.sh).

Validates the BASH_ENV/profile.d init script against its safety and
correctness contracts:
  - set -euo pipefail safe (no unbound vars, no non-zero exit)
  - Silent on stdout
  - Re-entry guard works
  - CI bridging creates expected symlinks
  - Python sync opt-in gating

The tests invoke bash subprocesses sourcing the real init.sh, simulating
both CI (CI_PROJECT_DIR set) and airgapped (unset) contexts. No Docker
required — the script's app-root is overridable via FANGORN_APP_ROOT.

Run with:
    uv run pytest packages/infrastructure/scripts/tests/test_dev_init.py -v
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

import pytest

INIT_SH = Path(__file__).resolve().parents[2] / "docker" / "dev" / "init.sh"


def run_bash(
    script: str,
    *,
    env: dict[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run a bash snippet that sources init.sh under set -euo pipefail."""
    full_env = {  # nosec B108
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": "/tmp",
    }
    if env:
        full_env.update(env)
    # Remove FANGORN_INIT_DONE if present so the script runs fresh
    full_env.pop("FANGORN_INIT_DONE", None)

    cmd = f"set -euo pipefail\nsource {INIT_SH}\n{script}"
    result = subprocess.run(  # nosec B607
        ["bash", "-c", cmd],
        capture_output=True,
        text=True,
        env=full_env,
        check=check,
    )
    return result


class TestSetUSafety:
    """The script must survive set -euo pipefail with no CI vars."""

    def test_exits_zero_with_no_ci_vars(self):
        result = run_bash("echo ok")
        assert result.returncode == 0

    def test_silent_on_stdout_without_ci(self):
        """Only 'ok' should appear on stdout — init must emit nothing."""
        result = run_bash("echo ok")
        assert result.stdout.strip() == "ok"


class TestPathResolution:
    """PATH and NODE_PATH are always set."""

    def test_venv_prepended_to_path(self):
        result = run_bash("echo $PATH")
        assert result.stdout.strip().startswith("/app/.venv/bin:")

    def test_node_path_exported(self):
        result = run_bash("echo $NODE_PATH")
        assert result.stdout.strip() == "/app/node_modules"

    def test_no_pythonpath_set(self):
        """init.sh must NEVER set PYTHONPATH (namespace-shadow bug)."""
        result = run_bash('echo "${PYTHONPATH:-UNSET}"')
        assert result.stdout.strip() == "UNSET"


class TestReentryGuard:
    """Second source is a no-op (FANGORN_INIT_DONE exported)."""

    def test_guard_prevents_double_run(self):
        # Source twice — PATH should only have one /app/.venv/bin prepend
        script = f"source {INIT_SH}\nsource {INIT_SH}\necho $PATH"
        result = subprocess.run(  # nosec B607
            ["bash", "-c", f"set -euo pipefail\n{script}"],
            capture_output=True,
            text=True,
            env={"PATH": "/usr/bin:/bin", "HOME": "/tmp"},  # nosec B108
        )
        path_parts = result.stdout.strip().split(":")
        venv_count = sum(1 for p in path_parts if p == "/app/.venv/bin")
        assert venv_count == 1


class TestCIBridging:
    """When CI_PROJECT_DIR is set, the script bridges deps into it."""

    @pytest.fixture
    def ci_layout(self, tmp_path):
        """Create a minimal layout simulating both /app and a CI checkout."""
        # Simulate /app (the baked image tree)
        app = tmp_path / "app"
        nm = app / "node_modules"
        nm.mkdir(parents=True)
        # Create a fake @fangorn/core symlink pointing to packages/ui/core
        fangorn_ns = nm / "@fangorn"
        fangorn_ns.mkdir()
        (app / "packages" / "ui" / "core").mkdir(parents=True)
        (fangorn_ns / "core").symlink_to("../../packages/ui/core")

        # Simulate CI checkout
        checkout = tmp_path / "builds" / "proj"
        (checkout / "packages" / "ui" / "core").mkdir(parents=True)
        (checkout / "pyproject.toml").write_text("[project]\nname = 'test'\n")

        return app, checkout

    def test_node_modules_symlinked_into_checkout(self, ci_layout):
        app, checkout = ci_layout
        env = {
            "CI_PROJECT_DIR": str(checkout),
            "FANGORN_APP_ROOT": str(app),
        }
        run_bash("true", env=env)
        nm_link = checkout / "node_modules"
        assert nm_link.is_symlink()
        assert nm_link.resolve() == (app / "node_modules").resolve()

    def test_fangorn_sdk_symlinks_repointed(self, ci_layout):
        app, checkout = ci_layout
        env = {
            "CI_PROJECT_DIR": str(checkout),
            "FANGORN_APP_ROOT": str(app),
        }
        run_bash("true", env=env)
        link = app / "node_modules" / "@fangorn" / "core"
        assert link.is_symlink()
        assert link.resolve() == (checkout / "packages" / "ui" / "core").resolve()

    def test_no_bridging_when_ci_project_dir_unset(self, ci_layout):
        app, checkout = ci_layout
        env = {"FANGORN_APP_ROOT": str(app)}
        run_bash("true", env=env)
        nm_link = checkout / "node_modules"
        assert not nm_link.exists()

    def test_no_bridging_when_ci_project_dir_equals_app(self, ci_layout):
        app, _ = ci_layout
        env = {
            "CI_PROJECT_DIR": str(app),
            "FANGORN_APP_ROOT": str(app),
        }
        run_bash("true", env=env)
        # Should not create a node_modules symlink pointing at itself
        nm = app / "node_modules"
        assert nm.is_dir() and not nm.is_symlink()


class TestPythonSyncGating:
    """uv sync only runs when FANGORN_PYTHON_SYNC=1.

    Both the "uv was called" marker and the script's own sync sentinel are
    routed through this test's tmp_path (via FANGORN_SYNC_SENTINEL, the same
    override hook init.sh exposes for FANGORN_APP_ROOT). No two tests —
    including under `pytest -n auto`, the documented parallel path — share a
    filesystem path, so there is nothing to race on or clean up by hand.
    """

    @pytest.fixture
    def sync_layout(self, tmp_path):
        """Minimal layout with a stub uv that records invocations."""
        app = tmp_path / "app"
        (app / "node_modules").mkdir(parents=True)

        checkout = tmp_path / "builds" / "proj"
        checkout.mkdir(parents=True)
        (checkout / "pyproject.toml").write_text("[project]\nname = 'test'\n")

        called_marker = tmp_path / ".uv-was-called"
        # Record the ARGV too, not just that uv ran: the defect this guards
        # (#767) was an argument omission, so a stub that only proves "uv was
        # called" cannot see it.
        argv_log = tmp_path / ".uv-argv"
        stub_bin = tmp_path / "bin"
        stub_bin.mkdir()
        stub_uv = stub_bin / "uv"
        stub_uv.write_text(
            f'#!/bin/bash\ntouch {called_marker}\nprintf "%s\\n" "$*" > {argv_log}\n'
        )
        stub_uv.chmod(0o755)

        sync_sentinel = tmp_path / ".fangorn-python-synced"

        base_env = {
            "CI_PROJECT_DIR": str(checkout),
            "FANGORN_APP_ROOT": str(app),
            "FANGORN_SYNC_SENTINEL": str(sync_sentinel),
            "PATH": f"{stub_bin}:/usr/bin:/bin",
        }
        return stub_bin, called_marker, sync_sentinel, base_env, argv_log, checkout

    def test_sync_runs_when_opted_in(self, sync_layout):
        _, called_marker, _, base_env, _, _ = sync_layout
        env = {**base_env, "FANGORN_PYTHON_SYNC": "1"}
        run_bash("true", env=env)
        assert called_marker.exists(), "uv should have been called"

    def test_sync_skipped_without_opt_in(self, sync_layout):
        _, called_marker, _, base_env, _, _ = sync_layout
        run_bash("true", env=base_env)
        assert not called_marker.exists(), "uv should NOT have been called"

    def test_sync_anchors_at_the_checkout_not_baked_app(self, sync_layout):
        """uv must be pointed at the CHECKOUT explicitly (#767).

        ``init.sh`` is wired via ``BASH_ENV``, which bash sources at STARTUP —
        before the job body's ``cd $CI_PROJECT_DIR`` — so the cwd here is the
        image's ``WORKDIR /app``. ``uv`` discovers its project by walking up from
        the cwd, so without ``--project`` it rebuilds the workspace from the baked
        ``/app/src`` snapshot and every job's cross-package imports resolve
        whatever commit the dev image was built from, not the code under test.

        Every other bridging step in this block names ``${_ci_dir}``; this one
        silently didn't, which is why the Node half worked and the Python half
        shipped stale code. Asserted on ARGV because the failure mode is an
        omitted argument — "uv ran" is not evidence it ran against the checkout.
        """
        _, called_marker, _, base_env, argv_log, checkout = sync_layout
        env = {**base_env, "FANGORN_PYTHON_SYNC": "1"}

        run_bash("true", env=env)

        assert called_marker.exists(), "uv should have been called"
        argv = argv_log.read_text().strip()
        assert f"--project {checkout}" in argv, (
            f"uv sync must anchor at the checkout, got: {argv!r}"
        )

    def test_failed_sync_does_not_set_sentinel_and_retries(self, sync_layout):
        """A failed sync must not set the sentinel — later shells retry.

        Also verifies the failure is diagnosable (message on stderr) and the
        shell survives (BASH_ENV must never return non-zero).
        """
        stub_bin, called_marker, sync_sentinel, base_env, _, _ = sync_layout

        # Make the stub uv FAIL after recording the invocation
        failing_uv = stub_bin / "uv"
        failing_uv.write_text(
            f"#!/bin/bash\ntouch {called_marker}\n"
            "echo 'uv: sync exploded' >&2\nexit 1\n"
        )
        failing_uv.chmod(0o755)

        env = {**base_env, "FANGORN_PYTHON_SYNC": "1"}

        # First run: sync fails — shell must still exit 0, sentinel NOT set,
        # and the diagnostic must land on stderr
        result = run_bash("echo survived", env=env)
        assert result.returncode == 0
        assert result.stdout.strip() == "survived"
        assert "fangorn-init: uv sync failed" in result.stderr
        assert called_marker.exists(), "uv should have been attempted"
        assert not sync_sentinel.exists(), "sentinel must not be set on failure"

        # Second run: no sentinel → retried
        called_marker.unlink()
        run_bash("true", env=env)
        assert called_marker.exists(), "failed sync must be retried by later shells"

    def test_sync_stderr_not_swallowed(self, sync_layout):
        """uv's stderr must reach the job log (regression: 2>/dev/null)."""
        stub_bin, _, _, base_env, _, _ = sync_layout

        chatty_uv = stub_bin / "uv"
        chatty_uv.write_text(
            "#!/bin/bash\necho 'uv-progress: resolving deps' >&2\nexit 0\n"
        )
        chatty_uv.chmod(0o755)

        env = {**base_env, "FANGORN_PYTHON_SYNC": "1"}
        result = run_bash("true", env=env)
        assert "uv-progress: resolving deps" in result.stderr

    def test_sync_runs_only_once_via_sentinel(self, sync_layout):
        _, called_marker, _, base_env, _, _ = sync_layout
        env = {**base_env, "FANGORN_PYTHON_SYNC": "1"}

        # First run: sync fires
        run_bash("true", env=env)
        assert called_marker.exists()
        called_marker.unlink()

        # Second run: sentinel blocks
        env["FANGORN_INIT_DONE"] = ""  # force re-entry for this test
        run_bash("true", env=env)
        assert not called_marker.exists(), "uv should not run again (sentinel)"
