"""`mirror_https_chart` removes its helm repo alias on every exit path.

Each failure branch (`Chart name mismatch`, `Push failed`, `Pull failed`)
returned before the trailing `helm repo remove`, so every failed mirror left a
`mirror-<chart>` entry in the runner's repositories.yaml. A failed
`helm repo add`/`update` is now a reported failure too, rather than falling
through to a pull against an alias that does not exist.

These tests drive the real function extracted from the shipped script (which
runs at import and cannot be sourced) against a stub `helm`.
"""

from __future__ import annotations

import subprocess  # nosec B404
from pathlib import Path

import pytest

from packages.infrastructure.scripts.tests._script_scan import extract_function

_SCRIPT = Path(__file__).resolve().parents[1] / "mirror-charts.sh"

# FAIL names the helm verb that fails; NO_TGZ makes `pull` write nothing.
_HARNESS = """
set -uo pipefail
RESULT_LINES=()
ECR_HELM_REPO="oci://registry.example/fangorn-review7-helm"
chart_source() { echo "https://charts.example"; }
chart_version() { echo "1.2.3"; }
chart_exists_in_ecr() { return 1; }
helm() {
  echo "helm $*" >> "$STUB_LOG"
  [[ "$1" == "${FAIL:-}" || "$1 $2" == "${FAIL:-}" ]] && return 1
  if [[ "$1" == "pull" && -z "${NO_TGZ:-}" ]]; then
    touch "$TMPDIR/external-dns-1.2.3.tgz"
  fi
  return 0
}
"""


def _mirror(tmp_path: Path, env: dict[str, str]) -> tuple[int, str, str]:
    log = tmp_path / "calls.log"
    log.touch()
    work = tmp_path / "work"
    work.mkdir()
    script = (
        _HARNESS
        + extract_function(_SCRIPT, "mirror_https_chart")
        + "\nmirror_https_chart external-dns; rc=$?\n"
        + 'printf "%s\\n" "${RESULT_LINES[@]}"\nexit $rc\n'
    )
    result = subprocess.run(  # nosec B603
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={
            "PATH": "/usr/bin:/bin",
            "STUB_LOG": str(log),
            "TMPDIR": str(work),
            **env,
        },
        timeout=30,
    )
    return result.returncode, result.stdout, log.read_text()


class TestRepoAliasCleanup:
    @pytest.mark.parametrize(
        ("env", "outcome"),
        [
            ({"FAIL": "pull"}, "Pull failed"),
            ({"FAIL": "push"}, "Push failed"),
            ({"NO_TGZ": "1"}, "Chart name mismatch"),
            ({"FAIL": "repo add"}, "Repo add failed"),
            ({"FAIL": "repo update"}, "Repo add failed"),
        ],
        ids=["pull", "push", "name-mismatch", "repo-add", "repo-update"],
    )
    def test_a_failure_still_removes_the_alias(
        self, tmp_path: Path, env: dict[str, str], outcome: str
    ):
        rc, out, calls = _mirror(tmp_path, env)
        assert rc != 0
        assert f"external-dns|✗ {outcome}" in out
        assert "helm repo remove mirror-external-dns" in calls

    def test_a_failed_repo_add_does_not_attempt_the_pull(self, tmp_path: Path):
        _, _, calls = _mirror(tmp_path, {"FAIL": "repo add"})
        assert "helm pull" not in calls

    def test_success_pushes_and_removes_the_alias(self, tmp_path: Path):
        rc, out, calls = _mirror(tmp_path, {})
        assert rc == 0, out
        assert "helm push" in calls
        assert "helm repo remove mirror-external-dns" in calls
